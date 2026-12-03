"""Alpha node: OHLCV context + AI_DIRECTED_ENTRY (paper-only) + deterministic strategies."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Any

import httpx

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.dexscreener import (
    fetch_dexscreener_pairs_batched,
    pair_to_candidate,
    select_pinned_dexscreener_pair,
)
from chibi.clients.geckoterminal import (
    GeckoTerminalClient,
    evaluate_ohlcv_provenance,
    normalize_and_filter_candles,
)
from chibi.clients.gemini_decisions import (
    GeminiDecisionClient,
    compute_local_opportunity_signal,
    needs_fresh_autonomous_reassessment,
)
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import (
    AlphaDecision,
    CandidateToken,
    EligibilityGateResult,
    FocusState,
    PendingOrder,
)
from chibi.domain.pool_identity import is_valid_pool_address
from chibi.storage.database import AgentDatabase, utc_now
from chibi.storage.market_snapshots import MarketSnapshotStore
from chibi.strategies.scalper_engine import evaluate_scalper_entry

logger = logging.getLogger("chibi.engine.alpha")


def evaluate_gemini_autonomous_eligibility(
    cand: CandidateToken,
    dec: AlphaDecision,
    *,
    soak_seconds: float,
    safety_passed: bool,
    config: AgentConfig,
    now_ts: float | None = None,
) -> tuple[bool, str, list[EligibilityGateResult], list[str], list[str]]:
    """Evaluate mandatory-only gates for paper-only GEMINI_AUTONOMOUS_ENTRY.

    Fresh Gemini Decision 1 is the sole discretionary authority: narrative score,
    momentum score, absolute 1h volume, vampire score, chart setups, breakout scores,
    and legacy hunting lanes NEVER veto entry in this mode.
    """
    gates: list[EligibilityGateResult] = []
    eval_now = now_ts if now_ts is not None else utc_now().timestamp()

    def _add(
        gate: str,
        category: str,
        mode: str,
        observed: Any,
        threshold: Any,
        status: str,
        detail: str,
    ) -> None:
        gates.append(
            EligibilityGateResult(
                gate=gate,
                category=category,  # type: ignore[arg-type]
                mode=mode,  # type: ignore[arg-type]
                observed=observed,
                threshold=threshold,
                status=status,  # type: ignore[arg-type]
                detail=detail,
            )
        )

    # 1. Paper-only mode (MANDATORY)
    _add(
        "paper_only_mode",
        "MANDATORY",
        "ENFORCED",
        config.EXECUTION_MODE,
        "paper",
        "PASS" if config.EXECUTION_MODE == "paper" else "FAIL",
        "PAPER_MODE_OK" if config.EXECUTION_MODE == "paper" else "GEMINI_AUTONOMOUS_PAPER_ONLY",
    )

    # 2. Mode enabled (MANDATORY)
    _add(
        "gemini_autonomous_enabled",
        "MANDATORY",
        "ENFORCED",
        bool(config.GEMINI_AUTONOMOUS_ENTRY_ENABLED),
        True,
        "PASS" if config.GEMINI_AUTONOMOUS_ENTRY_ENABLED else "FAIL",
        "ENABLED" if config.GEMINI_AUTONOMOUS_ENTRY_ENABLED else "GEMINI_AUTONOMOUS_DISABLED",
    )

    # 3. Token safety (MANDATORY)
    _add(
        "token_safety",
        "MANDATORY",
        "ENFORCED",
        bool(safety_passed),
        True,
        "PASS" if safety_passed else "FAIL",
        "SAFETY_PASSED" if safety_passed else "SAFETY_UNVERIFIED",
    )

    # 4. Watchlist soak (MANDATORY)
    soak_ok = soak_seconds >= config.GEMINI_AUTONOMOUS_MIN_SOAK_SECONDS
    _add(
        "watchlist_soak",
        "MANDATORY",
        "ENFORCED",
        round(soak_seconds, 1),
        config.GEMINI_AUTONOMOUS_MIN_SOAK_SECONDS,
        "PASS" if soak_ok else "FAIL",
        f"SOAKED ({int(soak_seconds)}s)"
        if soak_ok
        else f"SOAKING ({int(soak_seconds)}/{int(config.GEMINI_AUTONOMOUS_MIN_SOAK_SECONDS)}s)",
    )

    # 5. Valid pinned pool identity (MANDATORY)
    pool_ok = is_valid_pool_address(cand.pair_address, cand.mint)
    _add(
        "pool_identity",
        "MANDATORY",
        "ENFORCED",
        cand.pair_address or None,
        "valid_solana_pool_address",
        "PASS" if pool_ok else "FAIL",
        "PINNED_POOL_VALID" if pool_ok else "INVALID_PINNED_POOL",
    )

    # 6. Fresh Gemini provenance (MANDATORY — never authorize cache, fallback, or error)
    is_api_error = dec.assessment_source == "decision_api_error" or dec.rationale.startswith("Decision API error")
    is_fallback = dec.assessment_source == "deterministic_fallback" or str(dec.assessment_id or "").startswith("fb-")
    is_cached = dec.from_narrative_cache or dec.assessment_source == "narrative_cache"
    if is_api_error:
        _add("decision_provenance", "MANDATORY", "ENFORCED", "decision_api_error", "gemini_live", "FAIL", "DECISION_API_ERROR")
    elif is_fallback:
        _add("decision_provenance", "MANDATORY", "ENFORCED", "deterministic_fallback", "gemini_live", "FAIL", "FALLBACK_DECISION_NOT_AUTHORIZED")
    elif is_cached:
        _add("decision_provenance", "MANDATORY", "ENFORCED", "narrative_cache", "gemini_live", "FAIL", "CACHED_DECISION_NOT_AUTHORIZED")
    else:
        _add("decision_provenance", "MANDATORY", "ENFORCED", "gemini_live", "gemini_live", "PASS", "FRESH_GEMINI_DECISION")

    # 7. Assessment freshness (MANDATORY)
    age_sec: float | None = None
    if dec.assessed_at:
        try:
            dt = datetime.fromisoformat(dec.assessed_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_sec = max(0.0, eval_now - dt.timestamp())
        except Exception:
            age_sec = None
    fresh_ok = age_sec is not None and age_sec <= config.GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS
    _add(
        "assessment_freshness",
        "MANDATORY",
        "ENFORCED",
        round(age_sec, 1) if age_sec is not None else None,
        config.GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS,
        "PASS" if fresh_ok else "FAIL",
        f"FRESH ({int(age_sec)}s)" if (fresh_ok and age_sec is not None) else "STALE_ASSESSMENT",
    )

    # 8. Fresh Gemini action == BUY (MANDATORY)
    action_ok = dec.action == "BUY"
    _add(
        "ai_action",
        "MANDATORY",
        "ENFORCED",
        dec.action,
        "BUY",
        "PASS" if action_ok else "FAIL",
        "AI_ACTION_BUY" if action_ok else f"AI_ACTION_{dec.action}",
    )

    # 9. Minimum BUY confidence >= 0.65 (MANDATORY)
    conf_ok = dec.action_confidence >= config.GEMINI_AUTONOMOUS_MIN_CONFIDENCE
    _add(
        "buy_confidence",
        "MANDATORY",
        "ENFORCED",
        round(dec.action_confidence, 4),
        config.GEMINI_AUTONOMOUS_MIN_CONFIDENCE,
        "PASS" if conf_ok else "FAIL",
        f"CONFIDENCE_OK ({int(dec.action_confidence * 100)}%)"
        if conf_ok
        else f"LOW_CONFIDENCE ({int(dec.action_confidence * 100)}% < {int(config.GEMINI_AUTONOMOUS_MIN_CONFIDENCE * 100)}%)",
    )

    # 10. Market data integrity — fail-closed on missing/non-finite/malformed data (MANDATORY)
    market_data_valid = (
        math.isfinite(cand.market_cap_usd)
        and cand.market_cap_usd > 0
        and math.isfinite(cand.liquidity_usd)
        and cand.liquidity_usd > 0
        and math.isfinite(cand.volume_1h_usd)
        and cand.volume_1h_usd >= 0
    )
    _add(
        "market_data_integrity",
        "MANDATORY",
        "ENFORCED",
        {
            "mc_usd": cand.market_cap_usd if math.isfinite(cand.market_cap_usd) else str(cand.market_cap_usd),
            "liq_usd": cand.liquidity_usd if math.isfinite(cand.liquidity_usd) else str(cand.liquidity_usd),
            "vol_1h_usd": cand.volume_1h_usd if math.isfinite(cand.volume_1h_usd) else str(cand.volume_1h_usd),
        },
        "finite_positive_mc_liq_nonneg_vol",
        "PASS" if market_data_valid else "FAIL",
        "MARKET_DATA_VALID" if market_data_valid else "MISSING_OR_MALFORMED_MARKET_DATA",
    )

    # 11. Autonomous minimum liquidity ($10,000 paper-only; legacy MIN_LIQUIDITY_USD in live) (MANDATORY)
    min_liq = config.gemini_autonomous_min_liquidity_usd()
    liq_ok = math.isfinite(cand.liquidity_usd) and cand.liquidity_usd >= min_liq
    _add(
        "minimum_liquidity",
        "MANDATORY",
        "ENFORCED",
        round(cand.liquidity_usd, 2) if math.isfinite(cand.liquidity_usd) else None,
        min_liq,
        "PASS" if liq_ok else "FAIL",
        f"LIQUIDITY_OK (${cand.liquidity_usd:,.0f})"
        if liq_ok
        else (f"LOW_LIQUIDITY (${cand.liquidity_usd:,.0f} < ${min_liq:,.0f})" if math.isfinite(cand.liquidity_usd) else "LOW_LIQUIDITY (invalid)"),
    )

    # 12. Market-cap bounds (observation bounds in paper; legacy bounds in live) (MANDATORY)
    min_mc, max_mc = config.gemini_autonomous_mc_bounds()
    mc_ok = math.isfinite(cand.market_cap_usd) and (min_mc <= cand.market_cap_usd <= max_mc)
    _add(
        "market_cap_bounds",
        "MANDATORY",
        "ENFORCED",
        round(cand.market_cap_usd, 2) if math.isfinite(cand.market_cap_usd) else None,
        {"min_usd": min_mc, "max_usd": max_mc},
        "PASS" if mc_ok else "FAIL",
        f"MC_OK (${cand.market_cap_usd:,.0f})"
        if mc_ok
        else (f"MC_OUT_OF_RANGE (${cand.market_cap_usd:,.0f})" if math.isfinite(cand.market_cap_usd) else "MC_OUT_OF_RANGE (invalid)"),
    )

    blocking_reasons = [g.detail for g in gates if g.status == "FAIL"]
    if blocking_reasons:
        return False, " | ".join(blocking_reasons), gates, blocking_reasons, []
    return True, "APPROVED:GEMINI_AUTONOMOUS_ENTRY", gates, [], []


def select_fair_autonomous_batch(
    safe_entries: list[dict[str, Any]],
    *,
    batch_size: int,
    fair_share_slots: int,
) -> list[dict[str, Any]]:
    """Fair candidate scheduler: reserve slots for unassessed / least-recently-assessed tokens
    so the highest-ranked tokens cannot indefinitely monopolize fresh Gemini evaluations.
    """
    if len(safe_entries) <= batch_size:
        return list(safe_entries)
    fair_n = max(0, min(fair_share_slots, batch_size // 2))
    rank_n = max(1, batch_size - fair_n)

    def _rank_key(w: dict[str, Any]) -> float:
        return float((w.get("leg2_breakdown") or {}).get("rank_score") or 0.0)

    def _staleness_key(w: dict[str, Any]) -> tuple[int, str]:
        sc = w.get("latest_scores") or {}
        if sc.get("assessment_source") != "gemini_live" or not sc.get("assessed_at"):
            return (0, str(w.get("added_at") or ""))
        return (1, str(sc.get("assessed_at") or ""))

    ranked = sorted(safe_entries, key=_rank_key, reverse=True)
    chosen: list[dict[str, Any]] = []
    chosen_mints: set[str] = set()

    for w in ranked[:rank_n]:
        chosen.append(w)
        chosen_mints.add(w["mint"])

    remaining = [w for w in safe_entries if w["mint"] not in chosen_mints]
    remaining.sort(key=_staleness_key)
    for w in remaining[: batch_size - len(chosen)]:
        chosen.append(w)
        chosen_mints.add(w["mint"])

    return chosen


def evaluate_ai_directed_eligibility(
    cand: CandidateToken,
    dec: AlphaDecision,
    *,
    soak_seconds: float,
    safety_passed: bool,
    config: AgentConfig,
    allow_cache_for_refresh: bool = False,
) -> tuple[bool, str, list[EligibilityGateResult], list[str], list[str]]:
    """Evaluate ALL paper-only AI_DIRECTED_ENTRY gates without short-circuiting.

    Returns (eligible, summary_reason, gates, blocking_reasons, advisory_flags).
    """
    gates: list[EligibilityGateResult] = []

    def _add(
        gate: str,
        category: str,
        mode: str,
        observed: Any,
        threshold: Any,
        status: str,
        detail: str,
    ) -> None:
        gates.append(
            EligibilityGateResult(
                gate=gate,
                category=category,  # type: ignore[arg-type]
                mode=mode,  # type: ignore[arg-type]
                observed=observed,
                threshold=threshold,
                status=status,  # type: ignore[arg-type]
                detail=detail,
            )
        )

    # 1. Paper-only execution mode (MANDATORY)
    _add(
        "paper_only_mode",
        "MANDATORY",
        "ENFORCED",
        config.EXECUTION_MODE,
        "paper",
        "PASS" if config.EXECUTION_MODE == "paper" else "FAIL",
        "PAPER_MODE_OK" if config.EXECUTION_MODE == "paper" else "PAPER_ONLY_LIVE_BLOCKED",
    )

    # 2. AI_DIRECTED_ENTRY enabled (MANDATORY)
    _add(
        "ai_directed_enabled",
        "MANDATORY",
        "ENFORCED",
        bool(config.AI_DIRECTED_ENTRY_ENABLED),
        True,
        "PASS" if config.AI_DIRECTED_ENTRY_ENABLED else "FAIL",
        "ENABLED" if config.AI_DIRECTED_ENTRY_ENABLED else "AI_DIRECTED_DISABLED",
    )

    # 3. Token safety (MANDATORY)
    _add(
        "token_safety",
        "MANDATORY",
        "ENFORCED",
        bool(safety_passed),
        True,
        "PASS" if safety_passed else "FAIL",
        "SAFETY_PASSED" if safety_passed else "SAFETY_UNVERIFIED",
    )

    # 4. Watchlist soak (MANDATORY)
    soak_ok = soak_seconds >= config.AI_DIRECTED_MIN_SOAK_SECONDS
    _add(
        "watchlist_soak",
        "MANDATORY",
        "ENFORCED",
        round(soak_seconds, 1),
        config.AI_DIRECTED_MIN_SOAK_SECONDS,
        "PASS" if soak_ok else "FAIL",
        f"SOAKED ({int(soak_seconds)}s)"
        if soak_ok
        else f"SOAKING ({int(soak_seconds)}/{int(config.AI_DIRECTED_MIN_SOAK_SECONDS)}s)",
    )

    # 5. Valid pinned pool identity (MANDATORY)
    pool_ok = is_valid_pool_address(cand.pair_address, cand.mint)
    _add(
        "pool_identity",
        "MANDATORY",
        "ENFORCED",
        cand.pair_address or None,
        "valid_solana_pool_address",
        "PASS" if pool_ok else "FAIL",
        "PINNED_POOL_VALID" if pool_ok else "INVALID_PINNED_POOL",
    )

    # 6. Decision provenance — never auto-authorize fallback, API error, or unrefreshed cache (MANDATORY)
    is_api_error = dec.assessment_source == "decision_api_error" or dec.rationale.startswith("Decision API error")
    is_fallback = dec.assessment_source == "deterministic_fallback" or str(dec.assessment_id or "").startswith("fb-")
    is_cached = dec.from_narrative_cache or dec.assessment_source == "narrative_cache"
    if is_api_error:
        _add("decision_provenance", "MANDATORY", "ENFORCED", "decision_api_error", "gemini_live", "FAIL", "DECISION_API_ERROR")
    elif is_fallback:
        _add(
            "decision_provenance",
            "MANDATORY",
            "ENFORCED",
            "deterministic_fallback",
            "gemini_live",
            "FAIL",
            "FALLBACK_DECISION_NOT_AUTHORIZED",
        )
    elif is_cached:
        if allow_cache_for_refresh:
            _add(
                "decision_provenance",
                "MANDATORY",
                "ENFORCED",
                f"narrative_cache ({dec.cache_age_seconds}s)" if dec.cache_age_seconds is not None else "narrative_cache",
                "gemini_live",
                "ADVISORY",
                "CACHED_DECISION_REQUIRES_FRESH_GEMINI",
            )
        else:
            _add(
                "decision_provenance",
                "MANDATORY",
                "ENFORCED",
                f"narrative_cache ({dec.cache_age_seconds}s)" if dec.cache_age_seconds is not None else "narrative_cache",
                "gemini_live",
                "FAIL",
                "STALE_CACHED_DECISION_NOT_AUTHORIZED",
            )
    else:
        _add("decision_provenance", "MANDATORY", "ENFORCED", "gemini_live", "gemini_live", "PASS", "FRESH_GEMINI_DECISION")

    # 7. AI recommended action (MANDATORY)
    action_ok = dec.action == "BUY"
    _add(
        "ai_action",
        "MANDATORY",
        "ENFORCED",
        dec.action,
        "BUY",
        "PASS" if action_ok else "FAIL",
        "AI_ACTION_BUY" if action_ok else f"AI_ACTION_{dec.action}",
    )

    # 8. Minimum BUY confidence (MANDATORY)
    conf_ok = dec.action_confidence >= config.AI_DIRECTED_MIN_CONFIDENCE
    _add(
        "buy_confidence",
        "MANDATORY",
        "ENFORCED",
        round(dec.action_confidence, 4),
        config.AI_DIRECTED_MIN_CONFIDENCE,
        "PASS" if conf_ok else "FAIL",
        f"CONFIDENCE_OK ({int(dec.action_confidence * 100)}%)"
        if conf_ok
        else f"LOW_CONFIDENCE ({int(dec.action_confidence * 100)}% < {int(config.AI_DIRECTED_MIN_CONFIDENCE * 100)}%)",
    )

    # 9. Standalone narrative score (DISCRETIONARY: ENFORCED | ADVISORY | DISABLED)
    narr_mode = config.ai_directed_narrative_mode()
    if narr_mode == "DISABLED":
        _add("narrative_score", "DISCRETIONARY", "DISABLED", round(dec.narrative_strength, 2), config.AI_DIRECTED_MIN_NARRATIVE_SCORE, "SKIPPED", "NARRATIVE_GATE_DISABLED")
    elif dec.narrative_strength >= config.AI_DIRECTED_MIN_NARRATIVE_SCORE:
        _add("narrative_score", "DISCRETIONARY", narr_mode, round(dec.narrative_strength, 2), config.AI_DIRECTED_MIN_NARRATIVE_SCORE, "PASS", f"NARRATIVE_OK ({dec.narrative_strength:.1f})")
    elif narr_mode == "ENFORCED":
        _add("narrative_score", "DISCRETIONARY", "ENFORCED", round(dec.narrative_strength, 2), config.AI_DIRECTED_MIN_NARRATIVE_SCORE, "FAIL", f"LOW_NARRATIVE ({dec.narrative_strength:.1f} < {config.AI_DIRECTED_MIN_NARRATIVE_SCORE:.1f})")
    else:
        _add("narrative_score", "DISCRETIONARY", "ADVISORY", round(dec.narrative_strength, 2), config.AI_DIRECTED_MIN_NARRATIVE_SCORE, "ADVISORY", f"LOW_NARRATIVE_ADVISORY:{dec.narrative_strength:.1f}<{config.AI_DIRECTED_MIN_NARRATIVE_SCORE:.1f}")

    # 10. Standalone momentum score (DISCRETIONARY: ENFORCED | ADVISORY | DISABLED)
    mom_mode = config.ai_directed_momentum_mode()
    if mom_mode == "DISABLED":
        _add("momentum_score", "DISCRETIONARY", "DISABLED", round(dec.momentum_quality, 2), config.AI_DIRECTED_MIN_MOMENTUM_SCORE, "SKIPPED", "MOMENTUM_GATE_DISABLED")
    elif dec.momentum_quality >= config.AI_DIRECTED_MIN_MOMENTUM_SCORE:
        _add("momentum_score", "DISCRETIONARY", mom_mode, round(dec.momentum_quality, 2), config.AI_DIRECTED_MIN_MOMENTUM_SCORE, "PASS", f"MOMENTUM_OK ({dec.momentum_quality:.1f})")
    elif mom_mode == "ENFORCED":
        _add("momentum_score", "DISCRETIONARY", "ENFORCED", round(dec.momentum_quality, 2), config.AI_DIRECTED_MIN_MOMENTUM_SCORE, "FAIL", f"LOW_MOMENTUM ({dec.momentum_quality:.1f} < {config.AI_DIRECTED_MIN_MOMENTUM_SCORE:.1f})")
    else:
        _add("momentum_score", "DISCRETIONARY", "ADVISORY", round(dec.momentum_quality, 2), config.AI_DIRECTED_MIN_MOMENTUM_SCORE, "ADVISORY", f"LOW_MOMENTUM_ADVISORY:{dec.momentum_quality:.1f}<{config.AI_DIRECTED_MIN_MOMENTUM_SCORE:.1f}")

    # 11. Vampire suspicion (DISCRETIONARY: ENFORCED | ADVISORY | DISABLED)
    vamp_mode = config.vampire_mode()
    if vamp_mode == "DISABLED":
        _add("vampire_suspicion", "DISCRETIONARY", "DISABLED", round(dec.is_copycat_vamp, 3), config.AI_DIRECTED_MAX_VAMP_SCORE, "SKIPPED", "VAMP_GATE_DISABLED")
    elif (
        vamp_mode == "ENFORCED"
        and dec.vamp_evidence_status == "SUBSTANTIATED"
        and dec.is_copycat_vamp > config.AI_DIRECTED_MAX_VAMP_SCORE
    ):
        _add("vampire_suspicion", "DISCRETIONARY", "ENFORCED", round(dec.is_copycat_vamp, 3), config.AI_DIRECTED_MAX_VAMP_SCORE, "FAIL", f"HIGH_VAMP ({dec.is_copycat_vamp:.2f} > {config.AI_DIRECTED_MAX_VAMP_SCORE:.2f})")
    elif dec.is_copycat_vamp > config.AI_DIRECTED_MAX_VAMP_SCORE:
        _add("vampire_suspicion", "DISCRETIONARY", vamp_mode, round(dec.is_copycat_vamp, 3), config.AI_DIRECTED_MAX_VAMP_SCORE, "ADVISORY", f"VAMP_ADVISORY:{dec.is_copycat_vamp:.2f}({dec.vamp_classification})")
    else:
        _add("vampire_suspicion", "DISCRETIONARY", vamp_mode, round(dec.is_copycat_vamp, 3), config.AI_DIRECTED_MAX_VAMP_SCORE, "PASS", f"VAMP_CLEAR ({dec.is_copycat_vamp:.2f})")

    # 12. Market data integrity — fail-closed on missing, non-finite, or malformed data (MANDATORY)
    market_data_valid = (
        math.isfinite(cand.market_cap_usd)
        and cand.market_cap_usd > 0
        and math.isfinite(cand.liquidity_usd)
        and cand.liquidity_usd > 0
        and math.isfinite(cand.volume_1h_usd)
        and cand.volume_1h_usd >= 0
    )
    _add(
        "market_data_integrity",
        "MANDATORY",
        "ENFORCED",
        {
            "mc_usd": cand.market_cap_usd if math.isfinite(cand.market_cap_usd) else str(cand.market_cap_usd),
            "liq_usd": cand.liquidity_usd if math.isfinite(cand.liquidity_usd) else str(cand.liquidity_usd),
            "vol_1h_usd": cand.volume_1h_usd if math.isfinite(cand.volume_1h_usd) else str(cand.volume_1h_usd),
        },
        "finite_positive_mc_liq_nonneg_vol",
        "PASS" if market_data_valid else "FAIL",
        "MARKET_DATA_VALID" if market_data_valid else "MISSING_OR_MALFORMED_MARKET_DATA",
    )

    # 13. Minimum liquidity (MANDATORY)
    liq_ok = math.isfinite(cand.liquidity_usd) and cand.liquidity_usd >= config.MIN_LIQUIDITY_USD
    _add(
        "minimum_liquidity",
        "MANDATORY",
        "ENFORCED",
        round(cand.liquidity_usd, 2) if math.isfinite(cand.liquidity_usd) else None,
        config.MIN_LIQUIDITY_USD,
        "PASS" if liq_ok else "FAIL",
        f"LIQUIDITY_OK (${cand.liquidity_usd:,.0f})"
        if liq_ok
        else (f"LOW_LIQUIDITY (${cand.liquidity_usd:,.0f})" if math.isfinite(cand.liquidity_usd) else "LOW_LIQUIDITY (invalid)"),
    )

    # 14. Market-cap bounds — independent paper-only AI-directed bounds (MANDATORY)
    min_mc, max_mc = config.ai_directed_mc_bounds()
    mc_ok = math.isfinite(cand.market_cap_usd) and (min_mc <= cand.market_cap_usd <= max_mc)
    _add(
        "market_cap_bounds",
        "MANDATORY",
        "ENFORCED",
        round(cand.market_cap_usd, 2) if math.isfinite(cand.market_cap_usd) else None,
        {"min_usd": min_mc, "max_usd": max_mc},
        "PASS" if mc_ok else "FAIL",
        f"MC_OK (${cand.market_cap_usd:,.0f})"
        if mc_ok
        else (f"MC_OUT_OF_RANGE (${cand.market_cap_usd:,.0f})" if math.isfinite(cand.market_cap_usd) else "MC_OUT_OF_RANGE (invalid)"),
    )

    # 15. 1h volume (DISCRETIONARY: ENFORCED | ADVISORY | DISABLED)
    vol_mode = config.ai_directed_volume_mode()
    if vol_mode == "DISABLED":
        _add("volume_1h", "DISCRETIONARY", "DISABLED", round(cand.volume_1h_usd, 2) if math.isfinite(cand.volume_1h_usd) else None, config.MIN_VOL_1H_USD, "SKIPPED", "VOLUME_GATE_DISABLED")
    elif math.isfinite(cand.volume_1h_usd) and cand.volume_1h_usd >= config.MIN_VOL_1H_USD:
        _add("volume_1h", "DISCRETIONARY", vol_mode, round(cand.volume_1h_usd, 2), config.MIN_VOL_1H_USD, "PASS", f"VOLUME_1H_OK (${cand.volume_1h_usd:,.0f})")
    elif vol_mode == "ENFORCED":
        _add("volume_1h", "DISCRETIONARY", "ENFORCED", round(cand.volume_1h_usd, 2) if math.isfinite(cand.volume_1h_usd) else None, config.MIN_VOL_1H_USD, "FAIL", f"LOW_VOLUME_1H (${cand.volume_1h_usd:,.0f})" if math.isfinite(cand.volume_1h_usd) else "LOW_VOLUME_1H (invalid)")
    else:
        _add("volume_1h", "DISCRETIONARY", "ADVISORY", round(cand.volume_1h_usd, 2) if math.isfinite(cand.volume_1h_usd) else None, config.MIN_VOL_1H_USD, "ADVISORY", f"LOW_VOLUME_1H_ADVISORY:${cand.volume_1h_usd:,.0f}" if math.isfinite(cand.volume_1h_usd) else "LOW_VOLUME_1H_ADVISORY:invalid")

    blocking_reasons = [g.detail for g in gates if g.status == "FAIL"]
    advisory_flags = [g.detail for g in gates if g.status == "ADVISORY"]

    if blocking_reasons:
        return False, " | ".join(blocking_reasons), gates, blocking_reasons, advisory_flags

    if advisory_flags:
        return True, f"APPROVED:AI_DIRECTED_ENTRY [{', '.join(advisory_flags)}]", gates, [], advisory_flags
    return True, "APPROVED:AI_DIRECTED_ENTRY", gates, [], []


def evaluate_ai_directed_gates(
    cand: CandidateToken,
    dec: AlphaDecision,
    *,
    soak_seconds: float,
    safety_passed: bool,
    config: AgentConfig,
) -> tuple[bool, str]:
    """Evaluate paper-only AI_DIRECTED_ENTRY gates. Returns (eligible, exact_reason)."""
    ok, reason, _, _, _ = evaluate_ai_directed_eligibility(
        cand,
        dec,
        soak_seconds=soak_seconds,
        safety_passed=safety_passed,
        config=config,
    )
    return ok, reason


async def run_alpha_node(
    state: dict[str, Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    http_client: httpx.AsyncClient,
    decision_client: GeminiDecisionClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    birdeye: BirdeyeClient | None = None,
    snapshots: MarketSnapshotStore | None = None,
) -> dict[str, Any]:
    """Evaluate safe watchlist candidates and emit at most one PendingOrder BUY."""
    now_dt = utc_now()
    now_ts = now_dt.timestamp()
    enabled_strats = config.enabled_chart_strategies()
    gemini_autonomous_active = config.is_gemini_autonomous_active()
    ai_directed_active = (not gemini_autonomous_active) and config.is_ai_directed_active()
    deterministic_strats = enabled_strats - {"GEMINI_AUTONOMOUS_ENTRY", "AI_DIRECTED_ENTRY"}

    watchlist = await asyncio.to_thread(db.get_watchlist)
    safe_mints = {
        c["mint"] for c in (state.get("safe_candidates") or []) if isinstance(c, dict) and c.get("mint")
    }
    safe_entries = [w for w in watchlist if w["mint"] in safe_mints and w.get("safety_passed")]
    batch_limit = max(1, int(config.AI_CANDIDATE_BATCH_SIZE))
    if gemini_autonomous_active:
        safe_entries = select_fair_autonomous_batch(
            safe_entries,
            batch_size=batch_limit,
            fair_share_slots=config.GEMINI_AUTONOMOUS_FAIR_SHARE_SLOTS,
        )
    else:
        safe_entries.sort(
            key=lambda w: float((w.get("leg2_breakdown") or {}).get("rank_score") or 0.0),
            reverse=True,
        )
        safe_entries = safe_entries[:batch_limit]
    if not safe_entries:
        return {"pending_order": None}

    candidates: list[CandidateToken] = []
    soak_sec_by_mint: dict[str, float] = {}
    scalper_by_mint: dict[str, Any] = {}
    bt_score_by_mint: dict[str, int] = {}

    # 1. Contextual OHLCV + Scalper/Breakout telemetry
    # In GEMINI_AUTONOMOUS_ENTRY, NEVER block the critical AI assessment path on OHLCV network calls;
    # consume fresh cached candles in 0ms or enqueue for non-blocking background enrichment.
    ohlcv_status_by_mint: dict[str, str] = {}
    ohlcv_age_by_mint: dict[str, float | None] = {}
    for idx_e, entry in enumerate(safe_entries):
        cand = CandidateToken.model_validate(entry["candidate"])
        candidates.append(cand)
        try:
            added_dt = datetime.fromisoformat(entry["added_at"])
            if added_dt.tzinfo is None:
                added_dt = added_dt.replace(tzinfo=timezone.utc)
            soak_sec = max(0.0, (now_dt - added_dt).total_seconds())
        except Exception:
            soak_sec = 0.0
        soak_sec_by_mint[cand.mint] = soak_sec
        soak_min = soak_sec / 60.0

        candles = []
        tf = "5m"
        ohlcv_ok = False
        ohlcv_last_ok_at = now_ts
        ohlcv_source = "unavailable"

        if cand.pair_address:
            if gemini_autonomous_active:
                be_res1 = (
                    birdeye.get_cached_ohlcv(cand.pair_address, interval="1m", limit=60, now_ts=now_ts)
                    if (birdeye is not None and birdeye.is_configured)
                    else None
                )
                be_closed1 = (
                    normalize_and_filter_candles(be_res1.candles, bar_seconds=60, decision_ts=now_ts)
                    if be_res1 is not None
                    else []
                )
                if be_res1 is not None and len(be_closed1) >= 15:
                    candles = be_closed1
                    tf = "1m_birdeye"
                    ohlcv_ok = True
                    ohlcv_last_ok_at = be_res1.last_ok_at or now_ts
                    ohlcv_source = be_res1.source
                    ohlcv_status_by_mint[cand.mint] = "birdeye_1m_candles"
                    ohlcv_age_by_mint[cand.mint] = round(max(0.0, now_ts - ohlcv_last_ok_at), 1)
                else:
                    if birdeye is not None and birdeye.is_configured:
                        birdeye.enqueue_enrichment(cand.mint, cand.pair_address, priority=1 if idx_e < 4 else 2, now_ts=now_ts)
                    res5 = gecko.get_cached_ohlcv(cand.pair_address, aggregate=5, now_ts=now_ts)
                    if res5 is not None:
                        ok5, _ = evaluate_ohlcv_provenance(
                            res5, max_cache_age_seconds=config.OHLCV_CACHE_SECONDS, now_ts=now_ts
                        )
                        closed5 = normalize_and_filter_candles(res5.candles, bar_seconds=300, decision_ts=now_ts) if ok5 else []
                        if ok5 and len(closed5) >= 12:
                            candles = closed5
                            tf = "5m"
                            ohlcv_ok = True
                            ohlcv_last_ok_at = res5.last_ok_at or now_ts
                            ohlcv_source = res5.source
                            ohlcv_status_by_mint[cand.mint] = "fresh_5m_candles"
                            ohlcv_age_by_mint[cand.mint] = round(max(0.0, now_ts - ohlcv_last_ok_at), 1)
                        else:
                            res1 = gecko.get_cached_ohlcv(cand.pair_address, aggregate=1, now_ts=now_ts)
                            ok1 = False
                            closed1 = []
                            if res1 is not None:
                                ok1, _ = evaluate_ohlcv_provenance(
                                    res1, max_cache_age_seconds=config.OHLCV_CACHE_SECONDS, now_ts=now_ts
                                )
                                closed1 = normalize_and_filter_candles(res1.candles, bar_seconds=60, decision_ts=now_ts) if ok1 else []
                            if ok1 and len(closed1) >= 15:
                                candles = closed1
                                tf = "1m_fallback"
                                ohlcv_ok = True
                                ohlcv_last_ok_at = res1.last_ok_at or now_ts
                                ohlcv_source = res1.source
                                ohlcv_status_by_mint[cand.mint] = "fresh_1m_fallback_candles"
                                ohlcv_age_by_mint[cand.mint] = round(max(0.0, now_ts - ohlcv_last_ok_at), 1)
                            else:
                                if res1 is None:
                                    gecko.enqueue_ohlcv_enrichment(
                                        cand.pair_address,
                                        aggregate=1,
                                        limit=30,
                                        priority=1 if idx_e < 3 else 2,
                                        allow_1m_fallback=False,
                                        now_ts=now_ts,
                                    )
                                ohlcv_status_by_mint[cand.mint] = "insufficient_5m_1m_queued"
                                ohlcv_age_by_mint[cand.mint] = None
                    else:
                        gecko.enqueue_ohlcv_enrichment(
                            cand.pair_address,
                            aggregate=5,
                            limit=30,
                            priority=1 if idx_e < 3 else 2,
                            now_ts=now_ts,
                        )
                        ohlcv_status_by_mint[cand.mint] = (
                            "unavailable_backoff" if gecko.is_backoff_active(now_ts) else "unavailable_queued"
                        )
                        ohlcv_age_by_mint[cand.mint] = None
            elif not gecko.is_backoff_active(now_ts):
                res5 = await gecko.fetch_ohlcv(http_client, cand.pair_address, aggregate=5, limit=30)
                ok5, _ = evaluate_ohlcv_provenance(
                    res5, max_cache_age_seconds=config.OHLCV_CACHE_SECONDS, now_ts=now_ts
                )
                closed5 = normalize_and_filter_candles(res5.candles, bar_seconds=300, decision_ts=now_ts) if ok5 else []
                if ok5 and len(closed5) >= 12:
                    candles = closed5
                    tf = "5m"
                    ohlcv_ok = True
                    ohlcv_last_ok_at = res5.last_ok_at or now_ts
                    ohlcv_source = res5.source
                elif ok5 and len(closed5) < 12 and not gecko.is_backoff_active(now_ts):
                    res1 = await gecko.fetch_ohlcv(http_client, cand.pair_address, aggregate=1, limit=30)
                    ok1, _ = evaluate_ohlcv_provenance(
                        res1, max_cache_age_seconds=config.OHLCV_CACHE_SECONDS, now_ts=now_ts
                    )
                    closed1 = normalize_and_filter_candles(res1.candles, bar_seconds=60, decision_ts=now_ts) if ok1 else []
                    if ok1 and len(closed1) >= 15:
                        candles = closed1
                        tf = "1m_fallback"
                        ohlcv_ok = True
                        ohlcv_last_ok_at = res1.last_ok_at or now_ts
                        ohlcv_source = res1.source

        sig = evaluate_scalper_entry(
            candles if ohlcv_ok else [],
            timeframe=tf,
            time_in_slot_minutes=soak_min,
            buys_5m=cand.buys_5m,
            sells_5m=cand.sells_5m,
            buys_1h=cand.buys_1h,
            config=config,
        )
        scalper_by_mint[cand.mint] = sig
        if sig.breakout_telemetry is not None:
            bt_score_by_mint[cand.mint] = sig.breakout_telemetry.score
            if ohlcv_ok:
                gecko.cache_breakout_telemetry(
                    cand.mint,
                    sig.breakout_telemetry.model_dump(),
                    ohlcv_last_ok_at=ohlcv_last_ok_at,
                    ohlcv_source=ohlcv_source,
                )

    # 2. Gemini Decisions evaluation
    local_signal_by_mint: dict[str, dict[str, Any]] = {}
    reassess_reason_by_mint: dict[str, str] = {}
    decisions: dict[str, AlphaDecision] = {}

    if gemini_autonomous_active:
        to_assess: list[CandidateToken] = []
        history_by_mint: dict[str, dict[str, Any]] = {}
        for entry in safe_entries:
            mint = entry["mint"]
            cand = next(c for c in candidates if c.mint == mint)
            sig = scalper_by_mint[mint]
            leg2_sc = float(entry.get("leg2_score") or 0.0)
            bt_sc = bt_score_by_mint.get(mint, 0)
            local_sig = compute_local_opportunity_signal(cand, breakout_score=bt_sc, leg2_score=leg2_sc)
            local_signal_by_mint[mint] = local_sig

            snap_summary = (
                snapshots.summarize(
                    mint,
                    pair_address=cand.pair_address,
                    pool_age_seconds=cand.pair_age_seconds,
                    trade_size_sol=config.TRADE_SIZE_SOL,
                    paper_tx_fee_sol=config.PAPER_TX_FEE_SOL,
                    now_ts=now_ts,
                )
                if snapshots is not None
                else None
            )
            cur_market_state = str(snap_summary.get("market_state")) if isinstance(snap_summary, dict) else None
            prev_sc = entry.get("latest_scores") or {}
            need_fresh, r_reason = needs_fresh_autonomous_reassessment(
                cand,
                prev_sc,
                now_ts=now_ts,
                config=config,
                current_market_state=cur_market_state,
            )
            reassess_reason_by_mint[mint] = r_reason
            if need_fresh:
                sec_since_prev: float | None = None
                if prev_sc.get("assessed_at"):
                    try:
                        pdt = datetime.fromisoformat(str(prev_sc["assessed_at"]))
                        if pdt.tzinfo is None:
                            pdt = pdt.replace(tzinfo=timezone.utc)
                        sec_since_prev = max(0.0, now_ts - pdt.timestamp())
                    except Exception:
                        sec_since_prev = None
                history_by_mint[mint] = {
                    "entry_liquidity_usd": float(entry.get("entry_liquidity_usd") or 0.0),
                    "peak_mc": float(entry.get("peak_mc") or 0.0),
                    "low_mc": float(entry.get("low_mc") or 0.0),
                    "soak_seconds": soak_sec_by_mint[mint],
                    "dist_from_1h_high_pct": sig.dist_from_1h_high_pct,
                    "rsi_5m": sig.rsi_5m,
                    "breakout_score": bt_sc if sig.breakout_telemetry else None,
                    "breakout_state": sig.breakout_telemetry.state if sig.breakout_telemetry else None,
                    "leg2_score": leg2_sc,
                    "ohlcv_status": ohlcv_status_by_mint.get(mint, "unavailable_optional_context"),
                    "ohlcv_age_seconds": ohlcv_age_by_mint.get(mint),
                    "sampled_observations": snap_summary,
                    "trade_size_sol": config.TRADE_SIZE_SOL,
                    "paper_tx_fee_sol": config.PAPER_TX_FEE_SOL,
                    "quote_price_impact_pct": None,
                    "prev_supplied_context": prev_sc.get("supplied_context") or {},
                    "seconds_since_prev_assessment": sec_since_prev,
                }
                to_assess.append(cand)
            else:
                # Reuse valid recent fresh Gemini assessment without redundant API call
                reused = AlphaDecision.model_validate(
                    {
                        **prev_sc,
                        "mint": mint,
                        "symbol": cand.symbol,
                    }
                )
                decisions[mint] = reused

        if to_assess:
            # Targeted Jupiter quote enrichment only for top promising candidates (avoids quoting entire universe)
            quote_limit = max(0, int(config.TARGETED_QUOTE_ENRICHMENT_LIMIT))
            min_liq_q = config.gemini_autonomous_min_liquidity_usd()
            quoted = 0
            for qcand in to_assess:
                if quoted >= quote_limit:
                    break
                if qcand.liquidity_usd < min_liq_q or not qcand.pair_address:
                    continue
                quoted += 1
                try:
                    q_resp = await jupiter.fetch_swap_order(
                        http_client,
                        input_mint="So11111111111111111111111111111111111111112",
                        output_mint=qcand.mint,
                        amount_atomic=int(round(config.TRADE_SIZE_SOL * 1e9)),
                    )
                    if isinstance(q_resp, dict) and q_resp.get("priceImpactPct") is not None:
                        raw_imp = float(q_resp["priceImpactPct"])
                        imp_pct = abs(raw_imp) * 100.0 if (raw_imp < 0 and abs(raw_imp) <= 1.0) else abs(raw_imp)
                        if math.isfinite(imp_pct):
                            history_by_mint[qcand.mint]["quote_price_impact_pct"] = round(imp_pct, 3)
                except Exception:
                    pass
            fresh_decisions = await decision_client.evaluate_autonomous_batch(
                to_assess, config=config, history_by_mint=history_by_mint
            )
            decisions.update(fresh_decisions)
    else:
        decisions = await decision_client.evaluate_batch(
            candidates, config=config, breakout_scores=bt_score_by_mint
        )

    approved_pool: list[tuple[CandidateToken, str, AlphaDecision, dict[str, Any]]] = []
    latest_rationale = ""
    decisions_batch: list[dict[str, Any]] = []
    discovery_batch: list[dict[str, Any]] = []
    actions_batch: list[dict[str, Any]] = []
    watchlist_batch: list[dict[str, Any]] = []

    for entry in safe_entries:
        mint = entry["mint"]
        cand = next(c for c in candidates if c.mint == mint)
        sig = scalper_by_mint[mint]
        dec = decisions[mint]
        soak_sec = soak_sec_by_mint[mint]
        leg2_score = float(entry.get("leg2_score") or 0.0)
        latest_rationale = f"${cand.symbol}: {dec.rationale}"

        # Eviction & strike rules:
        # - Cached assessments NEVER increment vamp_strikes or trigger premature eviction.
        # - New-mint candidates get at least min_obs_sec of observation before any eviction.
        # - In ADVISORY or DISABLED mode, vampire scores NEVER trigger eviction/cooldown.
        # - Every eviction logs to decisions_log & action_log BEFORE removing from watchlist.
        vamp_mode = config.vampire_mode()
        min_obs_sec = (
            config.AI_DIRECTED_MIN_SOAK_SECONDS
            if ai_directed_active
            else config.MIN_WATCHLIST_SOAK_MINUTES * 60.0
        )
        vamp_strikes = int(entry.get("vamp_strikes") or 0)
        prev_scores = entry.get("latest_scores") or {}
        last_strike_assess_id = prev_scores.get("last_vamp_strike_assessment_id")
        evict_reason: str | None = None
        evict_cd_min: float = 0.0

        is_fresh_assessment = not dec.from_narrative_cache and not dec.rationale.startswith("Decision API error")
        is_distinct_fresh = is_fresh_assessment and (
            not dec.assessment_id or dec.assessment_id != last_strike_assess_id
        )

        if (
            vamp_mode == "ENFORCED"
            and is_distinct_fresh
            and dec.vamp_evidence_status == "SUBSTANTIATED"
            and soak_sec >= min_obs_sec
        ):
            if dec.is_copycat_vamp >= config.VAMP_EVICT_THRESHOLD:
                evict_reason = "HIGH_VAMP"
                evict_cd_min = config.VAMP_DROP_COOLDOWN_MINUTES
            elif dec.is_copycat_vamp >= config.VAMP_WARN_THRESHOLD:
                vamp_strikes += 1
                last_strike_assess_id = dec.assessment_id
                if vamp_strikes >= 2:
                    evict_reason = "VAMP_2_STRIKES"
                    evict_cd_min = config.VAMP_DROP_COOLDOWN_MINUTES
            else:
                vamp_strikes = 0
        elif vamp_mode != "ENFORCED":
            # In ADVISORY or DISABLED mode, do not accumulate or enforce vampire strikes
            vamp_strikes = 0

        if (
            not gemini_autonomous_active
            and evict_reason is None
            and is_fresh_assessment
            and soak_sec >= min_obs_sec
            and dec.narrative_strength < 2.0
            and dec.momentum_quality < 2.0
        ):
            evict_reason = "LOW_SCORE"
            evict_cd_min = config.LOW_SCORE_COOLDOWN_MINUTES

        if evict_reason is not None:
            dec.approved = False
            dec.entry_eligible = False
            dec.entry_reason = f"EVICTED:{evict_reason}"
            dec.setup_type = sig.setup_type
            dec.leg2_score = leg2_score
            dec.breakout_telemetry = sig.breakout_telemetry.model_dump() if sig.breakout_telemetry else None
            evict_scores = {
                **dec.model_dump(),
                "last_vamp_strike_assessment_id": last_strike_assess_id,
            }
            db.log_decision(
                mint=mint,
                symbol=cand.symbol,
                phase="ENTRY",
                action=dec.action,
                confidence=dec.action_confidence,
                scores=evict_scores,
                rationale=dec.rationale,
                now=now_dt,
            )
            db.log_action(
                mode=config.EXECUTION_MODE,
                action="EVICT",
                symbol=cand.symbol,
                asset_id=mint,
                mc_usd=cand.market_cap_usd,
                liq_usd=cand.liquidity_usd,
                soak_minutes=round(soak_sec / 60.0, 2),
                rsi=sig.rsi_5m,
                leg2_score=leg2_score,
                narrative_score=dec.narrative_strength,
                momentum_score=dec.momentum_quality,
                vamp_score=dec.is_copycat_vamp,
                buy_confidence=dec.action_confidence,
                strategy="AI_DIRECTED_ENTRY" if ai_directed_active else sig.setup_type,
                reason=evict_reason,
                pair_address=cand.pair_address,
                dex_id=cand.dex_id,
            )
            db.remove_from_watchlist(mint)
            db.set_cooldown(mint, minutes=evict_cd_min, reason=evict_reason, now=now_dt)
            logger.info(
                "[Alpha] EVICT $%s | reason=%s | V=%.2f(%s) N=%.1f M=%.1f | fresh=%s",
                cand.symbol,
                evict_reason,
                dec.is_copycat_vamp,
                dec.vamp_classification,
                dec.narrative_strength,
                dec.momentum_quality,
                is_fresh_assessment,
            )
            continue

        # 3. Strategy Qualification
        chosen_strategy = "NONE"
        approved = False
        entry_eligible = False
        entry_reason = ""
        eval_gates: list[EligibilityGateResult] = []
        blocking_reasons: list[str] = []
        advisory_flags: list[str] = []

        if gemini_autonomous_active:
            dec.local_opportunity_signal = local_signal_by_mint.get(mint)
            dec.reassessment_reason = reassess_reason_by_mint.get(mint)
            aut_ok, aut_reason, eval_gates, blocking_reasons, advisory_flags = evaluate_gemini_autonomous_eligibility(
                cand,
                dec,
                soak_seconds=soak_sec,
                safety_passed=bool(entry.get("safety_passed", False)),
                config=config,
                now_ts=now_ts,
            )
            if aut_ok:
                approved = True
                entry_eligible = True
                chosen_strategy = "GEMINI_AUTONOMOUS_ENTRY"
                entry_reason = aut_reason
            else:
                entry_reason = aut_reason
        elif ai_directed_active:
            ai_ok, ai_reason, eval_gates, blocking_reasons, advisory_flags = evaluate_ai_directed_eligibility(
                cand,
                dec,
                soak_seconds=soak_sec,
                safety_passed=bool(entry.get("safety_passed", False)),
                config=config,
                allow_cache_for_refresh=True,
            )
            if ai_ok:
                # Never allow a stale cached BUY to authorize execution — refresh live market + Gemini decision!
                if dec.from_narrative_cache or dec.assessment_source == "narrative_cache":
                    live_pairs = await fetch_dexscreener_pairs_batched(http_client, config, [mint])
                    pinned, pin_status = select_pinned_dexscreener_pair(
                        live_pairs, mint=mint, pair_address=cand.pair_address
                    )
                    if pinned is None or pin_status not in ("MATCHED", "INCOMPLETE_DATA"):
                        ai_ok = False
                        ai_reason = f"FRESH_MARKET_UNAVAILABLE ({pin_status})"
                        blocking_reasons = [ai_reason]
                    else:
                        cand = pair_to_candidate(
                            pinned,
                            discovery_source=cand.discovery_source,
                            boost_amount=cand.boost_amount,
                            now_ts=now_ts,
                        )
                        fresh_map = await decision_client.evaluate_batch(
                            [cand],
                            config=config,
                            breakout_scores=bt_score_by_mint,
                            force_refresh=True,
                        )
                        dec = fresh_map[mint]
                        latest_rationale = f"${cand.symbol}: {dec.rationale}"
                        ai_ok, ai_reason, eval_gates, blocking_reasons, advisory_flags = evaluate_ai_directed_eligibility(
                            cand,
                            dec,
                            soak_seconds=soak_sec,
                            safety_passed=bool(entry.get("safety_passed", False)),
                            config=config,
                            allow_cache_for_refresh=False,
                        )
                        if not ai_ok:
                            ai_reason = f"FRESH_RECHECK:{ai_reason}"
            elif dec.from_narrative_cache or dec.assessment_source == "narrative_cache":
                # Re-evaluate strictly for recorded telemetry so cached BUY is never shown as authorized
                _, ai_reason, eval_gates, blocking_reasons, advisory_flags = evaluate_ai_directed_eligibility(
                    cand,
                    dec,
                    soak_seconds=soak_sec,
                    safety_passed=bool(entry.get("safety_passed", False)),
                    config=config,
                    allow_cache_for_refresh=False,
                )

            if ai_ok:
                approved = True
                entry_eligible = True
                chosen_strategy = "AI_DIRECTED_ENTRY"
                entry_reason = ai_reason
                dec.low_volume_advisory = any("LOW_VOLUME_1H_ADVISORY" in f for f in advisory_flags)
            else:
                entry_reason = ai_reason

        # Deterministic chart strategies (only if enabled alongside or instead of AI_DIRECTED_ENTRY)
        if not approved and deterministic_strats:
            standard_approved = (
                dec.action == "BUY"
                and dec.action_confidence >= config.MIN_BUY_CONFIDENCE
                and dec.is_copycat_vamp <= config.MAX_VAMP_ENTRY
                and dec.narrative_strength >= config.MIN_NARRATIVE_SCORE
                and dec.momentum_quality >= config.MIN_MOMENTUM_SCORE
            )
            leg2_fast_track = (
                "LEG2_ENTRY" in deterministic_strats
                and leg2_score >= 70.0
                and dec.is_copycat_vamp <= config.MAX_VAMP_ENTRY
                and dec.momentum_quality >= 2.8
                and (
                    (dec.action == "BUY" and dec.action_confidence >= 0.55)
                    or (dec.action == "WATCH" and leg2_score >= 80.0)
                )
            )
            setup_allowed = sig.setup_type in deterministic_strats
            pool_ok = (
                is_valid_pool_address(cand.pair_address, mint)
                if sig.setup_type == "BREAKOUT_IGNITION"
                else True
            )
            if (standard_approved or leg2_fast_track) and sig.eligible and setup_allowed and pool_ok:
                approved = True
                entry_eligible = True
                chosen_strategy = sig.setup_type
                entry_reason = f"APPROVED:{sig.setup_type}"
            elif not entry_reason:
                entry_reason = sig.reason or "DETERMINISTIC_GATES_UNMET"

        dec.approved = approved
        dec.entry_eligible = entry_eligible
        dec.entry_reason = entry_reason
        dec.eligibility_gates = eval_gates
        dec.blocking_reasons = blocking_reasons
        dec.advisory_flags = advisory_flags
        dec.execution_attempted = False
        if approved:
            dec.execution_outcome = "APPROVED_PENDING_SELECTION"
        elif dec.assessment_source in ("narrative_cache", "deterministic_fallback", "decision_api_error"):
            dec.execution_outcome = (
                "BLOCKED_CACHE_OR_FALLBACK"
                if any("FALLBACK" in r or "CACHED" in r or "API_ERROR" in r for r in blocking_reasons)
                else "BLOCKED_BY_GATES"
            )
        else:
            dec.execution_outcome = "BLOCKED_BY_GATES"
        dec.setup_type = chosen_strategy if approved else sig.setup_type
        dec.leg2_score = leg2_score
        dec.breakout_telemetry = sig.breakout_telemetry.model_dump() if sig.breakout_telemetry else None

        scores_payload = {
            **dec.model_dump(),
            "last_vamp_strike_assessment_id": last_strike_assess_id,
        }
        decisions_batch.append(
            {
                "timestamp": now_dt.isoformat(),
                "mint": mint,
                "symbol": cand.symbol,
                "phase": "ENTRY",
                "action": dec.action,
                "confidence": dec.action_confidence,
                "scores": scores_payload,
                "rationale": dec.rationale,
            }
        )
        discovery_batch.append(
            {
                "mint": mint,
                "symbol": cand.symbol,
                "discovery_source": cand.discovery_source,
                "stage": "ALPHA_DECISION_1",
                "disposition": "APPROVED" if approved else "DEFERRED",
                "reason": entry_reason or dec.action,
                "mc_usd": cand.market_cap_usd,
                "liq_usd": cand.liquidity_usd,
                "vol_1h_usd": cand.volume_1h_usd,
                "pool_age_seconds": cand.pair_age_seconds,
                "provenance": dec.assessment_source,
            }
        )
        actions_batch.append(
            {
                "mode": config.EXECUTION_MODE,
                "action": "DECISION_1",
                "symbol": cand.symbol,
                "asset_id": mint,
                "mc_usd": cand.market_cap_usd,
                "liq_usd": cand.liquidity_usd,
                "soak_minutes": round(soak_sec / 60.0, 2),
                "rsi": sig.rsi_5m,
                "leg2_score": leg2_score,
                "narrative_score": dec.narrative_strength,
                "momentum_score": dec.momentum_quality,
                "vamp_score": dec.is_copycat_vamp,
                "buy_confidence": dec.action_confidence,
                "breakout_score": sig.breakout_telemetry.score if sig.breakout_telemetry else None,
                "breakout_state": sig.breakout_telemetry.state if sig.breakout_telemetry else None,
                "strategy": chosen_strategy if approved else ("AI_DIRECTED_ENTRY" if ai_directed_active else sig.setup_type),
                "reason": entry_reason,
                "pair_address": cand.pair_address,
                "dex_id": cand.dex_id,
            }
        )
        watchlist_batch.append(
            {
                **entry,
                "vamp_strikes": vamp_strikes,
                "rsi_5m": sig.rsi_5m,
                "setup_type": chosen_strategy if approved else sig.setup_type,
                "scalper_eligible": entry_eligible if ai_directed_active else sig.eligible,
                "dist_from_1h_high_pct": sig.dist_from_1h_high_pct,
                "last_evaluated_at": now_dt.isoformat(),
                "latest_scores": scores_payload,
                "candidate": cand.model_dump(),
            }
        )
        if approved:
            approved_pool.append((cand, chosen_strategy, dec, entry))

        logger.info(
            "[Alpha] $%s | action=%s(%.0f%%) N=%.1f M=%.1f V=%.2f | strat=%s | approved=%s | reason=%s",
            cand.symbol,
            dec.action,
            dec.action_confidence * 100,
            dec.narrative_strength,
            dec.momentum_quality,
            dec.is_copycat_vamp,
            chosen_strategy if approved else ("AI_DIRECTED" if ai_directed_active else sig.setup_type),
            approved,
            entry_reason,
        )

    await asyncio.to_thread(
        db.flush_alpha_batch,
        decisions=decisions_batch,
        discovery_events=discovery_batch,
        actions=actions_batch,
        watchlist_entries=watchlist_batch,
        max_discovery_rows=config.DISCOVERY_TELEMETRY_MAX_ROWS,
    )
    if latest_rationale:
        await asyncio.to_thread(db.set_last_decision_rationale, latest_rationale)

    if not approved_pool:
        return {"pending_order": None, "last_decision_rationale": latest_rationale}

    # Winner Selection
    approved_pool.sort(
        key=lambda item: (
            item[2].action_confidence,
            (item[2].continuation_quality + item[2].entry_timing_quality - item[2].exhaustion_risk)
            if gemini_autonomous_active
            else (item[2].narrative_strength + item[2].momentum_quality),
            0.0 if gemini_autonomous_active else -item[2].is_copycat_vamp,
        ),
        reverse=True,
    )
    winner_cand, winner_strat, winner_dec, _ = approved_pool[0]
    for loser_cand, _, loser_dec, _ in approved_pool[1:]:
        if loser_dec.assessment_id:
            db.update_decision_execution_outcome(
                loser_dec.assessment_id,
                mint=loser_cand.mint,
                execution_attempted=False,
                execution_outcome="DEFERRED_NOT_WINNER",
            )

    # Phase E4A Provenance Capture
    approval_price_native = winner_cand.price_native
    approval_price_source = "dexscreener_pinned_pool_native" if approval_price_native else None
    approval_obs_at = now_dt.isoformat()
    if is_valid_pool_address(winner_cand.pair_address, winner_cand.mint):
        live_pairs = await fetch_dexscreener_pairs_batched(http_client, config, [winner_cand.mint])
        pinned, status = select_pinned_dexscreener_pair(
            live_pairs, mint=winner_cand.mint, pair_address=winner_cand.pair_address
        )
        if pinned and status in ("MATCHED", "INCOMPLETE_DATA") and pinned.get("priceNative"):
            try:
                approval_price_native = float(pinned["priceNative"])
                approval_price_source = "dexscreener_pinned_pool_native"
            except (TypeError, ValueError):
                pass

    decimals = winner_cand.token_decimals
    if decimals is None:
        _, dec_map = await jupiter.fetch_prices_in_sol(http_client, [winner_cand.mint])
        decimals = dec_map.get(winner_cand.mint, 6)

    order = PendingOrder(
        lane="chart_slot",
        side="BUY",
        mint=winner_cand.mint,
        symbol=winner_cand.symbol,
        pair_address=winner_cand.pair_address or None,
        dex_id=winner_cand.dex_id or None,
        amount_atomic=int(round(config.TRADE_SIZE_SOL * 1e9)),
        token_decimals=decimals,
        strategy=winner_strat,
        reason=(
            winner_strat
            if winner_strat in ("GEMINI_AUTONOMOUS_ENTRY", "AI_DIRECTED_ENTRY")
            else f"ALPHA_{winner_strat}"
        ),
        rationale=winner_dec.rationale,
        entry_confidence=winner_dec.action_confidence,
        entry_assessment_source=winner_dec.assessment_source,
        entry_assessed_at=winner_dec.assessed_at or now_dt.isoformat(),
        assessment_id=winner_dec.assessment_id,
        entry_origin="AI",
        management_ownership="AI_MANAGED",
        entry_price_usd=winner_cand.price_usd if winner_cand.price_usd > 0 else None,
        low_volume_advisory=winner_dec.low_volume_advisory,
        volume_1h_at_entry_usd=winner_cand.volume_1h_usd,
        target_state=FocusState.IN_POSITION.value,
        entry_liquidity_usd=winner_cand.liquidity_usd,
        approved_at=now_dt.isoformat(),
        approval_price_native=approval_price_native,
        approval_price_observed_at=approval_obs_at,
        approval_price_source=approval_price_source,
        approval_pair_address=winner_cand.pair_address or None,
    )

    operating_mode = str(db.get_state(now=now_dt).get("operating_mode") or "AUTO").upper()
    if operating_mode == "MANUAL":
        if winner_dec.assessment_id:
            db.update_decision_execution_outcome(
                winner_dec.assessment_id,
                mint=winner_cand.mint,
                execution_attempted=False,
                execution_outcome="SUPPRESSED_MANUAL_MODE",
            )
        logger.info(
            "[Alpha] Operating mode MANUAL — suppressing autonomous BUY for $%s (%s)",
            winner_cand.symbol,
            winner_cand.mint[:8],
        )
        return {"pending_order": None, "last_decision_rationale": latest_rationale}

    if operating_mode == "ASSISTED":
        import uuid

        prop = db.create_assisted_proposal(
            {
                "proposal_id": f"prop-{uuid.uuid4().hex[:10]}",
                "mint": winner_cand.mint,
                "symbol": winner_cand.symbol,
                "pair_address": winner_cand.pair_address or None,
                "dex_id": winner_cand.dex_id or None,
                "amount_sol": config.TRADE_SIZE_SOL,
                "strategy": winner_strat,
                "confidence": winner_dec.action_confidence,
                "rationale": winner_dec.rationale,
                "order": order.model_dump(),
            }
        )
        if winner_dec.assessment_id:
            db.update_decision_execution_outcome(
                winner_dec.assessment_id,
                mint=winner_cand.mint,
                execution_attempted=False,
                execution_outcome=f"PROPOSED_ASSISTED_MODE:{prop.get('proposal_id')}",
            )
        logger.info(
            "[Alpha] Operating mode ASSISTED — queued proposal %s for $%s (%s)",
            prop.get("proposal_id"),
            winner_cand.symbol,
            winner_cand.mint[:8],
        )
        return {"pending_order": None, "last_decision_rationale": latest_rationale}

    if winner_dec.assessment_id:
        db.update_decision_execution_outcome(
            winner_dec.assessment_id,
            mint=winner_cand.mint,
            execution_attempted=True,
            execution_outcome="QUEUED_FOR_EXECUTION",
        )
    return {"pending_order": order.model_dump(), "last_decision_rationale": latest_rationale}
