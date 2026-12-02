"""Regression tests for paper-only GEMINI_AUTONOMOUS_ENTRY mode."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import (
    GeminiDecisionClient,
    compute_local_opportunity_signal,
    needs_fresh_autonomous_reassessment,
)
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken, PendingOrder
from chibi.engine.alpha import (
    evaluate_gemini_autonomous_eligibility,
    run_alpha_node,
    select_fair_autonomous_batch,
)
from chibi.engine.executor import execute_pending_order
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger

MINT = "9dAgTkaZueD6FvNebDPSJEzG3dUSLcYLoKUgPKJVpump"
POOL = "6dEGdEztFfRQyYahJapnNkMyVyn98ePED8U4mSRY8pDE"


def _cand(**overrides) -> CandidateToken:
    base = dict(
        mint=MINT,
        symbol="R.I.P-Buffett",
        pair_address=POOL,
        dex_id="pumpswap",
        price_usd=0.00005287,
        price_native=0.00000026,
        market_cap_usd=42_000.0,
        liquidity_usd=13_500.0,  # >= $10K paper autonomous floor, < $25K legacy floor
        volume_5m_usd=1_200.0,
        volume_1h_usd=4_500.0,  # < $30K legacy floor
        buys_5m=24,
        sells_5m=6,
        price_change_5m_pct=12.0,
        price_change_1h_pct=31.0,
    )
    base.update(overrides)
    return CandidateToken(**base)


def _cfg(**overrides) -> AgentConfig:
    defaults = dict(
        _env_file=None,
        EXECUTION_MODE="paper",
        CHART_ENABLED_STRATEGIES="GEMINI_AUTONOMOUS_ENTRY",
        GEMINI_AUTONOMOUS_ENTRY_ENABLED=True,
        GEMINI_AUTONOMOUS_MIN_CONFIDENCE=0.65,
        GEMINI_AUTONOMOUS_MIN_LIQUIDITY_USD=10_000.0,
        GEMINI_AUTONOMOUS_MIN_SOAK_SECONDS=30.0,
        GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS=120.0,
        OBSERVATION_MIN_MC_USD=10_000.0,
        OBSERVATION_MAX_MC_USD=10_000_000.0,
    )
    defaults.update(overrides)
    return AgentConfig(**defaults)


def test_fresh_buy_65_approves_regardless_of_legacy_discretionary_scores() -> None:
    now_dt = datetime.now(timezone.utc)
    cand = _cand()
    # Intentionally poor legacy scores (N=0.5, M=0.8, vamp=0.95, low vol_1h, setup=NONE)
    dec = AlphaDecision(
        mint=MINT,
        symbol="R.I.P-Buffett",
        narrative_strength=0.5,
        momentum_quality=0.8,
        is_copycat_vamp=0.95,
        action="BUY",
        action_confidence=0.65,
        assessment_source="gemini_live",
        model_id="gemini-decision-1",
        assessment_id="gaut-pass01",
        assessed_at=now_dt.isoformat(),
    )

    ok, reason, gates, blocking, _ = evaluate_gemini_autonomous_eligibility(
        cand, dec, soak_seconds=45.0, safety_passed=True, config=_cfg(), now_ts=now_dt.timestamp()
    )
    assert ok is True
    assert reason == "APPROVED:GEMINI_AUTONOMOUS_ENTRY"
    assert blocking == []
    assert len(gates) == 12

    # Low confidence (< 0.65), WATCH, REJECT, stale, insufficient liquidity, and live mode all block
    ok_low, _, _, b_low, _ = evaluate_gemini_autonomous_eligibility(
        cand, dec.model_copy(update={"action_confidence": 0.64}), soak_seconds=45.0, safety_passed=True, config=_cfg(), now_ts=now_dt.timestamp()
    )
    assert ok_low is False and any("LOW_CONFIDENCE" in b for b in b_low)

    ok_w, _, _, b_w, _ = evaluate_gemini_autonomous_eligibility(
        cand, dec.model_copy(update={"action": "WATCH", "action_confidence": 0.80}), soak_seconds=45.0, safety_passed=True, config=_cfg(), now_ts=now_dt.timestamp()
    )
    assert ok_w is False and "AI_ACTION_WATCH" in b_w

    ok_r, _, _, b_r, _ = evaluate_gemini_autonomous_eligibility(
        cand, dec.model_copy(update={"action": "REJECT", "action_confidence": 0.90}), soak_seconds=45.0, safety_passed=True, config=_cfg(), now_ts=now_dt.timestamp()
    )
    assert ok_r is False and "AI_ACTION_REJECT" in b_r

    stale_ts = (now_dt - timedelta(seconds=180)).isoformat()
    ok_st, _, _, b_st, _ = evaluate_gemini_autonomous_eligibility(
        cand, dec.model_copy(update={"assessed_at": stale_ts}), soak_seconds=45.0, safety_passed=True, config=_cfg(), now_ts=now_dt.timestamp()
    )
    assert ok_st is False and "STALE_ASSESSMENT" in b_st

    ok_liq, _, _, b_liq, _ = evaluate_gemini_autonomous_eligibility(
        _cand(liquidity_usd=9_500.0), dec, soak_seconds=45.0, safety_passed=True, config=_cfg(), now_ts=now_dt.timestamp()
    )
    assert ok_liq is False and any("LOW_LIQUIDITY" in b for b in b_liq)

    live_cfg = _cfg(EXECUTION_MODE="live")
    assert live_cfg.is_gemini_autonomous_active() is False
    assert live_cfg.gemini_autonomous_min_liquidity_usd() == live_cfg.MIN_LIQUIDITY_USD
    ok_live, _, _, b_live, _ = evaluate_gemini_autonomous_eligibility(
        cand, dec, soak_seconds=45.0, safety_passed=True, config=live_cfg, now_ts=now_dt.timestamp()
    )
    assert ok_live is False and "GEMINI_AUTONOMOUS_PAPER_ONLY" in b_live


def test_local_signal_never_impersonates_gemini_and_fair_scheduling_prevents_starvation() -> None:
    sig = compute_local_opportunity_signal(_cand(), breakout_score=80, leg2_score=75.0)
    assert sig["is_model_decision"] is False
    assert sig["signal"] in ("STRONG", "MODERATE", "WEAK")
    assert "BUY" not in str(sig["signal"])

    now_iso = datetime.now(timezone.utc).isoformat()
    entries = [
        {
            "mint": f"Mint{i}",
            "added_at": now_iso,
            "leg2_breakdown": {"rank_score": 100.0 - i},
            "latest_scores": {"assessment_source": "gemini_live", "assessed_at": now_iso} if i < 8 else {},
        }
        for i in range(12)
    ]
    batch = select_fair_autonomous_batch(entries, batch_size=6, fair_share_slots=2)
    mints = [e["mint"] for e in batch]
    assert len(batch) == 6
    # Unassessed Mint8 and Mint9 receive fair-share slots instead of being starved by Mint0..Mint7
    assert "Mint8" in mints and "Mint9" in mints

    # Material market change triggers reassessment; unchanged recent fresh assessment is reused
    cfg = _cfg()
    now_ts = datetime.now(timezone.utc).timestamp()
    prev_scores = {
        "assessment_source": "gemini_live",
        "assessed_at": datetime.fromtimestamp(now_ts - 30.0, tz=timezone.utc).isoformat(),
        "supplied_context": {
            "market_cap_usd": 42_000.0,
            "liquidity_usd": 13_500.0,
            "volume_1h_usd": 4_500.0,
            "buy_ratio_5m": 0.80,
        },
    }
    need_same, reason_same = needs_fresh_autonomous_reassessment(_cand(), prev_scores, now_ts=now_ts, config=cfg)
    assert need_same is False and reason_same.startswith("RECENT_FRESH_VALID")

    need_chg, reason_chg = needs_fresh_autonomous_reassessment(
        _cand(market_cap_usd=50_000.0), prev_scores, now_ts=now_ts, config=cfg
    )
    assert need_chg is True and "MATERIAL_MARKET_CHANGE" in reason_chg


@pytest.mark.asyncio
async def test_executor_enforces_quotes_impact_capital_and_paper_only(tmp_path: Path) -> None:
    order = PendingOrder(
        lane="chart_slot",
        side="BUY",
        mint=MINT,
        symbol="R.I.P-Buffett",
        pair_address=POOL,
        amount_atomic=500_000_000,  # 0.5 SOL
        strategy="GEMINI_AUTONOMOUS_ENTRY",
        reason="GEMINI_AUTONOMOUS_ENTRY",
        entry_confidence=0.72,
        entry_assessment_source="gemini_live",
    )

    # 1. Live mode hard-blocks GEMINI_AUTONOMOUS_ENTRY
    db_live = AgentDatabase(":memory:")
    async with httpx.AsyncClient() as http:
        res_live = await execute_pending_order(
            order, config=_cfg(EXECUTION_MODE="live"), db=db_live, ledger=StateLedger(db_live), http_client=http, jupiter=JupiterClient(_cfg())
        )
    assert res_live["executed"] is False and res_live["reason"] == "GEMINI_AUTONOMOUS_PAPER_ONLY"
    db_live.close()

    # 2. Unavailable capital blocks execution
    db_cap = AgentDatabase(db_path=str(tmp_path / "cap.duckdb"), starting_sol=0.1)
    async with httpx.AsyncClient() as http:
        res_cap = await execute_pending_order(
            order, config=_cfg(PAPER_STARTING_SOL=0.1), db=db_cap, ledger=StateLedger(db_cap), http_client=http, jupiter=JupiterClient(_cfg())
        )
    assert res_cap["executed"] is False and "INSUFFICIENT" in res_cap["reason"]
    db_cap.close()

    # 3. Invalid quote blocks execution
    class _BadQuoteJup(JupiterClient):
        async def fetch_swap_order(self, client, *, input_mint, output_mint, amount_atomic, taker=None):
            return None

    db_q = AgentDatabase(db_path=str(tmp_path / "quote.duckdb"), starting_sol=1.0)
    async with httpx.AsyncClient() as http:
        res_q = await execute_pending_order(
            order, config=_cfg(PAPER_STARTING_SOL=1.0), db=db_q, ledger=StateLedger(db_q), http_client=http, jupiter=_BadQuoteJup(_cfg())
        )
    assert res_q["executed"] is False and res_q["reason"] == "JUPITER_QUOTE_FAILED"
    db_q.close()

    # 4. Excessive price impact blocks execution and releases reservation
    class _HighImpactJup(JupiterClient):
        async def fetch_swap_order(self, client, *, input_mint, output_mint, amount_atomic, taker=None):
            return {"outAmount": "1000000", "priceImpactPct": "12.5", "router": "metis"}

    db_imp = AgentDatabase(db_path=str(tmp_path / "impact.duckdb"), starting_sol=1.0)
    cfg_imp = _cfg(PAPER_STARTING_SOL=1.0, MAX_ENTRY_PRICE_IMPACT_PCT=5.0)
    async with httpx.AsyncClient() as http:
        res_imp = await execute_pending_order(
            order, config=cfg_imp, db=db_imp, ledger=StateLedger(db_imp), http_client=http, jupiter=_HighImpactJup(cfg_imp)
        )
    assert res_imp["executed"] is False and res_imp["reason"] == "E4A_PRICE_IMPACT_EXCEEDED"
    assert db_imp.get_state()["sol_balance"] == pytest.approx(1.0)
    db_imp.close()


@pytest.mark.asyncio
async def test_alpha_autonomous_reuses_recent_fresh_buy_without_redundant_api_call() -> None:
    cfg = _cfg()
    db = AgentDatabase(":memory:")
    cand = _cand()
    now_dt = datetime.now(timezone.utc)
    db.upsert_watchlist_entry(
        {
            "mint": MINT,
            "symbol": "R.I.P-Buffett",
            "pair_address": POOL,
            "added_at": (now_dt - timedelta(seconds=60)).isoformat(),
            "safety_passed": True,
            "candidate": cand.model_dump(),
        }
    )

    calls = 0

    class _StubAutonomousClient(GeminiDecisionClient):
        async def evaluate_autonomous_batch(self, candidates, *, config, history_by_mint=None, comparison_tokens_by_mint=None):
            nonlocal calls
            calls += 1
            return {
                MINT: AlphaDecision(
                    mint=MINT,
                    symbol="R.I.P-Buffett",
                    narrative_strength=1.2,
                    momentum_quality=1.5,
                    is_copycat_vamp=0.80,
                    action="BUY",
                    action_confidence=0.71,
                    rationale="Fresh gemini-decision-1 (Autonomous): BUY (71%)",
                    assessment_source="gemini_live",
                    model_id="gemini-decision-1",
                    assessment_id="gaut-live01",
                    assessed_at=now_dt.isoformat(),
                    supplied_context={
                        "market_cap_usd": cand.market_cap_usd,
                        "liquidity_usd": cand.liquidity_usd,
                        "volume_1h_usd": cand.volume_1h_usd,
                        "buy_ratio_5m": 0.80,
                    },
                )
            }

    def handler(req: httpx.Request) -> httpx.Response:
        if "/tokens/v1/solana/" in str(req.url):
            return httpx.Response(200, json=[{"chainId": "solana", "pairAddress": POOL, "baseToken": {"address": MINT}, "priceNative": "0.00000026"}])
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        stub = _StubAutonomousClient(api_key="test")
        res1 = await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg,
            db=db,
            http_client=http,
            decision_client=stub,
            jupiter=JupiterClient(cfg),
            gecko=GeckoTerminalClient(cfg),
        )
        assert calls == 1
        assert res1["pending_order"] is not None
        assert res1["pending_order"]["strategy"] == "GEMINI_AUTONOMOUS_ENTRY"

        # Second tick immediately after with unchanged market data reuses fresh BUY without redundant API call
        res2 = await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg,
            db=db,
            http_client=http,
            decision_client=stub,
            jupiter=JupiterClient(cfg),
            gecko=GeckoTerminalClient(cfg),
        )
        assert calls == 1
        assert res2["pending_order"] is not None
    db.close()
