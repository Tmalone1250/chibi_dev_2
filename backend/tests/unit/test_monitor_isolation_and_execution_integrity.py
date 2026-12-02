"""Focused concurrency, isolation, telemetry, and execution integrity tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

import chibi.main as cmain
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder, PositionAssessment
from chibi.domain.pool_identity import WSOL_MINT
from chibi.engine.executor import execute_pending_order
from chibi.engine.graph import build_agent_graph
from chibi.engine.monitor import run_position_monitor_node
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.storage.market_snapshots import MarketSnapshotStore
from chibi.storage.research_db import ResearchDatabase
from chibi.storage.research_reports import generate_research_reports
from chibi.strategies.safety_gate import SafetyGate

MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MINT_B = "So11111111111111111111111111111111111111112"
POOL_A = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"


def _seed_pos(
    db: AgentDatabase,
    ledger: StateLedger,
    *,
    mint: str = MINT_A,
    opened_at: str | None = None,
    ownership_version: int = 0,
) -> str:
    ts = opened_at or (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    ledger.apply_trade_settlement(
        lane="chart_slot",
        side="BUY",
        mint=mint,
        sol_delta=-0.101,
        pnl_delta=-0.001,
        updated_position={
            "slot": "chart_slot",
            "mint": mint,
            "symbol": "TEST",
            "pair_address": POOL_A,
            "dex_id": "pumpswap",
            "strategy": "GEMINI_AUTONOMOUS_ENTRY",
            "opened_at": ts,
            "token_amount": 100_000_000,
            "reference_token_amount": 100_000_000,
            "token_decimals": 6,
            "entry_sol": 0.1,
            "initial_entry_sol": 0.1,
            "remaining_cost_basis_sol": 0.1,
            "entry_fee_sol": 0.001,
            "fee_accounting_status": "PAPER_ASSUMED",
            "current_sol_value": 0.1,
            "peak_sol_value": 0.1,
            "entry_liquidity_usd": 16_000.0,
            "ownership_version": ownership_version,
        },
        opened_at=ts,
    )
    return ts


@pytest.mark.asyncio
async def test_build_agent_graph_does_not_chain_monitor_into_scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    """In-position monitoring tick must not invoke scanner/safety_gate/alpha even when slots < MAX_CHART_POSITIONS."""
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", MAX_CHART_POSITIONS=3, AI_POSITION_MANAGER_ENABLED=False)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    _seed_pos(db, ledger)

    scanner_calls = 0

    async def _fail_if_called(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal scanner_calls
        scanner_calls += 1
        raise AssertionError("scanner should not be chained after position_monitor")

    monkeypatch.setattr("chibi.engine.graph.run_scanner_node", _fail_if_called)

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/price/v3" in url:
            return httpx.Response(
                200,
                json={"data": {WSOL_MINT: {"usdPrice": 200.0, "decimals": 9}, MINT_A: {"usdPrice": 0.2, "decimals": 6}}},
            )
        if "/tokens/v1/solana/" in url:
            return httpx.Response(
                200,
                json=[{"chainId": "solana", "pairAddress": POOL_A, "baseToken": {"address": MINT_A}, "liquidity": {"usd": 16_000.0}, "txns": {"m5": {"buys": 10, "sells": 5}}}],
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        compiled = build_agent_graph(
            config=cfg,
            db=db,
            ledger=ledger,
            decision_client=GeminiDecisionClient(api_key=""),
            http_client=http,
            jupiter=JupiterClient(cfg),
            gecko=GeckoTerminalClient(cfg),
            safety_gate=SafetyGate(cfg, JupiterClient(cfg)),
        )
        st = db.get_state()
        await compiled.ainvoke(
            {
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
        )
    assert scanner_calls == 0
    assert len(db.get_monitor_ticks(limit=10)) == 1
    db.close()


@pytest.mark.asyncio
async def test_position_monitor_while_discovery_and_entry_inference_delayed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dedicated monitor loop keeps running on cadence while discovery & Gemini entry inference stall."""
    cfg = AgentConfig(_env_file=None, MONITOR_POLL_SECONDS=0.02, SCAN_POLL_SECONDS=0.05)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    _seed_pos(db, ledger)

    monitor_ticks = 0

    class _SlowEntryGraph:
        async def ainvoke(self, state: dict[str, Any]) -> dict[str, Any]:
            await asyncio.sleep(0.4)  # simulates slow discovery + Gemini entry inference
            return state

    class _FastMonitorGraph:
        async def ainvoke(self, state: dict[str, Any]) -> dict[str, Any]:
            nonlocal monitor_ticks
            monitor_ticks += 1
            return {"due_ai_contexts": []}

    monkeypatch.setattr(cmain, "build_entry_graph", lambda **kwargs: _SlowEntryGraph())
    monkeypatch.setattr(cmain, "build_position_monitor_graph", lambda **kwargs: _FastMonitorGraph())

    async with httpx.AsyncClient() as http:
        common = dict(
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
            gecko=GeckoTerminalClient(cfg),
            safety_gate=SafetyGate(cfg, JupiterClient(cfg)),
            decision_client=GeminiDecisionClient(api_key=""),
            snapshots=MarketSnapshotStore(),
        )
        t_entry = asyncio.create_task(cmain.run_autonomous_loop(**common))
        t_mon = asyncio.create_task(cmain.run_position_monitor_loop(**common))
        await asyncio.sleep(0.16)
        t_entry.cancel()
        t_mon.cancel()
        await asyncio.gather(t_entry, t_mon, return_exceptions=True)

    assert monitor_ticks >= 3
    db.close()


@pytest.mark.asyncio
async def test_position_monitor_while_gemini_position_inference_delayed_and_clean_shutdown() -> None:
    """Slow Gemini position inference does not delay deterministic HARD_STOP_LOSS or clean cancellation."""
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", MONITOR_POLL_SECONDS=0.02, AI_POSITION_MANAGER_ENABLED=True)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    _seed_pos(db, ledger)

    price_state = {"usd": 0.198}  # -1% initially -> triggers AI assessment, then drops to -15%

    class _SlowGeminiPosClient(GeminiDecisionClient):
        async def evaluate_positions_batch(self, position_contexts, *, config, timeout_seconds=12.0):
            await asyncio.sleep(0.5)
            return {}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/price/v3" in url:
            return httpx.Response(
                200,
                json={"data": {WSOL_MINT: {"usdPrice": 200.0, "decimals": 9}, MINT_A: {"usdPrice": price_state["usd"], "decimals": 6}}},
            )
        if "/tokens/v1/solana/" in url:
            return httpx.Response(
                200,
                json=[{"chainId": "solana", "pairAddress": POOL_A, "baseToken": {"address": MINT_A}, "liquidity": {"usd": 16_000.0}, "txns": {"m5": {"buys": 10, "sells": 5}}}],
            )
        if "/swap/v2/order" in url:
            out_lamports = int(round((price_state["usd"] / 200.0) * 100.0 * 1e9))
            return httpx.Response(200, json={"outAmount": str(out_lamports), "priceImpactPct": "-0.01", "router": "metis"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        task = asyncio.create_task(
            cmain.run_position_monitor_loop(
                config=cfg,
                db=db,
                ledger=ledger,
                http_client=http,
                jupiter=JupiterClient(cfg),
                gecko=GeckoTerminalClient(cfg),
                safety_gate=SafetyGate(cfg, JupiterClient(cfg)),
                decision_client=_SlowGeminiPosClient(api_key=""),
                snapshots=MarketSnapshotStore(),
            )
        )
        await asyncio.sleep(0.05)  # first tick launches slow AI task
        price_state["usd"] = 0.165  # -17.5% -> must trigger HARD_STOP_LOSS immediately without waiting 0.5s for AI
        await asyncio.sleep(0.08)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert len(db.get_state()["chart_positions"]) == 0
    sell_logs = db.get_action_log(limit=5, actions=["SELL"])
    assert len(sell_logs) == 1
    assert "HARD_STOP_LOSS" in sell_logs[0]["reason"]
    db.close()


@pytest.mark.asyncio
async def test_concurrent_manual_and_protective_exit_and_partial_idempotency() -> None:
    """Concurrent SELLs only execute once; concurrent PARTIAL_SELLs only execute once."""
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper")
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    opened_at = _seed_pos(db, ledger)

    class _SlowJup(JupiterClient):
        async def fetch_swap_order(self, client, *, input_mint, output_mint, amount_atomic, taker=None):
            await asyncio.sleep(0.05)
            return {"outAmount": "50000000", "priceImpactPct": "-0.01", "router": "metis"}

    partial_order = PendingOrder(
        lane="chart_slot",
        side="PARTIAL_SELL",
        mint=MINT_A,
        symbol="TEST",
        pair_address=POOL_A,
        amount_atomic=50_000_000,
        strategy="GEMINI_AUTONOMOUS_ENTRY",
        reason="PARTIAL_TP_50PCT (+15.0%)",
        exit_origin="PROTECTIVE",
        opened_at=opened_at,
    )
    async with httpx.AsyncClient() as http:
        p1, p2 = await asyncio.gather(
            execute_pending_order(partial_order, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=_SlowJup(cfg)),
            execute_pending_order(partial_order, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=_SlowJup(cfg)),
        )
        assert sum(1 for r in (p1, p2) if r["executed"]) == 1
        assert sum(1 for r in (p1, p2) if r.get("reason") == "DUPLICATE_OR_MISSING_EXIT") == 1

        prot_sell = PendingOrder(
            lane="chart_slot",
            side="SELL",
            mint=MINT_A,
            symbol="TEST",
            pair_address=POOL_A,
            amount_atomic=50_000_000,
            strategy="GEMINI_AUTONOMOUS_ENTRY",
            reason="HARD_STOP_LOSS (-12.0%)",
            exit_origin="PROTECTIVE",
            opened_at=opened_at,
        )
        manual_sell = PendingOrder(
            lane="chart_slot",
            side="SELL",
            mint=MINT_A,
            symbol="TEST",
            pair_address=POOL_A,
            amount_atomic=50_000_000,
            strategy="GEMINI_AUTONOMOUS_ENTRY",
            reason="MANUAL_QUICK_SELL",
            exit_origin="MANUAL",
            opened_at=opened_at,
        )
        s1, s2 = await asyncio.gather(
            execute_pending_order(prot_sell, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=_SlowJup(cfg)),
            execute_pending_order(manual_sell, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=_SlowJup(cfg)),
        )
        assert sum(1 for r in (s1, s2) if r["executed"]) == 1
        assert len(db.get_state()["chart_positions"]) == 0
    db.close()


@pytest.mark.asyncio
async def test_ownership_version_change_during_assessment_blocks_ai_exit() -> None:
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", AI_POSITION_MANAGER_ENABLED=True)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    opened_at = _seed_pos(db, ledger, ownership_version=0)

    class _BumpingClient(GeminiDecisionClient):
        async def evaluate_positions_batch(self, position_contexts, *, config, timeout_seconds=12.0):
            # Simulate Take Control / ownership version bump while Gemini call is in flight
            ledger.set_position_ownership(mint=MINT_A, opened_at=opened_at, ownership="AI_MANAGED")
            ctx = position_contexts[0]
            key = f"{ctx['mint']}:{ctx['opened_at']}"
            return {
                key: PositionAssessment(
                    mint=ctx["mint"],
                    opened_at=ctx["opened_at"],
                    symbol=ctx["symbol"],
                    action="EXIT",
                    confidence=0.90,
                    rationale="Late exit",
                    source="gemini_live",
                    assessed_at=datetime.now(timezone.utc).isoformat(),
                    observed_pnl_pct=ctx["gross_pnl_pct"],
                    observed_liquidity_usd=ctx["current_liquidity_usd"],
                )
            }

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/price/v3" in url:
            return httpx.Response(200, json={"data": {WSOL_MINT: {"usdPrice": 200.0, "decimals": 9}, MINT_A: {"usdPrice": 0.2, "decimals": 6}}})
        if "/tokens/v1/solana/" in url:
            return httpx.Response(200, json=[{"chainId": "solana", "pairAddress": POOL_A, "baseToken": {"address": MINT_A}, "liquidity": {"usd": 16_000.0}, "txns": {"m5": {"buys": 10, "sells": 5}}}])
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        res = await run_position_monitor_node(
            {},
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
            decision_client=_BumpingClient(api_key=""),
        )
    assert res["pending_order"] is None
    decs = db.get_recent_decisions(limit=5)
    assert any("STALE_OWNERSHIP_VERSION" in str(d.get("scores", "")) for d in decs)
    db.close()


@pytest.mark.asyncio
async def test_provider_timeouts_and_unavailable_valuations() -> None:
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", AI_POSITION_MANAGER_ENABLED=False)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    _seed_pos(db, ledger)

    def timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("provider timeout")

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as http:
        res = await run_position_monitor_node(
            {},
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
            decision_client=GeminiDecisionClient(api_key=""),
        )
    assert res["pending_order"] is None
    ticks = db.get_monitor_ticks(limit=5)
    assert len(ticks) == 1
    assert ticks[0]["valuation_source"] == "cached_position_value"
    db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_impact", ["", "not_a_number", "NaN", "inf", "-inf", "-0.143795"])
async def test_explicit_price_impact_restriction_never_silently_bypassed(bad_impact: str) -> None:
    """When MAX_ENTRY_PRICE_IMPACT_PCT is explicitly configured, missing/malformed/non-finite/excessive values fail closed."""
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", PAPER_STARTING_SOL=1.0, MAX_ENTRY_PRICE_IMPACT_PCT=5.0)

    class _Jup(JupiterClient):
        async def fetch_swap_order(self, client, *, input_mint, output_mint, amount_atomic, taker=None):
            return {"outAmount": "100000000", "priceImpactPct": bad_impact, "router": "metis"}

    order = PendingOrder(
        lane="chart_slot",
        side="BUY",
        mint=MINT_A,
        symbol="THIN",
        pair_address=POOL_A,
        dex_id="raydium",
        amount_atomic=100_000_000,
        strategy="GEMINI_AUTONOMOUS_ENTRY",
        reason="TEST",
    )
    db = AgentDatabase(":memory:", starting_sol=1.0)
    async with httpx.AsyncClient() as http:
        res = await execute_pending_order(order, config=cfg, db=db, ledger=StateLedger(db), http_client=http, jupiter=_Jup(cfg))
    assert res["executed"] is False
    assert res["reason"] in ("E4A_PRICE_IMPACT_INVALID", "E4A_PRICE_IMPACT_EXCEEDED")
    assert db.get_state()["sol_balance"] == pytest.approx(1.0)
    db.close()


@pytest.mark.asyncio
async def test_suppressed_low_conf_ai_exit_instrumented_without_changing_threshold() -> None:
    """AI_POSITION_MIN_EXIT_CONFIDENCE (65%) is preserved; suppressed EXIT logs full valuation & protection context."""
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", AI_POSITION_MANAGER_ENABLED=True)
    assert cfg.AI_POSITION_MIN_EXIT_CONFIDENCE == pytest.approx(0.65)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    _seed_pos(db, ledger)

    class _LowConfClient(GeminiDecisionClient):
        async def evaluate_positions_batch(self, position_contexts, *, config, timeout_seconds=12.0):
            ctx = position_contexts[0]
            key = f"{ctx['mint']}:{ctx['opened_at']}"
            return {
                key: PositionAssessment(
                    mint=ctx["mint"],
                    opened_at=ctx["opened_at"],
                    symbol=ctx["symbol"],
                    action="EXIT",
                    confidence=0.4587,
                    rationale="Momentum fading",
                    source="gemini_live",
                    assessed_at=datetime.now(timezone.utc).isoformat(),
                    observed_pnl_pct=ctx["gross_pnl_pct"],
                    observed_liquidity_usd=ctx["current_liquidity_usd"],
                )
            }

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/price/v3" in url:
            return httpx.Response(200, json={"data": {WSOL_MINT: {"usdPrice": 200.0, "decimals": 9}, MINT_A: {"usdPrice": 0.185, "decimals": 6}}})
        if "/tokens/v1/solana/" in url:
            return httpx.Response(200, json=[{"chainId": "solana", "pairAddress": POOL_A, "baseToken": {"address": MINT_A}, "liquidity": {"usd": 16_000.0}, "txns": {"m5": {"buys": 10, "sells": 5}}}])
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        res = await run_position_monitor_node(
            {},
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
            decision_client=_LowConfClient(api_key=""),
        )
    assert res["pending_order"] is None
    assert db.get_state()["chart_positions"][0].get("effective_hard_stop_pct") is None
    decs = db.get_recent_decisions(limit=5)
    assert "EXIT_LOW_CONF" in str(decs[0].get("scores", ""))
    assert "suppressed_exit" in (decs[0].get("scores") or {})
    db.close()


def test_provider_health_reconciliation_and_monitoring_reports(tmp_path: Path) -> None:
    rdb = ResearchDatabase(tmp_path / "research.duckdb")
    inserted = rdb.record_provider_health(
        {
            "provider_telemetry": {
                "geckoterminal": {
                    "requests_last_60s": 4,
                    "rate_limit_budget_max": 8,
                    "rate_limit_window_seconds": 60.0,
                    "total_requests": 20,
                    "successful_requests": 18,
                    "http_429_count": 2,
                    "cache_hits": 5,
                    "active_backoff": True,
                    "backoff_remaining_seconds": 12.5,
                    "enrichment_queue_depth": 3,
                    "latest_data_age_seconds": 4.2,
                },
                "gemini_decisions": {
                    "model": "gemini-decision-1",
                    "total_autonomous_calls": 10,
                    "last_latency_ms": 420.0,
                    "avg_latency_ms": 380.5,
                    "last_assessed_at": "2026-12-02T16:00:00+00:00",
                },
            }
        },
        observed_at="2026-12-02T16:01:00+00:00",
    )
    assert inserted == 2
    rows = rdb._conn.execute("SELECT provider, status, latency_ms, rate_limited, backoff_seconds FROM provider_health_observations ORDER BY provider").fetchall()
    assert rows == [
        ("geckoterminal", "BACKOFF", None, True, 12.5),
        ("gemini", "OK", 380.5, None, None),
    ]
    out_dir = tmp_path / "reports"
    generate_research_reports(rdb, out_dir=out_dir)
    ph_csv = (out_dir / "provider_health.csv").read_text()
    assert "geckoterminal" in ph_csv and "gemini" in ph_csv
    summary = (out_dir / "latest_summary.json").read_text()
    assert "monitoring_health" in summary
    rdb.close()
