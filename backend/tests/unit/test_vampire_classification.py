"""Focused regression tests for vampire assessment modes, comparative evidence, and non-cache strike rules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from chibi.clients.geckoterminal import GeckoTerminalClient, OhlcvFetchResult
from chibi.clients.gemini_decisions import GeminiDecisionClient, classify_vamp_evidence
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken
from chibi.engine.alpha import evaluate_ai_directed_gates, run_alpha_node
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger


MINT_CATBOY = "7u5N2a6aRjL3EpmvFp5LL7dNBHqeC6EAhZ6MMsUspump"
PAIR_CATBOY = "5YTBAvZm1y6LEnnMZLazGRivvWPgs2R1Mo6ipjAaTftq"


def _make_cand() -> CandidateToken:
    return CandidateToken(
        mint=MINT_CATBOY,
        symbol="CatBoy",
        name="CatBoy",
        pair_address=PAIR_CATBOY,
        dex_id="pumpswap",
        price_usd=0.0005,
        price_native=0.000003,
        market_cap_usd=150_000.0,
        liquidity_usd=55_000.0,
        volume_1h_usd=95_000.0,
        volume_5m_usd=18_000.0,
        buys_5m=35,
        sells_5m=12,
        buys_1h=180,
        sells_1h=90,
        price_change_5m_pct=4.5,
        price_change_1h_pct=18.0,
        pair_age_seconds=3600.0,
        discovery_source="DEXSCREENER",
    )


class _NoopGecko(GeckoTerminalClient):
    async def fetch_ohlcv(self, *args: Any, **kwargs: Any) -> OhlcvFetchResult:
        return OhlcvFetchResult(candles=[], timeframe="5m", source="unavailable")


class _NoopJupiter(JupiterClient):
    async def fetch_prices_in_sol(
        self, client: httpx.AsyncClient, mints: list[str]
    ) -> tuple[dict[str, float], dict[str, int]]:
        return ({m: 0.000003 for m in mints}, {m: 6 for m in mints})


def test_advisory_and_disabled_modes_do_not_block_ai_directed_entry() -> None:
    cand = _make_cand()
    cfg_adv = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        AI_DIRECTED_ENTRY_ENABLED=True,
        VAMPIRE_ASSESSMENT_MODE="ADVISORY",
    )
    dec = AlphaDecision(
        mint=MINT_CATBOY,
        symbol="CatBoy",
        narrative_strength=3.0,
        momentum_quality=3.5,
        is_copycat_vamp=0.88,
        action="BUY",
        action_confidence=0.80,
        rationale="Decision-1: BUY",
        vamp_mode="ADVISORY",
        vamp_classification="UNVERIFIED_SUSPICION",
        vamp_evidence_status="NO_COMPARATIVE_EVIDENCE",
    )
    ok, reason = evaluate_ai_directed_gates(
        cand, dec, soak_seconds=45.0, safety_passed=True, config=cfg_adv
    )
    assert ok is True
    assert reason.startswith("APPROVED:AI_DIRECTED_ENTRY")

    # Even in ENFORCED mode, unverified suspicion without comparative evidence must not block
    cfg_enf = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        AI_DIRECTED_ENTRY_ENABLED=True,
        VAMPIRE_ASSESSMENT_MODE="ENFORCED",
    )
    ok_unv, _ = evaluate_ai_directed_gates(
        cand, dec, soak_seconds=45.0, safety_passed=True, config=cfg_enf
    )
    assert ok_unv is True

    # In ENFORCED mode WITH substantiated comparative evidence, HIGH_VAMP blocks
    dec_sub = dec.model_copy(
        update={
            "vamp_mode": "ENFORCED",
            "vamp_classification": "SUBSTANTIATED_VAMP",
            "vamp_evidence_status": "SUBSTANTIATED",
        }
    )
    ok_sub, reason_sub = evaluate_ai_directed_gates(
        cand, dec_sub, soak_seconds=45.0, safety_passed=True, config=cfg_enf
    )
    assert ok_sub is False
    assert "HIGH_VAMP" in reason_sub


def test_comparative_evidence_classification() -> None:
    cfg = AgentConfig(_env_file=None)
    cls1, ev1 = classify_vamp_evidence(0.77, vamp_mode="ADVISORY", comparison_tokens=[], config=cfg)
    assert cls1 == "UNVERIFIED_SUSPICION"
    assert ev1 == "NO_COMPARATIVE_EVIDENCE"

    cls2, ev2 = classify_vamp_evidence(
        0.77,
        vamp_mode="ENFORCED",
        comparison_tokens=[{"symbol": "OGCAT", "mint": "OrigMint111", "mc_usd": 50_000_000}],
        config=cfg,
    )
    assert cls2 == "SUBSTANTIATED_VAMP"
    assert ev2 == "SUBSTANTIATED"

    cls3, ev3 = classify_vamp_evidence(0.95, vamp_mode="DISABLED", comparison_tokens=[], config=cfg)
    assert cls3 == "DISABLED"
    assert ev3 == "DISABLED"


@pytest.mark.asyncio
async def test_cached_vamp_never_increments_strikes_and_eviction_logs_before_removal(tmp_path: Path) -> None:
    db = AgentDatabase(db_path=str(tmp_path / "vamp_strikes.duckdb"), starting_sol=0.7)
    cand = _make_cand()
    old_added = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    db.upsert_watchlist_entry(
        {
            "mint": MINT_CATBOY,
            "symbol": "CatBoy",
            "pair_address": PAIR_CATBOY,
            "added_at": old_added,
            "safety_passed": True,
            "entry_liquidity_usd": 55_000.0,
            "candidate": cand.model_dump(),
        }
    )

    cfg = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        CHART_ENABLED_STRATEGIES="AI_DIRECTED_ENTRY",
        AI_DIRECTED_ENTRY_ENABLED=True,
        VAMPIRE_ASSESSMENT_MODE="ENFORCED",
        VAMP_WARN_THRESHOLD=0.75,
        VAMP_EVICT_THRESHOLD=0.85,
        AI_DIRECTED_MIN_SOAK_SECONDS=30.0,
    )

    sequence = [
        # 1. Fresh assessment #1 -> strike 1
        AlphaDecision(
            mint=MINT_CATBOY,
            symbol="CatBoy",
            narrative_strength=2.5,
            momentum_quality=2.2,
            is_copycat_vamp=0.77,
            action="WATCH",
            action_confidence=0.55,
            rationale="Fresh #1",
            from_narrative_cache=False,
            assessment_id="assess-1",
            assessed_at=datetime.now(timezone.utc).isoformat(),
            vamp_mode="ENFORCED",
            vamp_classification="SUBSTANTIATED_VAMP",
            vamp_evidence_status="SUBSTANTIATED",
            vamp_comparison_tokens=[{"symbol": "OGCAT", "mint": "Orig1"}],
        ),
        # 2. Cached replay of assessment #1 -> MUST NOT increment strike!
        AlphaDecision(
            mint=MINT_CATBOY,
            symbol="CatBoy",
            narrative_strength=2.5,
            momentum_quality=2.2,
            is_copycat_vamp=0.77,
            action="WATCH",
            action_confidence=0.55,
            rationale="[Cache] replay of #1",
            from_narrative_cache=True,
            assessment_id="assess-1",
            assessed_at=datetime.now(timezone.utc).isoformat(),
            vamp_mode="ENFORCED",
            vamp_classification="SUBSTANTIATED_VAMP",
            vamp_evidence_status="SUBSTANTIATED",
            vamp_comparison_tokens=[{"symbol": "OGCAT", "mint": "Orig1"}],
        ),
        # 3. Distinct fresh assessment #2 -> strike 2 -> EVICT + log BEFORE removal!
        AlphaDecision(
            mint=MINT_CATBOY,
            symbol="CatBoy",
            narrative_strength=2.5,
            momentum_quality=2.2,
            is_copycat_vamp=0.78,
            action="WATCH",
            action_confidence=0.55,
            rationale="Fresh #2",
            from_narrative_cache=False,
            assessment_id="assess-2",
            assessed_at=datetime.now(timezone.utc).isoformat(),
            vamp_mode="ENFORCED",
            vamp_classification="SUBSTANTIATED_VAMP",
            vamp_evidence_status="SUBSTANTIATED",
            vamp_comparison_tokens=[{"symbol": "OGCAT", "mint": "Orig1"}],
        ),
    ]
    idx_box = {"i": 0}

    class _SeqDecisionClient(GeminiDecisionClient):
        async def evaluate_batch(self, *args: Any, **kwargs: Any) -> dict[str, AlphaDecision]:
            d = sequence[idx_box["i"]]
            idx_box["i"] += 1
            return {MINT_CATBOY: d}

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=[]))) as http:
        client = _SeqDecisionClient(api_key="test")
        gecko = _NoopGecko(cfg)
        jup = _NoopJupiter(cfg)

        # Tick 1 (Fresh #1): strike 1, remains on watchlist
        await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg, db=db, http_client=http, decision_client=client, jupiter=jup, gecko=gecko,
        )
        wl1 = db.get_watchlist()
        assert len(wl1) == 1 and wl1[0]["vamp_strikes"] == 1

        # Tick 2 (Cache replay): strike MUST stay 1, NOT evicted!
        await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg, db=db, http_client=http, decision_client=client, jupiter=jup, gecko=gecko,
        )
        wl2 = db.get_watchlist()
        assert len(wl2) == 1 and wl2[0]["vamp_strikes"] == 1
        assert not db.is_on_cooldown(MINT_CATBOY)

        # Tick 3 (Distinct Fresh #2): strike 2 -> evicted AND logged to decisions_log & action_log!
        await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg, db=db, http_client=http, decision_client=client, jupiter=jup, gecko=gecko,
        )
        assert len(db.get_watchlist()) == 0
        assert db.is_on_cooldown(MINT_CATBOY)
        evict_actions = [a for a in db.get_action_log(actions=["EVICT"]) if a["asset_id"] == MINT_CATBOY]
        assert len(evict_actions) == 1 and evict_actions[0]["reason"] == "VAMP_2_STRIKES"
        decs = db.get_recent_decisions(limit=10)
        assert any(d["mint"] == MINT_CATBOY and d["scores"].get("entry_reason") == "EVICTED:VAMP_2_STRIKES" for d in decs)
    db.close()


def test_advisory_mode_treats_existing_vamp_cooldown_as_non_blocking_while_preserving_safety_veto(tmp_path: Path) -> None:
    db = AgentDatabase(db_path=str(tmp_path / "adv_cd.duckdb"), starting_sol=0.7)
    ledger = StateLedger(db)

    # Existing VAMP_2_STRIKES cooldown preserved in DB (not cleared)
    db.set_cooldown(MINT_CATBOY, minutes=20.0, reason="VAMP_2_STRIKES")
    cd_adv = db.get_cooldown_detail(MINT_CATBOY, vampire_mode="ADVISORY")
    assert cd_adv is not None
    assert cd_adv["advisory_non_blocking"] is True
    assert db.is_on_cooldown(MINT_CATBOY, ignore_vampire_cooldowns=True) is False
    assert db.is_on_cooldown(MINT_CATBOY, ignore_vampire_cooldowns=False) is True

    # Under ADVISORY mode, reserve_buy_slot allows entry without deleting the cooldown record
    res, err = ledger.reserve_buy_slot(
        lane="chart_slot",
        mint=MINT_CATBOY,
        required_sol=0.10,
        max_lane_positions=1,
        max_open_positions=2,
        daily_max_loss_pct=0.25,
        vampire_mode="ADVISORY",
    )
    assert res is not None and err is None
    ledger.release_buy_reservation(res.reservation_id)
    # Cooldown row is still intact in DuckDB!
    assert db.is_on_cooldown(MINT_CATBOY, ignore_vampire_cooldowns=False) is True

    # Mandatory SAFETY veto remains strictly blocking even in ADVISORY mode
    db.set_cooldown("SafetyMint111", minutes=60.0, reason="SAFETY:MINT_AUTH_ACTIVE")
    res_s, err_s = ledger.reserve_buy_slot(
        lane="chart_slot",
        mint="SafetyMint111",
        required_sol=0.10,
        max_lane_positions=1,
        max_open_positions=2,
        daily_max_loss_pct=0.25,
        vampire_mode="ADVISORY",
    )
    assert res_s is None
    assert err_s is not None and "SAFETY_COOLDOWN_VETO" in err_s
    db.close()
