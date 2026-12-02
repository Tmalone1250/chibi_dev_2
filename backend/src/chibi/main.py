"""Unified async entrypoint running Uvicorn (port 8002) + LangGraph + Whale + X + Outcomes."""

from __future__ import annotations

import asyncio
import logging

import httpx
import uvicorn

from chibi.api.app import create_app
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig, load_config
from chibi.domain.models import FocusState
from chibi.engine.graph import build_agent_graph
from chibi.engine.reconciler import reconcile_unresolved_intents
from chibi.lanes.outcome_tracker import OutcomeTracker, run_outcome_tracker_loop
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


async def run_autonomous_loop(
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
    compiled = build_agent_graph(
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
        initial_state = {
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
        try:
            result = await compiled.ainvoke(initial_state)
            focus_state = result.get("focus_state", st["focus_state"])
        except Exception as exc:
            logger.exception("LangGraph tick error: %s", exc)
            focus_state = st["focus_state"]

        # Enqueue open positions for background OHLCV enrichment (0ms non-blocking; worker drains separately)
        try:
            for pos in list(st.get("chart_positions") or []) + list(st.get("whale_positions") or []):
                paddr = pos.get("pair_address") if isinstance(pos, dict) else None
                if paddr:
                    gecko.enqueue_ohlcv_enrichment(paddr, aggregate=5, limit=30, priority=0)
        except Exception as exc:
            logger.debug("Open-position OHLCV enqueue error: %s", exc)

        sleep_sec = (
            config.SCAN_POLL_SECONDS
            if focus_state == FocusState.SCANNING.value
            else config.MONITOR_POLL_SECONDS
        )
        await asyncio.sleep(sleep_sec)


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
    helius = HeliusClient(config)
    safety_gate = SafetyGate(config, jupiter)
    tracker = OutcomeTracker(db)
    decision_client = GeminiDecisionClient(
        api_key=config.GEMINI_API_KEY,
        model=config.DECISION_MODEL,
    )
    snapshots = MarketSnapshotStore(max_points_per_mint=config.MARKET_SNAPSHOT_HISTORY_MAX_POINTS)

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
        safety_gate=safety_gate,
        outcome_tracker=tracker,
        decision_client=decision_client,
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
                safety_gate=safety_gate,
                decision_client=decision_client,
                snapshots=snapshots,
            ),
            name="chibi-autonomous-loop",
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
