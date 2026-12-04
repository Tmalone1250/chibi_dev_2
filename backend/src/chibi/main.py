"""Unified async entrypoint running Uvicorn (port 8002) + LangGraph + Whale + X + Outcomes."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone

import httpx
import uvicorn

from chibi.api.app import create_app
from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig, load_config
from chibi.domain.models import FocusState
from chibi.engine.executor import execute_pending_order
from chibi.engine.graph import build_entry_graph, build_position_monitor_graph
from chibi.engine.monitor import apply_ai_position_assessments
from chibi.engine.reconciler import reconcile_unresolved_intents
from chibi.lanes.outcome_tracker import OutcomeTracker, run_outcome_tracker_loop
from chibi.lanes.telegram_caller_lane import TelegramCallerLane
from chibi.lanes.whale_lane import run_whale_lane_tick
from chibi.lanes.x_discovery import run_x_discovery_loop
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.storage.market_snapshots import MarketSnapshotStore
from chibi.storage.memory_guard import maybe_log_rss_memory
from chibi.strategies.safety_gate import SafetyGate

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("chibi.main")


def _build_initial_state(st: dict[str, Any]) -> dict[str, Any]:
    return {
        "focus_state": st["focus_state"],
        "sol_balance": st["sol_balance"],
        "daily_start_sol": st["daily_start_sol"],
        "daily_pnl_sol": st["daily_pnl_sol"],
        "active_position": st["active_position"],
        "whale_position": st["whale_position"],
        "chart_positions": st["chart_positions"],
        "whale_positions": st["whale_positions"],
        "last_decision_rationale": st["last_decision_rationale"],
    }


async def run_autonomous_loop(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    birdeye: BirdeyeClient | None = None,
    safety_gate: SafetyGate,
    decision_client: GeminiDecisionClient,
    snapshots: MarketSnapshotStore,
) -> None:
    """Independent entry discovery & alpha loop (never blocks open-position monitoring)."""
    compiled = build_entry_graph(
        config=config,
        db=db,
        ledger=ledger,
        decision_client=decision_client,
        http_client=http_client,
        jupiter=jupiter,
        gecko=gecko,
        birdeye=birdeye,
        safety_gate=safety_gate,
        snapshots=snapshots,
    )
    logger.info(
        "Starting Chibi Agent | mode=%s | lane=%s | trade_size=%.2f SOL | api=http://%s:%d",
        config.EXECUTION_MODE,
        config.HUNTING_LANE,
        config.TRADE_SIZE_SOL,
        config.TELEMETRY_HOST,
        config.TELEMETRY_PORT,
    )
    maybe_log_rss_memory(db=db, force=True, archive_dir=config.TELEMETRY_ARCHIVE_DIR)

    while True:
        maybe_log_rss_memory(db=db, archive_dir=config.TELEMETRY_ARCHIVE_DIR)
        st = db.get_state()
        try:
            await compiled.ainvoke(_build_initial_state(st))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("LangGraph entry tick error: %s", exc)

        await asyncio.sleep(config.SCAN_POLL_SECONDS)


async def _run_deferred_ai_assessments(
    due_ai_contexts: list[Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    decision_client: GeminiDecisionClient,
    safety_gate: SafetyGate,
) -> None:
    """Single-flight background Gemini position assessment; never blocks deterministic protection."""
    try:
        ai_exits, ai_mutated = await apply_ai_position_assessments(
            due_ai_contexts,
            config=config,
            db=db,
            ledger=ledger,
            decision_client=decision_client,
        )
        if ai_mutated:
            monitored_keys = {(str(p.get("mint") or ""), str(p.get("opened_at") or "")) for p in ai_mutated.values()}
            ledger.update_lane_positions_only(
                lane="chart_slot",
                positions=list(ai_mutated.values()),
                monitored_keys=monitored_keys,
            )
        if ai_exits:
            ai_exits.sort(key=lambda t: (t[0], t[1]))
            order = ai_exits[0][2]
            order.queued_at = datetime.now(timezone.utc).isoformat()
            await execute_pending_order(
                order,
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                safety_gate=safety_gate,
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("[PositionMonitorAI] Deferred AI position assessment error: %s", exc)


async def run_position_monitor_loop(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
    decision_client: GeminiDecisionClient,
    snapshots: MarketSnapshotStore,
) -> None:
    """Isolated, monotonic-clock loop for open-position monitoring & deterministic protective exits."""
    compiled = build_position_monitor_graph(
        config=config,
        db=db,
        ledger=ledger,
        decision_client=decision_client,
        http_client=http_client,
        jupiter=jupiter,
        gecko=gecko,
        safety_gate=safety_gate,
        snapshots=snapshots,
    )
    poll_s = max(0.01, float(config.MONITOR_POLL_SECONDS))
    next_scheduled_mono = time.monotonic()
    next_scheduled_utc = datetime.now(timezone.utc)
    prev_start_mono: float | None = None
    ai_task: asyncio.Task[Any] | None = None

    try:
        while True:
            now_mono = time.monotonic()
            if now_mono < next_scheduled_mono:
                await asyncio.sleep(next_scheduled_mono - now_mono)
                now_mono = time.monotonic()

            actual_start_utc = datetime.now(timezone.utc)
            drift_s = round(max(0.0, now_mono - next_scheduled_mono), 4)
            interval_s = round(now_mono - prev_start_mono, 4) if prev_start_mono is not None else None
            prev_start_mono = now_mono

            st = db.get_state()
            has_cond = bool(db.list_conditional_orders(active_only=True, limit=1))
            if st.get("chart_positions") or st.get("focus_state") != FocusState.SCANNING.value or has_cond:
                init_state = _build_initial_state(st)
                init_state.update(
                    {
                        "monitor_tick_id": f"mon-{uuid.uuid4().hex[:12]}",
                        "monitor_scheduled_at": next_scheduled_utc.isoformat(),
                        "monitor_started_at": actual_start_utc.isoformat(),
                        "monitor_inter_tick_interval_s": interval_s,
                        "monitor_scheduling_drift_s": drift_s,
                        "defer_ai_assessment": True,
                    }
                )
                try:
                    res = await compiled.ainvoke(init_state)
                    due_ai = res.get("due_ai_contexts") or []
                    if due_ai and (ai_task is None or ai_task.done()):
                        ai_task = asyncio.create_task(
                            _run_deferred_ai_assessments(
                                due_ai,
                                config=config,
                                db=db,
                                ledger=ledger,
                                http_client=http_client,
                                jupiter=jupiter,
                                decision_client=decision_client,
                                safety_gate=safety_gate,
                            ),
                            name="chibi-position-ai-assessment",
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Position monitor tick error: %s", exc)

                # Enqueue open positions for background OHLCV enrichment (0ms non-blocking; worker drains separately)
                try:
                    latest_st = db.get_state()
                    for pos in list(latest_st.get("chart_positions") or []) + list(latest_st.get("whale_positions") or []):
                        paddr = pos.get("pair_address") if isinstance(pos, dict) else None
                        if paddr:
                            gecko.enqueue_ohlcv_enrichment(paddr, aggregate=5, limit=30, priority=0)
                except Exception as exc:
                    logger.debug("Open-position OHLCV enqueue error: %s", exc)

            # Advance monotonic schedule without overlapping or bursting if a tick ran long
            completed_mono = time.monotonic()
            next_scheduled_mono = max(next_scheduled_mono + poll_s, completed_mono)
            delta_s = next_scheduled_mono - completed_mono
            next_scheduled_utc = datetime.fromtimestamp(time.time() + delta_s, tz=timezone.utc)
    except asyncio.CancelledError:
        if ai_task is not None and not ai_task.done():
            ai_task.cancel()
            await asyncio.gather(ai_task, return_exceptions=True)
        logger.info("[PositionMonitorLoop] Shutting down cleanly")
        raise


async def run_gecko_enrichment_worker(
    *,
    config: AgentConfig,
    gecko: GeckoTerminalClient,
    http_client: httpx.AsyncClient,
    poll_seconds: float = 3.0,
) -> None:
    """Independent, supervised async worker draining the GeckoTerminal OHLCV enrichment queue."""
    try:
        while True:
            try:
                await gecko.process_enrichment_queue(
                    http_client,
                    max_items=config.GECKOTERMINAL_BACKGROUND_ENRICH_PER_TICK,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("GeckoTerminal enrichment worker error: %s", exc)
            await asyncio.sleep(poll_seconds)
    except asyncio.CancelledError:
        logger.info("[EnrichmentWorker] Shutting down cleanly")
        raise


async def run_birdeye_enrichment_worker(
    *,
    config: AgentConfig,
    birdeye: BirdeyeClient,
    http_client: httpx.AsyncClient,
    snapshots: MarketSnapshotStore,
    poll_seconds: float = 10.0,
) -> None:
    """Independent supervised async worker draining Birdeye 1m OHLCV, swap flow, and holder enrichment."""
    try:
        while True:
            try:
                await birdeye.reconcile_credits(http_client)
                await birdeye.process_enrichment_queue(
                    http_client,
                    snapshots=snapshots,
                    max_items=config.BIRDEYE_ENRICH_PER_TICK,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Birdeye enrichment worker error: %s", exc)
            await asyncio.sleep(poll_seconds)
    except asyncio.CancelledError:
        logger.info("[BirdeyeWorker] Shutting down cleanly")
        raise


async def run_whale_loop(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
) -> None:
    while True:
        try:
            res = await run_whale_lane_tick(
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                gecko=gecko,
                safety_gate=safety_gate,
            )
            has_open = bool(res.get("whale_positions"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Whale lane tick error: %s", exc)
            has_open = False
        await asyncio.sleep(config.WHALE_MONITOR_POLL_SECONDS if has_open else 5.0)


async def async_main() -> None:
    config = load_config()
    db = AgentDatabase(
        db_path=config.DUCKDB_PATH,
        starting_sol=config.PAPER_STARTING_SOL,
        memory_limit=config.DUCKDB_MEMORY_LIMIT,
        threads=config.DUCKDB_THREADS,
        archive_dir=config.TELEMETRY_ARCHIVE_DIR,
    )
    ledger = StateLedger(db)
    http_client = httpx.AsyncClient(
        follow_redirects=True,
        timeout=15.0,
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )
    jupiter = JupiterClient(config)
    gecko = GeckoTerminalClient(config)
    birdeye = BirdeyeClient(config)
    helius = HeliusClient(config)
    safety_gate = SafetyGate(config, jupiter)
    tracker = OutcomeTracker(db)
    decision_client = GeminiDecisionClient(
        api_key=config.GEMINI_API_KEY,
        model=config.DECISION_MODEL,
    )
    snapshots = MarketSnapshotStore(max_points_per_mint=config.MARKET_SNAPSHOT_HISTORY_MAX_POINTS)
    telegram_caller_lane = TelegramCallerLane(
        config=config,
        db=db,
        ledger=ledger,
        http_client=http_client,
        jupiter=jupiter,
        birdeye=birdeye,
        safety_gate=safety_gate,
        decision_client=decision_client,
    )

    if config.EXECUTION_MODE == "live" and config.SOLANA_RPC_URL.strip():
        try:
            reconciled = await reconcile_unresolved_intents(
                db, ledger, config=config, http_client=http_client
            )
            if reconciled:
                logger.info("[Startup] Reconciled order_intents: %s", reconciled)
        except Exception as exc:
            logger.exception("[Startup] Failed reconciling order_intents: %s", exc)

    # Warm Helius wallet roster once at startup (non-fatal)
    if config.ENABLE_HELIUS_WHALE_WEBHOOK and config.HELIUS_API_KEY:
        await helius.fetch_tracked_wallets(http_client)

    app = create_app(
        config=config,
        db=db,
        ledger=ledger,
        http_client=http_client,
        jupiter=jupiter,
        helius=helius,
        gecko=gecko,
        birdeye=birdeye,
        safety_gate=safety_gate,
        outcome_tracker=tracker,
        decision_client=decision_client,
        telegram_caller_lane=telegram_caller_lane,
    )
    uv_config = uvicorn.Config(
        app,
        host=config.TELEMETRY_HOST,
        port=config.TELEMETRY_PORT,
        log_level="info",
    )
    server = uvicorn.Server(uv_config)

    tasks = [
        asyncio.create_task(
            run_autonomous_loop(
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                gecko=gecko,
                birdeye=birdeye,
                safety_gate=safety_gate,
                decision_client=decision_client,
                snapshots=snapshots,
            ),
            name="chibi-autonomous-loop",
        ),
        asyncio.create_task(
            run_position_monitor_loop(
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                gecko=gecko,
                safety_gate=safety_gate,
                decision_client=decision_client,
                snapshots=snapshots,
            ),
            name="chibi-position-monitor-loop",
        ),
        asyncio.create_task(
            run_gecko_enrichment_worker(
                config=config,
                gecko=gecko,
                http_client=http_client,
            ),
            name="chibi-gecko-enrichment-worker",
        ),
        asyncio.create_task(
            run_birdeye_enrichment_worker(
                config=config,
                birdeye=birdeye,
                http_client=http_client,
                snapshots=snapshots,
            ),
            name="chibi-birdeye-enrichment-worker",
        ),
        asyncio.create_task(
            run_outcome_tracker_loop(tracker, config, http_client),
            name="chibi-outcome-tracker",
        ),
    ]
    if config.WHALE_STRATEGY_ENABLED:
        tasks.append(
            asyncio.create_task(
                run_whale_loop(
                    config=config,
                    db=db,
                    ledger=ledger,
                    http_client=http_client,
                    jupiter=jupiter,
                    gecko=gecko,
                    safety_gate=safety_gate,
                ),
                name="chibi-whale-loop",
            )
        )
    if config.ENABLE_X_DISCOVERY:
        tasks.append(
            asyncio.create_task(
                run_x_discovery_loop(config, db, http_client),
                name="chibi-x-discovery",
            )
        )
    if config.TELEGRAM_CALLER_LANE_ENABLED:
        tasks.append(
            asyncio.create_task(
                telegram_caller_lane.run_forever(),
                name="chibi-telegram-caller-lane",
            )
        )

    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await http_client.aclose()
        db.close()


def run() -> None:
    asyncio.run(async_main())


if __name__ == "__main__":
    run()
