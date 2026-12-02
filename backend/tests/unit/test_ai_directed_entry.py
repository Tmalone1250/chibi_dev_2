"""Focused tests for paper-only AI_DIRECTED_ENTRY strategy, fresh re-check, and executor guard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken, PendingOrder
from chibi.engine.alpha import evaluate_ai_directed_gates, run_alpha_node
from chibi.engine.executor import execute_pending_order
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger

MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
POOL = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"


def _cand() -> CandidateToken:
    return CandidateToken(
        mint=MINT,
        symbol="OFFCUT",
        pair_address=POOL,
        dex_id="raydium",
        price_usd=0.01,
        price_native=0.00005,
        market_cap_usd=400_000.0,
        liquidity_usd=60_000.0,
        volume_5m_usd=10_000.0,
        volume_1h_usd=80_000.0,
        buys_5m=20,
        sells_5m=6,
    )


def _ai_cfg(**overrides) -> AgentConfig:
    defaults = dict(
        EXECUTION_MODE="paper",
        CHART_ENABLED_STRATEGIES="AI_DIRECTED_ENTRY",
        AI_DIRECTED_ENTRY_ENABLED=True,
        AI_DIRECTED_MIN_CONFIDENCE=0.70,
        AI_DIRECTED_MIN_NARRATIVE_SCORE=2.0,
        AI_DIRECTED_MIN_MOMENTUM_SCORE=2.5,
        AI_DIRECTED_MAX_VAMP_SCORE=0.55,
        AI_DIRECTED_MIN_SOAK_SECONDS=30.0,
        MAX_REENTRIES_PER_MINT=0,
    )
    defaults.update(overrides)
    return AgentConfig(**defaults)


def test_ai_directed_gates_paper_only_and_denial_reasons() -> None:
    cand = _cand()
    good_dec = AlphaDecision(
        mint=MINT,
        symbol="OFFCUT",
        narrative_strength=2.4,
        momentum_quality=3.1,
        is_copycat_vamp=0.45,
        action="BUY",
        action_confidence=0.76,
        rationale="Decision-1: BUY",
    )

    # Paper mode approves without any deterministic chart setup
    ok, reason = evaluate_ai_directed_gates(
        cand, good_dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg()
    )
    assert ok is True and reason == "APPROVED:AI_DIRECTED_ENTRY"

    # Live mode hard-blocks AI_DIRECTED_ENTRY
    ok_live, r_live = evaluate_ai_directed_gates(
        cand, good_dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg(EXECUTION_MODE="live")
    )
    assert ok_live is False and r_live == "PAPER_ONLY_LIVE_BLOCKED"

    # Exact denial reasons
    ok_soak, r_soak = evaluate_ai_directed_gates(
        cand, good_dec, soak_seconds=10.0, safety_passed=True, config=_ai_cfg()
    )
    assert ok_soak is False and r_soak.startswith("SOAKING")

    low_conf = good_dec.model_copy(update={"action_confidence": 0.62})
    ok_c, r_c = evaluate_ai_directed_gates(
        cand, low_conf, soak_seconds=45.0, safety_passed=True, config=_ai_cfg()
    )
    assert ok_c is False and r_c.startswith("LOW_CONFIDENCE")


@pytest.mark.asyncio
async def test_executor_blocks_ai_directed_in_live_mode() -> None:
    cfg = _ai_cfg(EXECUTION_MODE="live")
    db = AgentDatabase(":memory:")
    ledger = StateLedger(db)
    order = PendingOrder(
        lane="chart_slot",
        side="BUY",
        mint=MINT,
        symbol="OFFCUT",
        pair_address=POOL,
        amount_atomic=500_000_000,
        strategy="AI_DIRECTED_ENTRY",
        reason="AI_DIRECTED_ENTRY",
    )
    async with httpx.AsyncClient() as http:
        res = await execute_pending_order(
            order, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=JupiterClient(cfg)
        )
    assert res["executed"] is False
    assert res["reason"] == "AI_DIRECTED_PAPER_ONLY"
    db.close()


@pytest.mark.asyncio
async def test_cached_buy_triggers_fresh_recheck_before_entry() -> None:
    cfg = _ai_cfg()
    db = AgentDatabase(":memory:")
    cand = _cand()
    db.upsert_watchlist_entry(
        {
            "mint": MINT,
            "symbol": "OFFCUT",
            "pair_address": POOL,
            "added_at": (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(),
            "safety_passed": True,
            "candidate": cand.model_dump(),
        }
    )

    calls: list[bool] = []

    class StubDecisionClient(GeminiDecisionClient):
        async def evaluate_batch(self, candidates, *, config, breakout_scores=None, force_refresh=False):
            calls.append(force_refresh)
            if not force_refresh:
                # First pass returns cached BUY
                return {
                    MINT: AlphaDecision(
                        mint=MINT,
                        symbol="OFFCUT",
                        narrative_strength=2.5,
                        momentum_quality=3.2,
                        is_copycat_vamp=0.40,
                        action="BUY",
                        action_confidence=0.78,
                        rationale="[Cache] BUY",
                        from_narrative_cache=True,
                    )
                }
            # Fresh re-check downgrades to WATCH -> must NOT approve!
            return {
                MINT: AlphaDecision(
                    mint=MINT,
                    symbol="OFFCUT",
                    narrative_strength=2.5,
                    momentum_quality=2.1,
                    is_copycat_vamp=0.40,
                    action="WATCH",
                    action_confidence=0.55,
                    rationale="Fresh Decision-1: WATCH",
                    from_narrative_cache=False,
                )
            }

    def handler(req: httpx.Request) -> httpx.Response:
        if "/tokens/v1/solana/" in str(req.url):
            return httpx.Response(
                200,
                json=[
                    {
                        "chainId": "solana",
                        "dexId": "raydium",
                        "pairAddress": POOL,
                        "baseToken": {"address": MINT, "symbol": "OFFCUT"},
                        "priceUsd": "0.01",
                        "priceNative": "0.00005",
                        "marketCap": 400_000.0,
                        "liquidity": {"usd": 60_000.0},
                        "txns": {"m5": {"buys": 10, "sells": 8}},
                    }
                ],
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        res = await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg,
            db=db,
            http_client=http,
            decision_client=StubDecisionClient(api_key=""),
            jupiter=JupiterClient(cfg),
            gecko=GeckoTerminalClient(cfg),
        )
    assert calls == [False, True]
    assert res["pending_order"] is None
    wl = db.get_watchlist()[0]
    assert wl["latest_scores"]["approved"] is False
    assert wl["latest_scores"]["entry_reason"].startswith("FRESH_RECHECK:")
    db.close()


def test_ai_directed_volume_modes_and_fail_closed_market_data() -> None:
    # MOBY-style candidate: $1.03M MC, $231.4K liq, $4,303 1h volume, 76% BUY
    moby = _cand().model_copy(
        update={
            "symbol": "MOBY",
            "market_cap_usd": 1_030_000.0,
            "liquidity_usd": 231_400.0,
            "volume_1h_usd": 4_303.0,
        }
    )
    dec = AlphaDecision(
        mint=MINT,
        symbol="MOBY",
        narrative_strength=3.0,
        momentum_quality=3.0,
        is_copycat_vamp=0.20,
        action="BUY",
        action_confidence=0.76,
    )

    # 1. ADVISORY (paper): approves with LOW_VOLUME_1H_ADVISORY attribution
    ok_adv, r_adv = evaluate_ai_directed_gates(
        moby, dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg(AI_DIRECTED_VOLUME_MODE="ADVISORY")
    )
    assert ok_adv is True
    assert "LOW_VOLUME_1H_ADVISORY" in r_adv

    # 2. ENFORCED (paper): blocks LOW_VOLUME_1H
    ok_enf, r_enf = evaluate_ai_directed_gates(
        moby, dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg(AI_DIRECTED_VOLUME_MODE="ENFORCED")
    )
    assert ok_enf is False and r_enf.startswith("LOW_VOLUME_1H")

    # 3. DISABLED (paper): approves cleanly without advisory tag
    ok_dis, r_dis = evaluate_ai_directed_gates(
        moby, dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg(AI_DIRECTED_VOLUME_MODE="DISABLED")
    )
    assert ok_dis is True and r_dis == "APPROVED:AI_DIRECTED_ENTRY"

    # 4. Live execution always forces ENFORCED volume mode
    assert _ai_cfg(EXECUTION_MODE="live", AI_DIRECTED_VOLUME_MODE="ADVISORY").ai_directed_volume_mode() == "ENFORCED"

    # 5. Missing/malformed market data remains fail-closed even in ADVISORY or DISABLED
    for mode in ("ADVISORY", "DISABLED", "ENFORCED"):
        bad_vol = _cand().model_copy(update={"volume_1h_usd": -1.0})
        ok_b1, r_b1 = evaluate_ai_directed_gates(
            bad_vol, dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg(AI_DIRECTED_VOLUME_MODE=mode)
        )
        assert ok_b1 is False and "MISSING_OR_MALFORMED_MARKET_DATA" in r_b1

        bad_liq = _cand().model_copy(update={"liquidity_usd": 0.0, "volume_1h_usd": 5_000.0})
        ok_b2, r_b2 = evaluate_ai_directed_gates(
            bad_liq, dec, soak_seconds=45.0, safety_passed=True, config=_ai_cfg(AI_DIRECTED_VOLUME_MODE=mode)
        )
        assert ok_b2 is False and "MISSING_OR_MALFORMED_MARKET_DATA" in r_b2


@pytest.mark.asyncio
async def test_low_volume_advisory_trade_attribution_recorded_in_lifecycle(tmp_path: Path) -> None:
    cfg = _ai_cfg(AI_DIRECTED_VOLUME_MODE="ADVISORY", PAPER_TX_FEE_SOL=0.0005)
    db = AgentDatabase(db_path=str(tmp_path / "vol_attr.duckdb"), starting_sol=0.7)
    ledger = StateLedger(db)

    class _StubJup(JupiterClient):
        async def fetch_swap_order(self, client, *, input_mint, output_mint, amount_atomic, taker=None):
            return {"outAmount": "10000000" if output_mint == MINT else "520000000", "priceImpactPct": "0.1"}

    order = PendingOrder(
        lane="chart_slot",
        side="BUY",
        mint=MINT,
        symbol="MOBY",
        pair_address=POOL,
        amount_atomic=500_000_000,
        strategy="AI_DIRECTED_ENTRY",
        reason="AI_DIRECTED_ENTRY",
        low_volume_advisory=True,
        volume_1h_at_entry_usd=4303.0,
    )
    async with httpx.AsyncClient() as http:
        res_buy = await execute_pending_order(order, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=_StubJup(cfg))
        assert res_buy["executed"] is True

        st = db.get_state()
        sell_order = PendingOrder(
            lane="chart_slot",
            side="SELL",
            mint=MINT,
            symbol="MOBY",
            pair_address=POOL,
            amount_atomic=int(st["chart_positions"][0]["token_amount"]),
            strategy="AI_DIRECTED_ENTRY",
            reason="AI_POSITION_EXIT",
            opened_at=st["chart_positions"][0]["opened_at"],
        )
        res_sell = await execute_pending_order(sell_order, config=cfg, db=db, ledger=ledger, http_client=http, jupiter=_StubJup(cfg))
        assert res_sell["executed"] is True

    closed = db.get_recent_closed_trades(limit=5)
    assert len(closed) == 1
    assert closed[0]["low_volume_advisory"] is True
    db.close()


def test_confidence_threshold_065_and_confidence_bands(tmp_path: Path) -> None:
    from chibi.storage.repositories import classify_confidence_band

    assert classify_confidence_band(0.64) == "<65%"
    assert classify_confidence_band(0.65) == "65-69%"
    assert classify_confidence_band(0.69) == "65-69%"
    assert classify_confidence_band(0.70) == "70-79%"
    assert classify_confidence_band(0.85) == "80-89%"
    assert classify_confidence_band(0.92) == "90-100%"

    cfg = _ai_cfg(AI_DIRECTED_MIN_CONFIDENCE=0.65)
    cand = _cand()
    dec_65 = AlphaDecision(
        mint=MINT, symbol="OFFCUT", narrative_strength=2.5, momentum_quality=3.0,
        is_copycat_vamp=0.20, action="BUY", action_confidence=0.67,
    )
    ok_67, _ = evaluate_ai_directed_gates(cand, dec_65, soak_seconds=45.0, safety_passed=True, config=cfg)
    assert ok_67 is True

    dec_64 = dec_65.model_copy(update={"action_confidence": 0.64})
    ok_64, r_64 = evaluate_ai_directed_gates(cand, dec_64, soak_seconds=45.0, safety_passed=True, config=cfg)
    assert ok_64 is False and r_64.startswith("LOW_CONFIDENCE")

    # Trade provenance records entry_confidence, source, assessed_at, and confidence_band
    db = AgentDatabase(db_path=str(tmp_path / "conf_band.duckdb"), starting_sol=0.7)
    now_iso = datetime.now(timezone.utc).isoformat()
    db.record_trade(
        {
            "timestamp": now_iso,
            "mode": "paper",
            "side": "BUY",
            "mint": MINT,
            "symbol": "OFFCUT",
            "in_amount": 500_000_000,
            "out_amount": 10_000_000,
            "sol_value": 0.5,
            "reason": "AI_DIRECTED_ENTRY",
            "strategy": "AI_DIRECTED_ENTRY",
            "opened_at": now_iso,
            "tx_fee_sol": 0.0005,
            "fee_status": "PAPER_ASSUMED",
            "entry_confidence": 0.67,
            "entry_assessment_source": "gemini_live",
            "entry_assessed_at": now_iso,
        }
    )
    db.record_trade(
        {
            "timestamp": now_iso,
            "mode": "paper",
            "side": "SELL",
            "mint": MINT,
            "symbol": "OFFCUT",
            "in_amount": 10_000_000,
            "out_amount": 550_000_000,
            "sol_value": 0.55,
            "pnl_sol": 0.0495,
            "pnl_pct": 9.9,
            "reason": "AI_POSITION_EXIT",
            "strategy": "AI_DIRECTED_ENTRY",
            "opened_at": now_iso,
            "tx_fee_sol": 0.0005,
            "fee_status": "PAPER_ASSUMED",
        }
    )
    closed = db.get_recent_closed_trades(limit=5)
    assert closed[0]["entry_confidence"] == 0.67
    assert closed[0]["entry_assessment_source"] == "gemini_live"
    assert closed[0]["entry_assessed_at"] == now_iso
    assert closed[0]["confidence_band"] == "65-69%"
    db.close()


def test_chillguy_mc_bounds_narrative_momentum_modes_and_full_gate_telemetry(tmp_path) -> None:
    from chibi.engine.alpha import evaluate_ai_directed_eligibility
    from chibi.storage.archiver import archive_decisions_rows
    from chibi.storage.repositories import render_decisions_csv

    # CHILLGUY-style candidate: $7.39M MC, $936.4K liq, 87% BUY
    chillguy = _cand().model_copy(
        update={
            "symbol": "CHILLGUY",
            "market_cap_usd": 7_390_000.0,
            "liquidity_usd": 936_400.0,
            "volume_1h_usd": 250_000.0,
        }
    )
    dec = AlphaDecision(
        mint=MINT,
        symbol="CHILLGUY",
        narrative_strength=1.5,
        momentum_quality=2.0,
        is_copycat_vamp=0.10,
        action="BUY",
        action_confidence=0.87,
        assessment_source="gemini_live",
        model_id="gemini-decision-1",
        assessment_id="dec-chillguy01",
    )

    # 1. Paper AI-directed bounds ($10K-$10M) + ADVISORY narrative/momentum approve CHILLGUY
    cfg_adv = _ai_cfg(
        AI_DIRECTED_MIN_CONFIDENCE=0.65,
        AI_DIRECTED_MIN_MC_USD=10_000.0,
        AI_DIRECTED_MAX_MC_USD=10_000_000.0,
        AI_DIRECTED_NARRATIVE_MODE="ADVISORY",
        AI_DIRECTED_MOMENTUM_MODE="ADVISORY",
    )
    ok, reason, gates, blocking, advisories = evaluate_ai_directed_eligibility(
        chillguy, dec, soak_seconds=45.0, safety_passed=True, config=cfg_adv
    )
    assert ok is True
    assert blocking == []
    assert any("LOW_NARRATIVE_ADVISORY" in a for a in advisories)
    assert any("LOW_MOMENTUM_ADVISORY" in a for a in advisories)
    assert len(gates) == 15

    # Legacy/live bounds remain untouched ($100K-$3M)
    cfg_live = _ai_cfg(EXECUTION_MODE="live")
    assert cfg_live.ai_directed_mc_bounds() == (cfg_live.MIN_MC_USD, cfg_live.MAX_MC_USD)
    assert cfg_live.ai_directed_narrative_mode() == "ENFORCED"
    assert cfg_live.ai_directed_momentum_mode() == "ENFORCED"

    # 2. ENFORCED narrative & momentum block and return ALL failing gates (no short-circuit)
    cfg_enf = _ai_cfg(
        AI_DIRECTED_MIN_CONFIDENCE=0.65,
        AI_DIRECTED_NARRATIVE_MODE="ENFORCED",
        AI_DIRECTED_MOMENTUM_MODE="ENFORCED",
    )
    ok_e, reason_e, gates_e, blocking_e, _ = evaluate_ai_directed_eligibility(
        chillguy, dec, soak_seconds=10.0, safety_passed=False, config=cfg_enf
    )
    assert ok_e is False
    assert len(gates_e) == 15
    assert any("SAFETY_UNVERIFIED" in b for b in blocking_e)
    assert any("SOAKING" in b for b in blocking_e)
    assert any("LOW_NARRATIVE" in b for b in blocking_e)
    assert any("LOW_MOMENTUM" in b for b in blocking_e)
    assert " | " in reason_e

    # 3. Deterministic fallback & unrefreshed cache are NEVER authorized
    fb_dec = dec.model_copy(
        update={"assessment_source": "deterministic_fallback", "assessment_id": "fb-abc123"}
    )
    ok_fb, _, _, blocking_fb, _ = evaluate_ai_directed_eligibility(
        chillguy, fb_dec, soak_seconds=45.0, safety_passed=True, config=cfg_adv
    )
    assert ok_fb is False
    assert "FALLBACK_DECISION_NOT_AUTHORIZED" in blocking_fb

    cache_dec = dec.model_copy(
        update={"assessment_source": "narrative_cache", "from_narrative_cache": True, "cache_age_seconds": 120.0}
    )
    ok_ca, _, _, blocking_ca, _ = evaluate_ai_directed_eligibility(
        chillguy, cache_dec, soak_seconds=45.0, safety_passed=True, config=cfg_adv, allow_cache_for_refresh=False
    )
    assert ok_ca is False
    assert "STALE_CACHED_DECISION_NOT_AUTHORIZED" in blocking_ca

    # 4. Archiver deduplicates by stable assessment_id and CSV export includes provenance columns
    row = {
        "id": 1,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "mint": MINT,
        "symbol": "CHILLGUY",
        "phase": "ENTRY",
        "action": "BUY",
        "confidence": 0.87,
        "rationale": "Local summary",
        "scores": {
            **dec.model_dump(),
            "eligibility_gates": [g.model_dump() for g in gates],
            "blocking_reasons": [],
            "advisory_flags": advisories,
            "execution_attempted": True,
            "execution_outcome": "EXECUTED",
        },
    }
    written_1 = archive_decisions_rows([row], archive_dir=tmp_path / "archive")
    written_2 = archive_decisions_rows([row], archive_dir=tmp_path / "archive")
    assert written_1 == 1
    assert written_2 == 0
    csv_out = render_decisions_csv([row])
    assert "model_id" in csv_out and "eligibility_gates_json" in csv_out and "EXECUTED" in csv_out
