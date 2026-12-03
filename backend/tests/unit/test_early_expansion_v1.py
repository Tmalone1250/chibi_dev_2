"""Focused tests for Early Expansion Intelligence V1 + Birdeye integration."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import httpx
import pytest

from chibi.clients.birdeye import BirdeyeClient, parse_birdeye_ohlcv_v3, summarize_birdeye_trades
from chibi.clients.gemini_decisions import GeminiDecisionClient, needs_fresh_autonomous_reassessment
from chibi.config import AgentConfig
from chibi.domain.models import CandidateToken, PendingOrder
from chibi.engine.executor import execute_pending_order
from chibi.engine.scanner import compute_candidate_rank_score
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.storage.market_snapshots import MarketSnapshotStore

POOL_A = "PoolA1111111111111111111111111111111"
MINT_A = "MintA1111111111111111111111111111111pump"


def _cfg(**overrides) -> AgentConfig:
    defaults = dict(
        _env_file=None,
        EXECUTION_MODE="paper",
        CHART_ENABLED_STRATEGIES="GEMINI_AUTONOMOUS_ENTRY",
        GEMINI_AUTONOMOUS_ENTRY_ENABLED=True,
        BIRDEYE_ENABLED=True,
        BIRDEYE_API_KEY="test_secret_birdeye_key_12345",
        BIRDEYE_MONTHLY_CU_BUDGET=100,
        BIRDEYE_CU_HARD_STOP_PCT=0.50,  # 50 CU ceiling
        BIRDEYE_MAX_CU_PER_DAY=100,
        BIRDEYE_MAX_CU_PER_MINUTE=100.0,
    )
    defaults.update(overrides)
    return AgentConfig(**defaults)


@pytest.mark.asyncio
async def test_birdeye_cu_ceiling_dedup_and_no_key_leak() -> None:
    cfg = _cfg()
    be = BirdeyeClient(cfg)
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert req.headers.get("X-API-KEY") == "test_secret_birdeye_key_12345"
        assert req.headers.get("x-chain") == "solana"
        if "/defi/txs/pair" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "items": [
                            {"side": "buy", "owner": "Wallet1", "volumeUSD": 250.0, "blockUnixTime": int(time.time())},
                            {"side": "buy", "owner": "Wallet2", "volumeUSD": 300.0, "blockUnixTime": int(time.time())},
                            {"side": "sell", "owner": "Wallet3", "volumeUSD": 100.0, "blockUnixTime": int(time.time())},
                        ]
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "data": {
                    "items": [
                        {"unix_time": int(time.time()) - 120, "o": 1.0, "h": 1.1, "l": 0.9, "c": 1.05, "v": 100},
                        {"unix_time": int(time.time()) - 60, "o": 1.05, "h": 1.2, "l": 1.0, "c": 1.15, "v": 150},
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # Concurrent calls to same trades endpoint are deduplicated (15 CU once)
        t1, t2 = await asyncio.gather(
            be.fetch_pair_trades(http, POOL_A),
            be.fetch_pair_trades(http, POOL_A),
        )
        assert calls == 1
        assert t1 is not None and t1 == t2
        assert t1["distinct_buyers"] == 2 and t1["distinct_sellers"] == 1
        assert t1["net_flow_usd"] == pytest.approx(450.0)

        # Next call: OHLCV costs 20 CU (total 35 <= 50)
        res = await be.fetch_ohlcv_v3(http, POOL_A, interval="1m", limit=10)
        assert len(res.candles) == 2

        # Next call: holder costs 30 CU -> 35 + 30 = 65 > 50 ceiling -> hard stopped without hitting network!
        h = await be.fetch_token_holders(http, MINT_A)
        assert h is None
        assert calls == 2

    snap = be.get_telemetry_snapshot()
    assert snap["cu_hard_stopped"] is True
    assert snap["cu_used_month"] == 35
    assert "test_secret_birdeye_key_12345" not in str(snap)


def test_birdeye_ohlcv_validation_and_trades_summary() -> None:
    now_s = int(time.time())
    candles, err = parse_birdeye_ohlcv_v3(
        {"data": {"items": [{"unix_time": now_s - 60, "o": 1.0, "h": 0.5, "l": 1.0, "c": 1.0, "v": 10}]}}
    )
    assert err == "inconsistent_ohlc_bounds" and not candles

    tsum = summarize_birdeye_trades(
        [
            {"side": "buy", "owner": "B1", "volumeUSD": 400, "blockUnixTime": now_s},
            {"side": "sell", "owner": "S1", "volumeUSD": 900, "blockUnixTime": now_s},
        ]
    )
    assert tsum["large_sell_count"] == 1
    assert tsum["buy_sell_imbalance"] == pytest.approx((400 - 900) / 1300, abs=1e-3)


def test_market_snapshot_trajectory_states_and_nonfabrication() -> None:
    store = MarketSnapshotStore(max_points_per_mint=30)
    now = time.time()
    # Early expansion: volume rising 4x, steady price +12%, pullback & recovery, no missing fabrication
    store.record(MINT_A, pair_address=POOL_A, price_usd=0.00100, market_cap_usd=35_000, liquidity_usd=12_000, volume_1h_usd=1_000, volume_5m_usd=300, buys_5m=10, sells_5m=4, ts=now - 300)
    store.record(MINT_A, pair_address=POOL_A, price_usd=0.00108, market_cap_usd=37_800, liquidity_usd=12_500, volume_1h_usd=2_400, volume_5m_usd=700, buys_5m=18, sells_5m=6, ts=now - 180)
    store.record(MINT_A, pair_address=POOL_A, price_usd=0.00102, market_cap_usd=35_700, liquidity_usd=12_100, volume_1h_usd=3_200, volume_5m_usd=900, buys_5m=22, sells_5m=9, ts=now - 60)
    store.record(MINT_A, pair_address=POOL_A, price_usd=0.00112, market_cap_usd=39_200, liquidity_usd=13_200, volume_1h_usd=4_500, volume_5m_usd=1_400, buys_5m=30, sells_5m=10, ts=now)
    store.record_birdeye_trades(
        MINT_A,
        pair_address=POOL_A,
        trade_summary={
            "buy_volume_usd": 3_000.0,
            "sell_volume_usd": 1_000.0,
            "net_flow_usd": 2_000.0,
            "buy_sell_imbalance": 0.5,
            "distinct_buyers": 18,
            "distinct_sellers": 7,
            "avg_tx_size_usd": 100.0,
            "large_sell_count": 0,
            "fetched_at": now,
        },
    )
    s = store.summarize(MINT_A, pair_address=POOL_A, pool_age_seconds=420.0, now_ts=now)
    assert s is not None
    assert s["market_state"] in ("EARLY_EXPANSION", "CONTINUATION")
    assert s["price_change_15s_pct"] is None  # not fabricated when no 15s point exists!
    assert s["price_change_5m_pct"] == pytest.approx(12.0, abs=0.2)
    assert s["pullback_count"] == 1
    assert s["excess_liq_change_pct"] is not None


def test_trajectory_ranking_prefers_early_expansion_over_overextended_spike() -> None:
    c_early = CandidateToken(
        mint="Early1", symbol="EARLY", pair_address=POOL_A,
        market_cap_usd=42_000, liquidity_usd=22_000,
        volume_5m_usd=3_000, volume_1h_usd=12_000,
        buys_5m=25, sells_5m=8, price_change_5m_pct=14.0, price_change_1h_pct=28.0,
        pair_age_seconds=450.0,
    )
    c_over = CandidateToken(
        mint="Over1", symbol="OVER", pair_address="PoolOver",
        market_cap_usd=42_000, liquidity_usd=11_000,
        volume_5m_usd=30_000, volume_1h_usd=40_000,
        buys_5m=50, sells_5m=40, price_change_5m_pct=75.0, price_change_1h_pct=140.0,
        pair_age_seconds=450.0,
    )
    r_early = compute_candidate_rank_score(
        c_early,
        market_state_summary={
            "market_state": "EARLY_EXPANSION",
            "sampled_vol_1h_change_pct": 120.0,
            "pullback_count": 1,
            "dist_from_recent_high_pct": -3.0,
            "buy_sell_imbalance": 0.45,
            "distinct_buyers": 16,
            "estimated_impact_pct": 1.1,
        },
    )
    r_over = compute_candidate_rank_score(
        c_over,
        market_state_summary={
            "market_state": "OVEREXTENDED",
            "dist_from_recent_high_pct": 0.0,
            "estimated_impact_pct": 4.5,
        },
    )
    assert r_early > r_over


@pytest.mark.asyncio
async def test_revised_decision1_prompt_questions_and_state_reassessment() -> None:
    cfg = _cfg()
    captured: dict = {}

    class _FakeResp:
        answers = {
            "t0_continuation_quality": {"score": 4.2},
            "t0_entry_timing_quality": {"score": 4.0},
            "t0_exhaustion_risk": {"score": 1.1},
            "t0_action": {"choice": "BUY", "confidence": 0.72},
        }

    class _FakeDecisions:
        async def create(self, *, model, input, questions):
            captured["input"] = input
            captured["questions"] = questions
            return _FakeResp()

    class _FakeAio:
        decisions = _FakeDecisions()

    class _FakeClient:
        aio = _FakeAio()

    client = GeminiDecisionClient(api_key="test_gemini_key")
    client._get_client = lambda: _FakeClient()  # type: ignore[method-assign]

    cand = CandidateToken(
        mint=MINT_A, symbol="EARLY", name="Early Exp", pair_address=POOL_A, dex_id="pumpswap",
        market_cap_usd=42_000, liquidity_usd=18_000, volume_5m_usd=2_500, volume_1h_usd=9_000,
        buys_5m=24, sells_5m=7, price_change_5m_pct=12.5, price_change_1h_pct=24.0, pair_age_seconds=500.0,
    )
    hist = {
        MINT_A: {
            "ohlcv_status": "birdeye_1m_candles",
            "ohlcv_age_seconds": 3.0,
            "quote_price_impact_pct": 0.95,
            "trade_size_sol": 0.1,
            "paper_tx_fee_sol": 0.001,
            "sampled_observations": {
                "market_state": "EARLY_EXPANSION",
                "snapshot_count": 5,
                "window_seconds": 240,
                "price_change_1m_pct": 4.2,
                "price_change_5m_pct": 12.5,
                "sampled_vol_1h_change_pct": 140.0,
                "sampled_liq_change_pct": 12.0,
                "excess_liq_change_pct": 4.5,
                "has_tx_events": True,
                "buy_volume_usd": 4_200,
                "sell_volume_usd": 1_200,
                "buy_sell_imbalance": 0.55,
                "distinct_buyers": 21,
                "distinct_sellers": 8,
                "avg_tx_size_usd": 175.0,
                "large_sell_count": 0,
                "pullback_count": 1,
                "max_pullback_pct": -5.2,
                "dist_from_recent_high_pct": -2.4,
                "recovery_from_low_pct": 8.0,
                "top10_holder_pct": 14.5,
                "latest_sample_age_seconds": 4.0,
                "data_sources": ["dexscreener_pinned_pair", "birdeye_txs_pair"],
            },
        }
    }
    res = await client.evaluate_autonomous_batch([cand], config=cfg, history_by_mint=hist)
    dec = res[MINT_A]
    assert dec.action == "BUY" and dec.action_confidence == pytest.approx(0.72)
    assert dec.continuation_quality == pytest.approx(4.2)
    assert dec.entry_timing_quality == pytest.approx(4.0)
    assert dec.exhaustion_risk == pytest.approx(1.1)
    assert dec.market_state == "EARLY_EXPANSION"
    assert dec.intelligence_revision == "early_expansion_v1"

    qs = set(captured["questions"].keys())
    assert qs == {"t0_continuation_quality", "t0_entry_timing_quality", "t0_exhaustion_risk", "t0_action"}
    prompt = captured["input"]
    for token in ("state=EARLY_EXPANSION", "traj(", "tx_flow(birdeye)", "struct(", "friction(size=0.10SOL", "holders(top10=14.5%)", "freshness("):
        assert token in prompt

    # State deterioration invalidates cached BUY reuse
    need, reason = needs_fresh_autonomous_reassessment(
        cand,
        {
            "assessment_source": "gemini_live",
            "assessed_at": datetime.now(timezone.utc).isoformat(),
            "action": "BUY",
            "market_state": "EARLY_EXPANSION",
            "supplied_context": dec.supplied_context,
        },
        now_ts=time.time(),
        config=cfg,
        current_market_state="DISTRIBUTION",
    )
    assert need is True and "state=EARLY_EXPANSION->DISTRIBUTION" in reason


@pytest.mark.asyncio
async def test_paper_experimental_price_impact_cap_blocks_and_logs() -> None:
    cfg = _cfg(PAPER_MAX_ENTRY_PRICE_IMPACT_PCT=1.5)
    db = AgentDatabase(":memory:")
    ledger = StateLedger(db)

    class _StubJup:
        async def fetch_swap_order(self, *args, **kwargs):
            return {"priceImpactPct": "-0.089", "outAmount": "1000000", "router": "metis", "routePlan": []}

    class _StubSafety:
        async def evaluate_token(self, *args, **kwargs):
            from chibi.domain.models import SafetyReport
            return SafetyReport(mint=MINT_A, passed=True, reasons=[])

    order = PendingOrder(
        lane="chart_slot", side="BUY", mint=MINT_A, symbol="IMP", pair_address=POOL_A,
        amount_atomic=100_000_000, strategy="GEMINI_AUTONOMOUS_ENTRY", reason="GEMINI_AUTONOMOUS_ENTRY",
        target_state="IN_POSITION", entry_liquidity_usd=15_000.0,
    )
    async with httpx.AsyncClient() as http:
        res = await execute_pending_order(
            order, config=cfg, db=db, ledger=ledger, jupiter=_StubJup(), safety_gate=_StubSafety(), http_client=http
        )
    assert res["executed"] is False and res["reason"] == "E4A_PRICE_IMPACT_EXCEEDED"
    actions = [r[0] for r in db._conn.execute("SELECT action FROM action_log").fetchall()]
    assert "IMPACT_BLOCKED" in actions
    db.close()


def test_paper_daily_max_loss_halt_disabled_while_live_enforced() -> None:
    db = AgentDatabase(":memory:")
    db.get_state()
    db._conn.execute("UPDATE agent_state SET daily_start_sol = 1.0, daily_pnl_sol = -0.50, sol_balance = 0.50 WHERE id = 1")
    ledger = StateLedger(db)

    cfg_paper = _cfg(EXECUTION_MODE="paper", DAILY_MAX_LOSS_PCT=0.20, PAPER_DISABLE_DAILY_MAX_LOSS_HALT=True)
    assert cfg_paper.effective_daily_max_loss_pct() is None
    res, err = ledger.reserve_buy_slot(
        mint=MINT_A,
        lane="chart_slot",
        required_sol=0.10,
        max_open_positions=6,
        max_lane_positions=3,
        daily_max_loss_pct=cfg_paper.effective_daily_max_loss_pct(),
    )
    assert res is not None and err is None
    ledger.release_buy_reservation(res.reservation_id)
    assert db.get_state()["daily_pnl_sol"] == pytest.approx(-0.50)

    cfg_live = _cfg(EXECUTION_MODE="live", DAILY_MAX_LOSS_PCT=0.20, PAPER_DISABLE_DAILY_MAX_LOSS_HALT=True)
    assert cfg_live.effective_daily_max_loss_pct() == pytest.approx(0.20)
    res_live, err_live = ledger.reserve_buy_slot(
        mint=MINT_A,
        lane="chart_slot",
        required_sol=0.10,
        max_open_positions=6,
        max_lane_positions=3,
        daily_max_loss_pct=cfg_live.effective_daily_max_loss_pct(),
    )
    assert res_live is None and err_live == "DAILY_MAX_LOSS_HIT"
    db.close()
