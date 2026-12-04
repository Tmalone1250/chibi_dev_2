"""Gemini Decisions API (gemini-decision-1, v1beta) client + 30m narrative cache.

Decision 1 Confidence Semantics (documented empirically from v1beta responses):
- For every `choice` question (e.g. BUY / WATCH / REJECT), `gemini-decision-1`
  returns a normalized posterior probability distribution `probabilities` summing
  to 1.0 (`P(BUY) + P(WATCH) + P(REJECT) = 1.0`).
- `choice` is `argmax(probabilities)`, and `confidence` is `max(probabilities)`
  (`P(choice)`).
- Requiring `action == "BUY"` with `confidence >= 0.65` therefore requires `BUY`
  to hold at least 65% of the full 3-class probability mass (leaving <= 35%
  combined for `WATCH` and `REJECT`).
- CHIBI never inflates, rescales, or manipulates model probabilities and never
  instructs the model to meet a trade quota.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken, PositionAssessment, ReentryDecision

logger = logging.getLogger("chibi.clients.gemini_decisions")

NARRATIVE_CACHE_TTL_SECONDS = 1800.0

NARRATIVE_RUBRIC = [
    "0: No discernible meme, dead or gibberish branding.",
    "1: Weak or stale derivative with negligible cultural hook.",
    "2: Generic memecoin theme with mediocre differentiation.",
    "3: Solid relatable meme/narrative with modest viral potential.",
    "4: Strong, timely cultural narrative with high organic attention.",
    "5: Breakout flagship narrative with viral social momentum.",
]

MOMENTUM_RUBRIC = [
    "0: Collapsing volume and heavy sell pressure.",
    "1: Weak, choppy tape with stalling buyers.",
    "2: Flat or inconsistent momentum lacking follow-through.",
    "3: Constructive uptrend with healthy buyer participation.",
    "4: Strong accelerating breakout with sustained buy-side flow.",
    "5: Explosive high-conviction momentum runner with dominant buy flow.",
]

LEG2_MOMENTUM_RUBRIC = [
    "0: Complete breakdown with no buyer defense.",
    "1: Weak bounce on fading volume.",
    "2: Tentative stabilization without clear buyer absorption.",
    "3: Developing higher low with improving 5m buy ratio.",
    "4: Strong curl off retrace low with decisive buyer reclaim.",
    "5: High-velocity Leg 2 breakout reclaiming trend with heavy buy flow.",
]

CONTINUATION_RUBRIC = [
    "0: Fading demand, falling volume, or active distribution.",
    "1: Weak/choppy participation with poor follow-through.",
    "2: Flat or ambiguous flow; insufficient expansion evidence.",
    "3: Developing demand with rising volume and net buyer participation.",
    "4: Strong multi-horizon expansion or healthy pullback recovery with broad buyers.",
    "5: High-conviction sustained expansion with accelerating organic demand.",
]

ENTRY_TIMING_RUBRIC = [
    "0: Severe top-chasing at vertical highs or broken structure.",
    "1: Late/extended entry with poor reward-to-risk headroom.",
    "2: Unclear structure or insufficient observation history.",
    "3: Acceptable entry near developing expansion or early consolidation.",
    "4: Constructive pullback recovery, higher-low base, or fresh expansion onset.",
    "5: Optimal early-expansion or pullback-reclaim entry with low friction.",
]

EXHAUSTION_RISK_RUBRIC = [
    "0: Minimal exhaustion/distribution risk; early in expansion.",
    "1: Low risk; healthy buyer absorption and modest move so far.",
    "2: Moderate risk; some profit-taking or thinning margin.",
    "3: Elevated risk; steep recent run, weakening flow, or large sells appearing.",
    "4: High exhaustion/distribution risk; parabolic extension or heavy sell imbalance.",
    "5: Extreme blow-off top or active rug/distribution.",
]


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def normalize_decision_answers(result: Any) -> dict[str, dict[str, Any]]:
    raw_answers = _extract_attr(result, "answers", None)
    if raw_answers is None and isinstance(result, dict):
        raw_answers = result
    normalized: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_answers, dict):
        return normalized
    for q_key, ans in raw_answers.items():
        ans_type = _extract_attr(ans, "type", "")
        entry: dict[str, Any] = {
            "type": ans_type,
            "confidence": float(_extract_attr(ans, "confidence", 0.0) or 0.0),
        }
        if ans_type == "score" or _extract_attr(ans, "score", None) is not None:
            entry["score"] = float(_extract_attr(ans, "score", 0.0) or 0.0)
        if ans_type == "noul" or _extract_attr(ans, "noul", None) is not None:
            noul_val = _extract_attr(ans, "noul", None)
            if noul_val is None:
                noul_val = _extract_attr(ans, "probability", 0.0)
            entry["noul"] = float(noul_val or 0.0)
        if ans_type == "choice" or _extract_attr(ans, "choice", None) is not None:
            choice_val = _extract_attr(ans, "choice", None)
            if choice_val is None:
                choice_val = _extract_attr(ans, "answer", "")
            entry["choice"] = str(choice_val or "")
            probs = _extract_attr(ans, "probabilities", None)
            if isinstance(probs, dict):
                entry["probabilities"] = {str(k): float(v) for k, v in probs.items()}
                if not entry["choice"] and probs:
                    entry["choice"] = max(probs, key=lambda k: probs[k])
        normalized[q_key] = entry
    return normalized


def classify_vamp_evidence(
    is_copycat_vamp: float,
    *,
    vamp_mode: str,
    comparison_tokens: list[dict[str, Any]],
    config: AgentConfig,
) -> tuple[
    Literal["DISABLED", "CLEAR", "UNVERIFIED_SUSPICION", "SUBSTANTIATED_VAMP"],
    Literal["DISABLED", "NO_COMPARATIVE_EVIDENCE", "SUBSTANTIATED"],
]:
    """Distinguish substantiated comparative vampire evidence from unverified model suspicion."""
    if vamp_mode == "DISABLED":
        return "DISABLED", "DISABLED"
    has_comp = len(comparison_tokens) > 0
    threshold = min(config.VAMP_WARN_THRESHOLD, config.AI_DIRECTED_MAX_VAMP_SCORE)
    if has_comp:
        if is_copycat_vamp >= config.VAMP_WARN_THRESHOLD:
            return "SUBSTANTIATED_VAMP", "SUBSTANTIATED"
        return "CLEAR", "SUBSTANTIATED"
    if is_copycat_vamp >= threshold:
        return "UNVERIFIED_SUSPICION", "NO_COMPARATIVE_EVIDENCE"
    return "CLEAR", "NO_COMPARATIVE_EVIDENCE"


def compute_local_opportunity_signal(
    candidate: CandidateToken,
    *,
    breakout_score: int = 0,
    leg2_score: float = 0.0,
) -> dict[str, Any]:
    """Compute a purely local prioritization signal for candidate scheduling.

    IMPORTANT: This is strictly a local ranking heuristic and NEVER produces or
    impersonates a Gemini BUY/WATCH/REJECT decision.
    """
    total_5m = candidate.buys_5m + candidate.sells_5m
    buy_ratio = (candidate.buys_5m / total_5m) if total_5m > 0 else 0.5
    vol_accel = (candidate.volume_5m_usd * 12.0) / max(candidate.volume_1h_usd, 1.0)
    vol_to_liq = candidate.volume_1h_usd / max(candidate.liquidity_usd, 1.0)

    flow_pts = max(0.0, min(35.0, (buy_ratio - 0.35) / 0.35 * 35.0))
    accel_pts = max(0.0, min(25.0, (vol_accel / 3.0) * 25.0))
    price_pts = max(0.0, min(20.0, (candidate.price_change_5m_pct + 5.0) / 25.0 * 20.0))
    struct_pts = max(0.0, min(20.0, (max(breakout_score, leg2_score) / 100.0) * 20.0))
    score = round(min(100.0, flow_pts + accel_pts + price_pts + struct_pts), 1)

    if score >= 68.0 and buy_ratio >= 0.55 and candidate.price_change_5m_pct > -5.0:
        tier = "STRONG"
    elif score >= 45.0:
        tier = "MODERATE"
    else:
        tier = "WEAK"

    return {
        "signal": tier,
        "score": score,
        "buy_ratio_5m": round(buy_ratio, 3),
        "vol_accel_x": round(vol_accel, 2),
        "vol_to_liq_ratio": round(vol_to_liq, 2),
        "is_model_decision": False,
    }


def needs_fresh_autonomous_reassessment(
    cand: CandidateToken,
    prev_scores: Optional[dict[str, Any]],
    *,
    now_ts: float,
    config: AgentConfig,
    current_market_state: Optional[str] = None,
    quote_price_impact_pct: Optional[float] = None,
) -> tuple[bool, str]:
    """Determine whether a candidate requires a fresh Gemini Decision 1 call.

    Returns (needs_refresh, reason). Avoids redundant API calls when a recent
    fresh `gemini_live` assessment is still within TTL and market conditions have
    not materially changed.
    """
    if not prev_scores or prev_scores.get("assessment_source") != "gemini_live":
        return True, "NO_PRIOR_FRESH_ASSESSMENT"
    assessed_at_raw = prev_scores.get("assessed_at")
    if not assessed_at_raw:
        return True, "MISSING_ASSESSED_AT"
    try:
        assessed_dt = datetime.fromisoformat(str(assessed_at_raw))
        if assessed_dt.tzinfo is None:
            assessed_dt = assessed_dt.replace(tzinfo=timezone.utc)
        age_sec = max(0.0, now_ts - assessed_dt.timestamp())
    except Exception:
        return True, "INVALID_ASSESSED_AT"

    if age_sec > config.GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS:
        return True, f"FRESH_TTL_EXPIRED ({int(age_sec)}s>{int(config.GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS)}s)"

    prev_ctx = prev_scores.get("supplied_context") or {}
    reasons: list[str] = []

    prev_mc = float(prev_ctx.get("market_cap_usd") or 0.0)
    if prev_mc > 0 and cand.market_cap_usd > 0:
        mc_delta = abs((cand.market_cap_usd - prev_mc) / prev_mc) * 100.0
        if mc_delta >= config.GEMINI_AUTONOMOUS_REASSESS_MC_DELTA_PCT:
            reasons.append(f"mc_delta={mc_delta:.1f}%")

    prev_liq = float(prev_ctx.get("liquidity_usd") or 0.0)
    if prev_liq > 0 and cand.liquidity_usd > 0:
        liq_delta = abs((cand.liquidity_usd - prev_liq) / prev_liq) * 100.0
        if liq_delta >= config.GEMINI_AUTONOMOUS_REASSESS_LIQ_DELTA_PCT:
            reasons.append(f"liq_delta={liq_delta:.1f}%")

    prev_vol = float(prev_ctx.get("volume_1h_usd") or 0.0)
    if prev_vol > 0 and cand.volume_1h_usd >= 0:
        vol_delta = abs((cand.volume_1h_usd - prev_vol) / prev_vol) * 100.0
        if vol_delta >= config.GEMINI_AUTONOMOUS_REASSESS_VOL_DELTA_PCT:
            reasons.append(f"vol_1h_delta={vol_delta:.1f}%")

    total_5m = cand.buys_5m + cand.sells_5m
    cur_br = (cand.buys_5m / total_5m) if total_5m > 0 else 0.0
    prev_br = prev_ctx.get("buy_ratio_5m")
    if prev_br is not None and total_5m >= 4:
        br_delta = abs(cur_br - float(prev_br))
        if br_delta >= config.GEMINI_AUTONOMOUS_REASSESS_BUY_RATIO_DELTA:
            reasons.append(f"buy_ratio_delta={br_delta:.2f}")

    prev_state = prev_scores.get("market_state") or prev_ctx.get("market_state")
    if current_market_state and prev_state and current_market_state != prev_state:
        if prev_scores.get("action") == "BUY" or current_market_state in ("OVEREXTENDED", "DISTRIBUTION", "EARLY_EXPANSION", "CONTINUATION"):
            reasons.append(f"state={prev_state}->{current_market_state}")

    prev_qimp = prev_ctx.get("quote_price_impact_pct")
    if quote_price_impact_pct is not None and prev_qimp is not None:
        if abs(quote_price_impact_pct - float(prev_qimp)) >= 1.0:
            reasons.append(f"quote_impact={float(prev_qimp):.1f}%->{quote_price_impact_pct:.1f}%")

    if reasons:
        return True, f"MATERIAL_MARKET_CHANGE:{','.join(reasons)}"
    return False, f"RECENT_FRESH_VALID ({int(age_sec)}s)"


def compute_live_momentum_and_action(
    candidate: CandidateToken,
    *,
    narrative_strength: float,
    is_copycat_vamp: float,
    breakout_score: int = 0,
    config: AgentConfig,
    vamp_evidence_status: str = "NO_COMPARATIVE_EVIDENCE",
) -> tuple[float, str, float]:
    """Deterministically recompute momentum_quality (0-5), action, and confidence on cache hit."""
    total_5m = candidate.buys_5m + candidate.sells_5m
    buy_ratio = (candidate.buys_5m / total_5m) if total_5m > 0 else 0.5

    flow_pts = max(0.0, min(1.8, (buy_ratio - 0.35) / 0.35 * 1.8))
    struct_pts = 0.45 + (max(0, min(100, breakout_score)) / 100.0) * 1.35
    vol_ratio = (candidate.volume_5m_usd * 12.0) / max(candidate.volume_1h_usd, 1.0)
    vol_pts = 0.25 + min(1.15, (vol_ratio / 2.0) * 1.15)

    mom = round(min(5.0, flow_pts + struct_pts + vol_pts), 2)
    if (total_5m >= 6 and buy_ratio < 0.35) or candidate.price_change_5m_pct <= -12.0:
        mom = min(mom, 1.40)

    enforce_vamp = config.vampire_mode() == "ENFORCED" and vamp_evidence_status == "SUBSTANTIATED"

    if (enforce_vamp and is_copycat_vamp >= config.VAMP_EVICT_THRESHOLD) or (
        narrative_strength < 2.0 and mom < 2.0
    ):
        return mom, "REJECT", 0.75
    if (
        narrative_strength >= config.MIN_NARRATIVE_SCORE
        and mom >= config.MIN_MOMENTUM_SCORE
        and (not enforce_vamp or is_copycat_vamp <= config.MAX_VAMP_ENTRY)
    ):
        conf = round(min(0.95, 0.55 + (mom / 5.0) * 0.25 + (narrative_strength / 5.0) * 0.15), 2)
        return mom, "BUY", conf
    return mom, "WATCH", 0.55


class GeminiDecisionClient:
    """Wrapper around google-genai v1beta Decisions API with 30m narrative/vamp cache."""

    def __init__(self, *, api_key: str, model: str = "gemini-decision-1") -> None:
        self.api_key = api_key
        self.model = model
        self._narrative_cache: dict[str, dict[str, Any]] = {}
        self._genai_client: Any = None
        self._latencies_ms: deque[float] = deque(maxlen=50)
        self._last_latency_ms: Optional[float] = None
        self._last_assessed_at: Optional[str] = None
        self._total_autonomous_calls: int = 0

    def get_telemetry_snapshot(self) -> dict[str, Any]:
        avg_ms = round(sum(self._latencies_ms) / len(self._latencies_ms), 1) if self._latencies_ms else None
        return {
            "model": self.model,
            "total_autonomous_calls": self._total_autonomous_calls,
            "last_latency_ms": self._last_latency_ms,
            "avg_latency_ms": avg_ms,
            "last_assessed_at": self._last_assessed_at,
        }

    def _get_client(self) -> Any:
        if self._genai_client is None:
            from google import genai

            self._genai_client = genai.Client(
                api_key=self.api_key,
                http_options={"api_version": "v1beta"},
            )
        return self._genai_client

    def get_cached_narrative(self, mint: str, *, now_ts: Optional[float] = None) -> Optional[dict[str, Any]]:
        entry = self._narrative_cache.get(mint)
        if not entry:
            return None
        now = time.time() if now_ts is None else now_ts
        if (now - float(entry["cached_at"])) > NARRATIVE_CACHE_TTL_SECONDS:
            self._narrative_cache.pop(mint, None)
            return None
        return entry

    async def evaluate_batch(
        self,
        candidates: list[CandidateToken],
        *,
        config: AgentConfig,
        breakout_scores: Optional[dict[str, int]] = None,
        comparison_tokens_by_mint: Optional[dict[str, list[dict[str, Any]]]] = None,
        force_refresh: bool = False,
    ) -> dict[str, AlphaDecision]:
        decisions: dict[str, AlphaDecision] = {}
        uncached: list[CandidateToken] = []
        bt_map = breakout_scores or {}
        comp_map = comparison_tokens_by_mint or {}
        vamp_mode = config.vampire_mode()

        now_eval_ts = time.time()
        now_eval_iso = datetime.now(timezone.utc).isoformat()

        def _build_sanitized_context(
            cand: CandidateToken,
            comp_tokens: list[dict[str, Any]],
            prompt_line: Optional[str] = None,
        ) -> dict[str, Any]:
            total_5m = cand.buys_5m + cand.sells_5m
            total_1h = cand.buys_1h + cand.sells_1h
            buy_ratio = round((cand.buys_5m / total_5m), 4) if total_5m > 0 else 0.0
            vol_accel = round((cand.volume_5m_usd * 12.0) / max(cand.volume_1h_usd, 1.0), 3)
            vol_to_liq = round(cand.volume_1h_usd / max(cand.liquidity_usd, 1.0), 3)
            ctx: dict[str, Any] = {
                "symbol": cand.symbol,
                "name": cand.name,
                "mint": cand.mint,
                "pair_address": cand.pair_address,
                "dex_id": cand.dex_id,
                "market_cap_usd": round(cand.market_cap_usd, 2),
                "liquidity_usd": round(cand.liquidity_usd, 2),
                "volume_1h_usd": round(cand.volume_1h_usd, 2),
                "volume_5m_usd": round(cand.volume_5m_usd, 2),
                "vol_accel_x": vol_accel,
                "vol_to_liq_ratio": vol_to_liq,
                "buys_5m": cand.buys_5m,
                "sells_5m": cand.sells_5m,
                "buy_ratio_5m": buy_ratio,
                "txns_1h": total_1h,
                "price_change_5m_pct": round(cand.price_change_5m_pct, 2),
                "price_change_1h_pct": round(cand.price_change_1h_pct, 2),
                "breakout_score": bt_map.get(cand.mint, 0),
                "discovery_source": cand.discovery_source,
                "comparative_tokens_count": len(comp_tokens),
                "comparative_tokens": [
                    str(ct.get("symbol") or ct.get("mint", "")[:6]) for ct in comp_tokens[:3]
                ],
            }
            if prompt_line:
                ctx["prompt_line"] = prompt_line
            return ctx

        for cand in candidates:
            cached = None if force_refresh else self.get_cached_narrative(cand.mint, now_ts=now_eval_ts)
            if cached is not None:
                narr = float(cached["narrative_strength"])
                vamp = float(cached["is_copycat_vamp"])
                comp_tokens = list(cached.get("vamp_comparison_tokens") or [])
                cache_age_sec = round(max(0.0, now_eval_ts - float(cached["cached_at"])), 1)
                vamp_cls, vamp_ev = classify_vamp_evidence(
                    vamp,
                    vamp_mode=vamp_mode,
                    comparison_tokens=comp_tokens,
                    config=config,
                )
                mom, action, conf = compute_live_momentum_and_action(
                    cand,
                    narrative_strength=narr,
                    is_copycat_vamp=vamp,
                    breakout_score=bt_map.get(cand.mint, 0),
                    config=config,
                    vamp_evidence_status=vamp_ev,
                )
                local_summary = (
                    f"[Cache {cache_age_sec:.0f}s] Cached N={narr:.1f} V={vamp:.2f}({vamp_cls}); "
                    f"locally recomputed M={mom:.1f} -> {action} ({conf:.0%})"
                )
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=narr,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=local_summary,
                    local_rationale_summary=local_summary,
                    from_narrative_cache=True,
                    assessment_source="narrative_cache",
                    model_id=str(cached.get("model_id") or self.model),
                    cache_age_seconds=cache_age_sec,
                    cache_origin_assessment_id=cached.get("assessment_id"),
                    assessment_id=f"cache-{uuid.uuid4().hex[:12]}",
                    assessed_at=now_eval_iso,
                    submitted_questions=None,
                    supplied_context=_build_sanitized_context(cand, comp_tokens),
                    returned_scores={
                        "origin_model_returned_scores": cached.get("returned_scores"),
                        "cached_narrative_strength": narr,
                        "cached_is_copycat_vamp": vamp,
                        "local_recomputed_momentum_quality": mom,
                        "local_recomputed_action": action,
                        "local_recomputed_confidence": conf,
                    },
                    vamp_mode=vamp_mode,  # type: ignore[arg-type]
                    vamp_classification=vamp_cls,
                    vamp_evidence_status=vamp_ev,
                    vamp_comparison_tokens=comp_tokens,
                )
            else:
                uncached.append(cand)

        if not uncached:
            return decisions

        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            now_iso = datetime.now(timezone.utc).isoformat()
            for cand in uncached:
                comp_tokens = list(comp_map.get(cand.mint) or [])
                vamp_val = 0.0 if vamp_mode == "DISABLED" else 0.2
                vamp_cls, vamp_ev = classify_vamp_evidence(
                    vamp_val,
                    vamp_mode=vamp_mode,
                    comparison_tokens=comp_tokens,
                    config=config,
                )
                mom, action, conf = compute_live_momentum_and_action(
                    cand,
                    narrative_strength=3.0,
                    is_copycat_vamp=vamp_val,
                    breakout_score=bt_map.get(cand.mint, 0),
                    config=config,
                    vamp_evidence_status=vamp_ev,
                )
                local_summary = (
                    f"Deterministic fallback (GEMINI_API_KEY unset): "
                    f"heuristic N=3.0 M={mom:.1f} -> {action} ({conf:.0%})"
                )
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=3.0,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp_val,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=local_summary,
                    local_rationale_summary=local_summary,
                    from_narrative_cache=False,
                    assessment_source="deterministic_fallback",
                    model_id="deterministic_fallback",
                    cache_age_seconds=None,
                    assessment_id=f"fb-{uuid.uuid4().hex[:10]}",
                    assessed_at=now_iso,
                    submitted_questions=None,
                    supplied_context=_build_sanitized_context(cand, comp_tokens),
                    returned_scores=None,
                    vamp_mode=vamp_mode,  # type: ignore[arg-type]
                    vamp_classification=vamp_cls,
                    vamp_evidence_status=vamp_ev,
                    vamp_comparison_tokens=comp_tokens,
                )
            return decisions

        lines = ["Evaluate each Solana memecoin candidate objectively for momentum entry:"]
        questions: dict[str, dict[str, Any]] = {}
        per_token_questions: dict[str, dict[str, Any]] = {}
        per_token_context: dict[str, dict[str, Any]] = {}
        for idx, cand in enumerate(uncached):
            total_5m = cand.buys_5m + cand.sells_5m
            total_1h = cand.buys_1h + cand.sells_1h
            buy_ratio = (cand.buys_5m / total_5m) if total_5m > 0 else 0.0
            vol_accel = (cand.volume_5m_usd * 12.0) / max(cand.volume_1h_usd, 1.0)
            vol_to_liq = cand.volume_1h_usd / max(cand.liquidity_usd, 1.0)
            tag = f"TOKEN_{idx} ({cand.symbol})"
            prefix = f"t{idx}"
            comp_tokens = list(comp_map.get(cand.mint) or [])
            comp_note = (
                f" | comparative_tokens={len(comp_tokens)} ({', '.join(str(ct.get('symbol') or ct.get('mint', '')[:6]) for ct in comp_tokens[:3])})"
                if comp_tokens
                else " | comparative_tokens=NONE"
            )
            prompt_line = (
                f"[{tag}] name={cand.name} mint={cand.mint} | "
                f"mc=${cand.market_cap_usd:,.0f} | liq=${cand.liquidity_usd:,.0f} | "
                f"vol_1h=${cand.volume_1h_usd:,.0f} | vol_5m=${cand.volume_5m_usd:,.0f} | "
                f"vol_accel={vol_accel:.2f}x | vol_to_liq={vol_to_liq:.2f} | "
                f"5m={cand.buys_5m}B/{cand.sells_5m}S (buy_ratio={buy_ratio:.2f}) | txns_1h={total_1h} | "
                f"d5m={cand.price_change_5m_pct:+.1f}% | d1h={cand.price_change_1h_pct:+.1f}% | "
                f"breakout={bt_map.get(cand.mint, 0)}/100 | src={cand.discovery_source}{comp_note}"
            )
            lines.append(prompt_line)
            per_token_context[cand.mint] = _build_sanitized_context(cand, comp_tokens, prompt_line=prompt_line)
            q_token: dict[str, dict[str, Any]] = {
                "narrative_strength": {
                    "type": "score",
                    "instructions": f"Rate the narrative strength of {tag} from 0 to 5.",
                    "criteria": NARRATIVE_RUBRIC,
                },
                "momentum_quality": {
                    "type": "score",
                    "instructions": f"Rate the momentum quality of {tag} from 0 to 5.",
                    "criteria": MOMENTUM_RUBRIC,
                },
            }
            if vamp_mode != "DISABLED":
                q_token["is_copycat_vamp"] = {
                    "type": "noul",
                    "instructions": (
                        f"Is {tag} a low-effort copycat or vampire derivative trying to mimic a larger existing token? "
                        "If no comparative token evidence is provided, treat this strictly as an unverified advisory signal."
                    ),
                }
            q_token["action"] = {
                "type": "choice",
                "instructions": f"Select the trading action for {tag}.",
                "criteria": {
                    "BUY": "High-conviction momentum & narrative setup ready for immediate entry.",
                    "WATCH": "Interesting setup but needs stronger confirmation before entering.",
                    "REJECT": (
                        "Unattractive, risky, or substantiated copycat token to skip."
                        if vamp_mode == "ENFORCED"
                        else "Unattractive or weak momentum/narrative token to skip."
                    ),
                },
            }
            per_token_questions[cand.mint] = q_token
            for q_name, q_body in q_token.items():
                questions[f"{prefix}_{q_name}"] = q_body

        try:
            logger.info(
                "[Gemini] Calling %s for %d candidate(s): %s",
                self.model,
                len(uncached),
                ", ".join(c.symbol for c in uncached),
            )
            resp = await self._get_client().aio.decisions.create(
                model=self.model,
                input="\n".join(lines),
                questions=questions,
            )
            answers = normalize_decision_answers(resp)
            now_ts = time.time()
            now_iso = datetime.now(timezone.utc).isoformat()
            for idx, cand in enumerate(uncached):
                prefix = f"t{idx}"
                narr_ans = answers.get(f"{prefix}_narrative_strength") or {}
                mom_ans = answers.get(f"{prefix}_momentum_quality") or {}
                vamp_ans = answers.get(f"{prefix}_is_copycat_vamp") or {}
                act_entry = answers.get(f"{prefix}_action") or {}

                narr = float(narr_ans.get("score", 0.0))
                mom = float(mom_ans.get("score", 0.0))
                vamp = 0.0 if vamp_mode == "DISABLED" else float(vamp_ans.get("noul", 0.5))
                act_raw = str(act_entry.get("choice", "WATCH")).upper()
                action = act_raw if act_raw in ("BUY", "WATCH", "REJECT") else "WATCH"
                conf = float(act_entry.get("confidence", 0.5))
                if conf <= 0.0 and isinstance(act_entry.get("probabilities"), dict):
                    conf = float(act_entry["probabilities"].get(action, 0.5))

                returned_scores: dict[str, Any] = {
                    "narrative_strength": narr_ans or {"score": narr},
                    "momentum_quality": mom_ans or {"score": mom},
                    "action": act_entry or {"choice": action, "confidence": conf},
                }
                if vamp_mode != "DISABLED":
                    returned_scores["is_copycat_vamp"] = vamp_ans or {"noul": vamp}

                comp_tokens = list(comp_map.get(cand.mint) or [])
                vamp_cls, vamp_ev = classify_vamp_evidence(
                    vamp,
                    vamp_mode=vamp_mode,
                    comparison_tokens=comp_tokens,
                    config=config,
                )
                assess_id = f"dec-{uuid.uuid4().hex[:12]}"
                local_summary = (
                    f"Local summary ({self.model}): {action} ({conf:.0%}) "
                    f"N={narr:.1f} M={mom:.1f} V={vamp:.2f}({vamp_cls})"
                )

                self._narrative_cache[cand.mint] = {
                    "narrative_strength": narr,
                    "is_copycat_vamp": vamp,
                    "cached_at": now_ts,
                    "assessment_id": assess_id,
                    "assessed_at": now_iso,
                    "model_id": self.model,
                    "returned_scores": returned_scores,
                    "vamp_comparison_tokens": comp_tokens,
                }
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=narr,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=local_summary,
                    local_rationale_summary=local_summary,
                    from_narrative_cache=False,
                    assessment_source="gemini_live",
                    model_id=self.model,
                    cache_age_seconds=None,
                    assessment_id=assess_id,
                    assessed_at=now_iso,
                    submitted_questions=per_token_questions.get(cand.mint),
                    supplied_context=per_token_context.get(cand.mint),
                    returned_scores=returned_scores,
                    vamp_mode=vamp_mode,  # type: ignore[arg-type]
                    vamp_classification=vamp_cls,
                    vamp_evidence_status=vamp_ev,
                    vamp_comparison_tokens=comp_tokens,
                )
        except Exception as exc:
            logger.warning("Gemini Decisions batch call failed: %s", exc)
            err_iso = datetime.now(timezone.utc).isoformat()
            for cand in uncached:
                err_msg = f"Decision API error: {exc}"
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    action="WATCH",
                    rationale=err_msg,
                    local_rationale_summary=err_msg,
                    from_narrative_cache=False,
                    assessment_source="decision_api_error",
                    model_id=self.model,
                    assessment_id=f"err-{uuid.uuid4().hex[:10]}",
                    assessed_at=err_iso,
                    submitted_questions=per_token_questions.get(cand.mint),
                    supplied_context=per_token_context.get(cand.mint),
                    returned_scores=None,
                )

        return decisions

    async def evaluate_autonomous_batch(
        self,
        candidates: list[CandidateToken],
        *,
        config: AgentConfig,
        history_by_mint: Optional[dict[str, dict[str, Any]]] = None,
        comparison_tokens_by_mint: Optional[dict[str, list[dict[str, Any]]]] = None,
    ) -> dict[str, AlphaDecision]:
        """Fresh Gemini Decision 1 evaluation for paper-only GEMINI_AUTONOMOUS_ENTRY.

        Supplies rich, non-fabricated historical market context and clearly separates
        opportunity assessment from downstream mandatory execution safety. Never
        impersonates a Gemini decision using local calculations.
        """
        decisions: dict[str, AlphaDecision] = {}
        if not candidates:
            return decisions

        hist_map = history_by_mint or {}
        comp_map = comparison_tokens_by_mint or {}
        vamp_mode = config.vampire_mode()
        now_iso = datetime.now(timezone.utc).isoformat()

        def _build_autonomous_context(cand: CandidateToken) -> tuple[dict[str, Any], str]:
            h = hist_map.get(cand.mint) or {}
            total_5m = cand.buys_5m + cand.sells_5m
            total_1h = cand.buys_1h + cand.sells_1h
            buy_ratio_5m = round((cand.buys_5m / total_5m), 4) if total_5m > 0 else None
            buy_ratio_1h = round((cand.buys_1h / total_1h), 4) if total_1h > 0 else None
            vol_accel = round((cand.volume_5m_usd * 12.0) / max(cand.volume_1h_usd, 1.0), 3)
            vol_to_liq = round(cand.volume_1h_usd / max(cand.liquidity_usd, 1.0), 3)

            entry_liq = float(h.get("entry_liquidity_usd") or 0.0)
            liq_growth_pct = (
                round(((cand.liquidity_usd - entry_liq) / entry_liq) * 100.0, 2)
                if entry_liq > 0 and cand.liquidity_usd > 0
                else None
            )
            peak_mc = float(h.get("peak_mc") or 0.0)
            low_mc = float(h.get("low_mc") or 0.0)
            mc_from_peak_pct = (
                round(((cand.market_cap_usd - peak_mc) / peak_mc) * 100.0, 2)
                if peak_mc > 0 and cand.market_cap_usd > 0
                else None
            )
            mc_from_low_pct = (
                round(((cand.market_cap_usd - low_mc) / low_mc) * 100.0, 2)
                if low_mc > 0 and cand.market_cap_usd > 0
                else None
            )

            # Deltas since previous fresh assessment (strictly omitted if unavailable)
            prev_ctx = h.get("prev_supplied_context") or {}
            prev_mc = float(prev_ctx.get("market_cap_usd") or 0.0)
            prev_liq = float(prev_ctx.get("liquidity_usd") or 0.0)
            prev_vol = float(prev_ctx.get("volume_1h_usd") or 0.0)
            prev_br = prev_ctx.get("buy_ratio_5m")

            mc_delta_prev = (
                round(((cand.market_cap_usd - prev_mc) / prev_mc) * 100.0, 2)
                if prev_mc > 0 and cand.market_cap_usd > 0
                else None
            )
            liq_delta_prev = (
                round(((cand.liquidity_usd - prev_liq) / prev_liq) * 100.0, 2)
                if prev_liq > 0 and cand.liquidity_usd > 0
                else None
            )
            vol_delta_prev = (
                round(((cand.volume_1h_usd - prev_vol) / prev_vol) * 100.0, 2)
                if prev_vol > 0 and cand.volume_1h_usd >= 0
                else None
            )
            br_delta_prev = (
                round(buy_ratio_5m - float(prev_br), 3)
                if buy_ratio_5m is not None and prev_br is not None
                else None
            )

            comp_tokens = list(comp_map.get(cand.mint) or [])
            samp = h.get("sampled_observations")
            samp_dict = samp if isinstance(samp, dict) else {}
            market_state = str(samp_dict.get("market_state") or "INSUFFICIENT_EVIDENCE")
            quote_imp = h.get("quote_price_impact_pct")
            est_imp = samp_dict.get("estimated_impact_pct")
            trade_sol = float(h.get("trade_size_sol") or config.TRADE_SIZE_SOL)
            fee_sol = float(h.get("paper_tx_fee_sol") or config.PAPER_TX_FEE_SOL)
            rt_fee_pct = round(((2.0 * fee_sol) / max(trade_sol, 1e-6)) * 100.0, 2)
            eff_imp = quote_imp if quote_imp is not None else est_imp
            est_friction = round(float(eff_imp) + rt_fee_pct, 2) if eff_imp is not None else None

            ctx: dict[str, Any] = {
                "symbol": cand.symbol,
                "name": cand.name,
                "mint": cand.mint,
                "pair_address": cand.pair_address,
                "dex_id": cand.dex_id,
                "intelligence_revision": config.INTELLIGENCE_REVISION,
                "market_state": market_state,
                "market_cap_usd": round(cand.market_cap_usd, 2),
                "liquidity_usd": round(cand.liquidity_usd, 2),
                "entry_liquidity_usd": round(entry_liq, 2) if entry_liq > 0 else None,
                "liquidity_change_since_discovery_pct": liq_growth_pct,
                "volume_5m_usd": round(cand.volume_5m_usd, 2),
                "volume_1h_usd": round(cand.volume_1h_usd, 2),
                "vol_accel_x": vol_accel,
                "vol_to_liq_ratio": vol_to_liq,
                "buys_5m": cand.buys_5m,
                "sells_5m": cand.sells_5m,
                "txns_5m": total_5m,
                "buy_ratio_5m": buy_ratio_5m,
                "buys_1h": cand.buys_1h,
                "sells_1h": cand.sells_1h,
                "txns_1h": total_1h,
                "buy_ratio_1h": buy_ratio_1h,
                "price_change_5m_pct": round(cand.price_change_5m_pct, 2),
                "price_change_1h_pct": round(cand.price_change_1h_pct, 2),
                "peak_mc_observed_usd": round(peak_mc, 2) if peak_mc > 0 else None,
                "low_mc_observed_usd": round(low_mc, 2) if low_mc > 0 else None,
                "mc_from_peak_pct": mc_from_peak_pct,
                "mc_from_low_pct": mc_from_low_pct,
                "pool_age_seconds": round(cand.pair_age_seconds, 1) if cand.pair_age_seconds > 0 else None,
                "discovery_soak_seconds": round(float(h.get("soak_seconds") or 0.0), 1),
                "dist_from_1h_high_pct": h.get("dist_from_1h_high_pct"),
                "rsi_5m": h.get("rsi_5m"),
                "breakout_score": h.get("breakout_score"),
                "breakout_state": h.get("breakout_state"),
                "leg2_score": h.get("leg2_score"),
                "ohlcv_status": h.get("ohlcv_status") or "unavailable_optional_context",
                "ohlcv_age_seconds": h.get("ohlcv_age_seconds"),
                "sampled_observations": samp,
                "trade_size_sol": trade_sol,
                "paper_rt_fee_pct": rt_fee_pct,
                "quote_price_impact_pct": quote_imp,
                "estimated_impact_pct": est_imp,
                "estimated_friction_pct": est_friction,
                "discovery_source": cand.discovery_source,
                "seconds_since_prev_assessment": h.get("seconds_since_prev_assessment"),
                "mc_delta_since_prev_pct": mc_delta_prev,
                "liq_delta_since_prev_pct": liq_delta_prev,
                "vol_1h_delta_since_prev_pct": vol_delta_prev,
                "buy_ratio_delta_since_prev": br_delta_prev,
                "comparative_tokens_count": len(comp_tokens),
            }

            traj_bits = []
            for lbl, key in [
                ("15s", "price_change_15s_pct"),
                ("30s", "price_change_30s_pct"),
                ("1m", "price_change_1m_pct"),
                ("3m", "price_change_3m_pct"),
                ("5m", "price_change_5m_pct"),
                ("15m", "price_change_15m_pct"),
            ]:
                if samp_dict.get(key) is not None:
                    traj_bits.append(f"{lbl}={samp_dict[key]:+.1f}%")
            traj_str = " ".join(traj_bits) if traj_bits else f"ds_5m={cand.price_change_5m_pct:+.1f}% ds_1h={cand.price_change_1h_pct:+.1f}%"

            parts = [
                f"state={market_state} dex={cand.dex_id or 'unknown'} src={cand.discovery_source}",
                f"mc=${cand.market_cap_usd:,.0f} liq=${cand.liquidity_usd:,.0f}",
                f"traj({traj_str})",
                f"vol_5m=${cand.volume_5m_usd:,.0f} vol_1h=${cand.volume_1h_usd:,.0f} accel={vol_accel:.2f}x vol/liq={vol_to_liq:.2f}",
            ]
            if samp_dict.get("sampled_vol_1h_change_pct") is not None:
                parts.append(
                    f"obs({samp_dict.get('snapshot_count', 0)}pts/{int(samp_dict.get('window_seconds') or 0)}s): "
                    f"vol1h_chg={samp_dict['sampled_vol_1h_change_pct']:+.1f}% "
                    f"liq_chg={samp_dict.get('sampled_liq_change_pct')}% "
                    f"excess_amm_liq={samp_dict.get('excess_liq_change_pct')}%"
                )
            if samp_dict.get("has_tx_events"):
                parts.append(
                    f"tx_flow(birdeye): buy=${samp_dict.get('buy_volume_usd', 0):,.0f} sell=${samp_dict.get('sell_volume_usd', 0):,.0f} "
                    f"imbal={samp_dict.get('buy_sell_imbalance')} buyers={samp_dict.get('distinct_buyers')} sellers={samp_dict.get('distinct_sellers')} "
                    f"avg_tx=${samp_dict.get('avg_tx_size_usd')} lg_sell={samp_dict.get('large_sell_count', 0)}"
                )
            else:
                parts.append(
                    f"5m_flow={cand.buys_5m}B/{cand.sells_5m}S"
                    + (f"(br={buy_ratio_5m:.2f})" if buy_ratio_5m is not None else "")
                )
            if samp_dict.get("pullback_count") is not None:
                parts.append(
                    f"struct(pb={samp_dict.get('pullback_count', 0)} max_dd={samp_dict.get('max_pullback_pct')}% "
                    f"dist_hi={samp_dict.get('dist_from_recent_high_pct')}% recov={samp_dict.get('recovery_from_low_pct')}%)"
                )
            if cand.pair_age_seconds > 0:
                parts.append(f"pool_age={cand.pair_age_seconds / 60.0:.1f}m")
            if h.get("rsi_5m") is not None or h.get("breakout_score") is not None:
                parts.append(
                    f"ohlcv({h.get('ohlcv_status')} age={h.get('ohlcv_age_seconds')}s): "
                    f"rsi5m={h.get('rsi_5m')} dist1h_hi={h.get('dist_from_1h_high_pct')}% breakout={h.get('breakout_score')}"
                )
            else:
                parts.append(f"ohlcv={h.get('ohlcv_status') or 'unavailable_optional'}")
            if est_friction is not None:
                imp_lbl = f"quote_imp={quote_imp:.2f}%" if quote_imp is not None else f"est_imp={est_imp:.2f}%"
                parts.append(f"friction(size={trade_sol:.2f}SOL {imp_lbl} rt_fee={rt_fee_pct:.2f}% total={est_friction:.2f}%)")
            if samp_dict.get("top10_holder_pct") is not None:
                parts.append(f"holders(top10={samp_dict['top10_holder_pct']:.1f}%)")
            if samp_dict.get("latest_sample_age_seconds") is not None:
                parts.append(f"freshness(sample_age={samp_dict['latest_sample_age_seconds']}s sources={','.join(samp_dict.get('data_sources') or [])})")
            if h.get("seconds_since_prev_assessment") is not None:
                deltas = []
                if mc_delta_prev is not None:
                    deltas.append(f"mc={mc_delta_prev:+.1f}%")
                if liq_delta_prev is not None:
                    deltas.append(f"liq={liq_delta_prev:+.1f}%")
                if vol_delta_prev is not None:
                    deltas.append(f"vol1h={vol_delta_prev:+.1f}%")
                if br_delta_prev is not None:
                    deltas.append(f"br5m={br_delta_prev:+.2f}")
                if deltas:
                    parts.append(f"since_prev({int(h['seconds_since_prev_assessment'])}s): {' '.join(deltas)}")
            return ctx, " | ".join(parts)

        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            for cand in candidates:
                ctx, _ = _build_autonomous_context(cand)
                msg = "Deterministic fallback (GEMINI_API_KEY unset; autonomous entry requires fresh Gemini)"
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    action="WATCH",
                    action_confidence=0.0,
                    rationale=msg,
                    local_rationale_summary=msg,
                    from_narrative_cache=False,
                    assessment_source="deterministic_fallback",
                    model_id="deterministic_fallback",
                    assessment_id=f"fb-{uuid.uuid4().hex[:10]}",
                    assessed_at=now_iso,
                    supplied_context=ctx,
                    returned_scores=None,
                )
            return decisions

        lines = [
            "CONTEXT: CHIBI is a short-duration Solana momentum trading agent operating in PAPER MODE.",
            "ROLE: You are the primary discretionary entry analyst. Identify developing demand, early expansion, healthy continuation, or pullback recovery — do NOT simply reward large historical price spikes.",
            "SAFETY SEPARATION: Mandatory token safety (RugCheck/Shield), pool identity, minimum liquidity, executable quotes, slippage/price impact caps, capital limits, and position stops are enforced independently.",
            "DECISION RULES: Evaluate each candidate objectively on remaining upside vs. exhaustion risk and trading friction. Choose BUY only when trajectory, buyer participation, liquidity progression, and execution economics support a cost-adjusted long entry right now.",
        ]
        questions: dict[str, dict[str, Any]] = {}
        per_token_questions: dict[str, dict[str, Any]] = {}
        per_token_context: dict[str, dict[str, Any]] = {}

        for idx, cand in enumerate(candidates):
            tag = f"TOKEN_{idx} ({cand.symbol})"
            prefix = f"t{idx}"
            ctx, summary_line = _build_autonomous_context(cand)
            prompt_line = f"[{tag}] {summary_line}"
            ctx["prompt_line"] = prompt_line
            lines.append(prompt_line)
            per_token_context[cand.mint] = ctx

            q_token: dict[str, dict[str, Any]] = {
                "continuation_quality": {
                    "type": "score",
                    "instructions": f"Rate momentum continuation and developing demand quality for {tag} from 0 to 5.",
                    "criteria": CONTINUATION_RUBRIC,
                },
                "entry_timing_quality": {
                    "type": "score",
                    "instructions": f"Rate entry timing and market structure quality (early expansion, pullback recovery, base) for {tag} from 0 to 5.",
                    "criteria": ENTRY_TIMING_RUBRIC,
                },
                "exhaustion_risk": {
                    "type": "score",
                    "instructions": f"Rate momentum exhaustion and distribution risk for {tag} from 0 to 5 (higher = more overextended/distributing).",
                    "criteria": EXHAUSTION_RISK_RUBRIC,
                },
                "action": {
                    "type": "choice",
                    "instructions": (
                        f"Select the cost-adjusted short-duration paper trading action for {tag}. "
                        "Favor developing demand and remaining upside over already-extended vertical spikes."
                    ),
                    "criteria": {
                        "BUY": "Cost-adjusted favorable entry now: developing or continuing buyer demand, constructive structure, and acceptable friction vs. remaining upside.",
                        "WATCH": "Incomplete or ambiguous setup: keep observing for clearer expansion, pullback stabilization, or better participation.",
                        "REJECT": "Unfavorable setup: overextended climax, distribution/heavy sells, fading demand, or excessive trading friction.",
                    },
                },
            }
            per_token_questions[cand.mint] = q_token
            for q_name, q_body in q_token.items():
                questions[f"{prefix}_{q_name}"] = q_body

        try:
            logger.info(
                "[Gemini Autonomous] Calling %s for %d candidate(s): %s",
                self.model,
                len(candidates),
                ", ".join(c.symbol for c in candidates),
            )
            t_start = time.monotonic()
            resp = await self._get_client().aio.decisions.create(
                model=self.model,
                input="\n".join(lines),
                questions=questions,
            )
            elapsed_ms = round((time.monotonic() - t_start) * 1000.0, 1)
            self._latencies_ms.append(elapsed_ms)
            self._last_latency_ms = elapsed_ms
            self._total_autonomous_calls += 1
            answers = normalize_decision_answers(resp)
            resp_iso = datetime.now(timezone.utc).isoformat()
            self._last_assessed_at = resp_iso
            for idx, cand in enumerate(candidates):
                prefix = f"t{idx}"
                cont_ans = answers.get(f"{prefix}_continuation_quality") or {}
                timing_ans = answers.get(f"{prefix}_entry_timing_quality") or {}
                exh_ans = answers.get(f"{prefix}_exhaustion_risk") or {}
                act_entry = answers.get(f"{prefix}_action") or {}

                cont_q = float(cont_ans.get("score", 0.0))
                timing_q = float(timing_ans.get("score", 0.0))
                exh_r = float(exh_ans.get("score", 0.0))
                act_raw = str(act_entry.get("choice", "WATCH")).upper()
                action = act_raw if act_raw in ("BUY", "WATCH", "REJECT") else "WATCH"
                conf = float(act_entry.get("confidence", 0.0))
                if conf <= 0.0 and isinstance(act_entry.get("probabilities"), dict):
                    conf = float(act_entry["probabilities"].get(action, 0.0))

                returned_scores: dict[str, Any] = {
                    "continuation_quality": cont_ans or {"score": cont_q},
                    "entry_timing_quality": timing_ans or {"score": timing_q},
                    "exhaustion_risk": exh_ans or {"score": exh_r},
                    "action": act_entry or {"choice": action, "confidence": conf},
                }

                ctx_c = per_token_context.get(cand.mint) or {}
                assess_id = f"gaut-{uuid.uuid4().hex[:12]}"
                local_summary = (
                    f"Fresh {self.model} (EarlyExp): {action} ({conf:.0%}) "
                    f"state={ctx_c.get('market_state', 'N/A')} [Cont={cont_q:.1f} Tim={timing_q:.1f} Exh={exh_r:.1f}]"
                )
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=0.0,
                    momentum_quality=cont_q,
                    is_copycat_vamp=0.0,
                    continuation_quality=cont_q,
                    entry_timing_quality=timing_q,
                    exhaustion_risk=exh_r,
                    market_state=ctx_c.get("market_state"),
                    intelligence_revision=config.INTELLIGENCE_REVISION,
                    estimated_friction_pct=ctx_c.get("estimated_friction_pct"),
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=local_summary,
                    local_rationale_summary=local_summary,
                    from_narrative_cache=False,
                    assessment_source="gemini_live",
                    model_id=self.model,
                    cache_age_seconds=None,
                    assessment_id=assess_id,
                    assessed_at=resp_iso,
                    submitted_questions=per_token_questions.get(cand.mint),
                    supplied_context=ctx_c,
                    returned_scores=returned_scores,
                    vamp_mode="DISABLED",
                    vamp_classification="DISABLED",
                    vamp_evidence_status="DISABLED",
                    vamp_comparison_tokens=[],
                )
        except Exception as exc:
            logger.warning("Gemini Autonomous Decisions batch call failed: %s", exc)
            err_iso = datetime.now(timezone.utc).isoformat()
            for cand in candidates:
                err_msg = f"Decision API error: {exc}"
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    action="WATCH",
                    rationale=err_msg,
                    local_rationale_summary=err_msg,
                    from_narrative_cache=False,
                    assessment_source="decision_api_error",
                    model_id=self.model,
                    assessment_id=f"err-{uuid.uuid4().hex[:10]}",
                    assessed_at=err_iso,
                    submitted_questions=per_token_questions.get(cand.mint),
                    supplied_context=per_token_context.get(cand.mint),
                    returned_scores=None,
                )
        return decisions

    async def evaluate_leg2_reentry(
        self,
        *,
        mint: str,
        symbol: str,
        curl_pct: float,
        buy_ratio_5m: float,
        leg2_score: float,
        config: AgentConfig,
    ) -> ReentryDecision:
        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            approved = leg2_score >= config.REENTRY_MIN_LEG2_PREDICTOR_SCORE and buy_ratio_5m >= config.REENTRY_MIN_BUY_RATIO
            return ReentryDecision(
                mint=mint,
                leg_2_momentum=4.0 if approved else 2.0,
                is_dead_cat_bounce=0.15 if approved else 0.6,
                approved=approved,
                rationale="Deterministic Leg 2 fallback (GEMINI_API_KEY unset)",
            )

        prompt = (
            f"Evaluate Leg 2 re-entry curl for ${symbol} ({mint}): "
            f"curl=+{curl_pct * 100:.1f}%, 5m buy_ratio={buy_ratio_5m:.0%}, leg2_score={leg2_score:.1f}/100."
        )
        questions = {
            "leg_2_momentum": {
                "type": "score",
                "instructions": f"Rate Leg 2 continuation momentum for ${symbol} from 0 to 5.",
                "criteria": LEG2_MOMENTUM_RUBRIC,
            },
            "is_dead_cat_bounce": {
                "type": "noul",
                "instructions": f"Is this bounce on ${symbol} a dead-cat bounce?",
            },
        }
        try:
            resp = await self._get_client().aio.decisions.create(
                model=self.model,
                input=prompt,
                questions=questions,
            )
            answers = normalize_decision_answers(resp)
            mom = float((answers.get("leg_2_momentum") or {}).get("score", 0.0))
            dcb = float((answers.get("is_dead_cat_bounce") or {}).get("noul", 1.0))
            approved = mom >= config.REENTRY_MIN_LEG2_SCORE and dcb <= config.REENTRY_MAX_DEAD_CAT
            return ReentryDecision(
                mint=mint,
                leg_2_momentum=mom,
                is_dead_cat_bounce=dcb,
                approved=approved,
                rationale=f"Leg2 Decision-1: mom={mom:.1f} dcb={dcb:.2f} approved={approved}",
            )
        except Exception as exc:
            logger.warning("Gemini Leg 2 decision failed: %s", exc)
            return ReentryDecision(mint=mint, approved=False, rationale=f"Leg2 error: {exc}")

    async def evaluate_positions_batch(
        self,
        position_contexts: list[dict[str, Any]],
        *,
        config: AgentConfig,
        timeout_seconds: float = 12.0,
    ) -> dict[str, PositionAssessment]:
        """Fresh batched open-position assessment (HOLD / PROTECT / EXIT / INSUFFICIENT_EVIDENCE).

        Never reuses _narrative_cache. Keyed by f"{mint}:{opened_at}".
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        results: dict[str, PositionAssessment] = {}
        if not position_contexts:
            return results

        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            for ctx in position_contexts:
                key = f"{ctx['mint']}:{ctx['opened_at']}"
                pnl_pct = float(ctx.get("gross_pnl_pct") or 0.0)
                buy_ratio = ctx.get("buy_ratio_5m")
                if pnl_pct >= 10.0:
                    act, conf = "PROTECT", 0.72
                elif buy_ratio is not None and float(buy_ratio) < 0.35 and pnl_pct < 0:
                    act, conf = "EXIT", 0.70
                else:
                    act, conf = "HOLD", 0.60
                results[key] = PositionAssessment(
                    mint=ctx["mint"],
                    opened_at=ctx["opened_at"],
                    symbol=ctx["symbol"],
                    action=act,  # type: ignore[arg-type]
                    confidence=conf,
                    rationale=f"Deterministic fallback (GEMINI_API_KEY unset): pnl={pnl_pct:+.1f}%",
                    source="deterministic_fallback",
                    assessed_at=now_iso,
                    observed_pnl_pct=pnl_pct,
                    observed_liquidity_usd=ctx.get("current_liquidity_usd"),
                )
            return results

        lines = [
            "Assess each open Solana memecoin paper position using the live metrics below and choose the best risk-adjusted action:"
        ]
        questions: dict[str, dict[str, Any]] = {}

        for idx, ctx in enumerate(position_contexts):
            tag = f"POS_{idx} (${ctx['symbol']})"
            prefix = f"p{idx}"
            liq_drop = ctx.get("liquidity_drop_pct")
            liq_drop_str = f"{liq_drop:+.1f}%" if liq_drop is not None else "unknown"
            buy_ratio = ctx.get("buy_ratio_5m")
            br_str = f"{buy_ratio:.0%}" if buy_ratio is not None else "unknown"
            net_pnl = ctx.get("est_net_pnl_sol")
            net_pnl_str = f"{net_pnl:+.4f} SOL" if net_pnl is not None else "unknown"
            mom_delta = ctx.get("pnl_delta_since_last_pct")
            mom_delta_str = f"{mom_delta:+.1f}%" if mom_delta is not None else "n/a"

            lines.append(
                f"[{tag}] mint={ctx['mint']} opened_at={ctx['opened_at']} held={int(ctx.get('holding_seconds') or 0)}s | "
                f"entry_sol={ctx.get('entry_sol', 0):.4f} rem_basis={ctx.get('remaining_basis_sol', 0):.4f} "
                f"curr_val={ctx.get('current_sol_value', 0):.4f} | "
                f"gross_pnl={ctx.get('gross_pnl_sol', 0):+.4f} SOL ({ctx.get('gross_pnl_pct', 0):+.1f}%) "
                f"est_net_pnl={net_pnl_str} est_exit_fee={ctx.get('est_exit_fee_sol', 0):.4f} SOL | "
                f"peak_pnl={ctx.get('peak_pnl_pct', 0):+.1f}% mfe={ctx.get('mfe_pct', 0):+.1f}% mae={ctx.get('mae_pct', 0):+.1f}% "
                f"pnl_delta_since_last={mom_delta_str} | "
                f"5m_change={ctx.get('price_change_5m_pct', 0):+.1f}% 1h_change={ctx.get('price_change_1h_pct', 0):+.1f}% "
                f"vol_5m=${ctx.get('volume_5m_usd', 0):,.0f} vol_1h=${ctx.get('volume_1h_usd', 0):,.0f} | "
                f"5m_buy_ratio={br_str} ({ctx.get('buys_5m', 0)}B/{ctx.get('sells_5m', 0)}S) "
                f"liq=${ctx.get('current_liquidity_usd') or 0:,.0f} (vs_entry={liq_drop_str}) | "
                f"protection=[sl=-{ctx.get('effective_sl_pct', 10.0):.1f}% be={ctx.get('breakeven_armed')} "
                f"trail={ctx.get('trail_armed')} partial_tp={ctx.get('partial_tp_taken')}] | "
                f"entry_conf={ctx.get('entry_confidence') or 'n/a'} entry_rationale={str(ctx.get('entry_rationale') or '')[:160]}"
            )
            questions[f"{prefix}_position_action"] = {
                "type": "choice",
                "instructions": f"Select the optimal position management action for {tag}.",
                "criteria": {
                    "HOLD": "Momentum and liquidity remain healthy; let the position work under existing stops.",
                    "PROTECT": "Position has meaningful gains or early momentum fatigue; tighten stops/trail to lock in protection without exiting yet.",
                    "EXIT": "Momentum has broken down, sell pressure dominates, or thesis is invalidated; close the position now.",
                    "INSUFFICIENT_EVIDENCE": "Market or flow data is incomplete or ambiguous; do not force an exit.",
                },
            }

        try:
            logger.info(
                "[Gemini] Calling %s for %d open position(s): %s",
                self.model,
                len(position_contexts),
                ", ".join(c["symbol"] for c in position_contexts),
            )
            resp = await asyncio.wait_for(
                self._get_client().aio.decisions.create(
                    model=self.model,
                    input="\n".join(lines),
                    questions=questions,
                ),
                timeout=timeout_seconds,
            )
            answers = normalize_decision_answers(resp)
            for idx, ctx in enumerate(position_contexts):
                key = f"{ctx['mint']}:{ctx['opened_at']}"
                ans = answers.get(f"p{idx}_position_action") or {}
                raw_act = str(ans.get("choice") or "INSUFFICIENT_EVIDENCE").upper()
                action = (
                    raw_act
                    if raw_act in ("HOLD", "PROTECT", "EXIT", "INSUFFICIENT_EVIDENCE")
                    else "INSUFFICIENT_EVIDENCE"
                )
                conf = float(ans.get("confidence") or 0.0)
                if conf <= 0.0 and isinstance(ans.get("probabilities"), dict):
                    conf = float(ans["probabilities"].get(action, 0.0))
                pnl_pct = float(ctx.get("gross_pnl_pct") or 0.0)
                results[key] = PositionAssessment(
                    mint=ctx["mint"],
                    opened_at=ctx["opened_at"],
                    symbol=ctx["symbol"],
                    action=action,  # type: ignore[arg-type]
                    confidence=round(conf, 4),
                    rationale=f"Decision-1 Position: {action} ({conf:.0%}) | pnl={pnl_pct:+.1f}% held={int(ctx.get('holding_seconds') or 0)}s",
                    source="gemini_live",
                    assessed_at=now_iso,
                    observed_pnl_pct=round(pnl_pct, 2),
                    observed_liquidity_usd=ctx.get("current_liquidity_usd"),
                )
        except Exception as exc:
            logger.warning("[Gemini] Position assessment call failed: %s", exc)
            for ctx in position_contexts:
                key = f"{ctx['mint']}:{ctx['opened_at']}"
                results[key] = PositionAssessment(
                    mint=ctx["mint"],
                    opened_at=ctx["opened_at"],
                    symbol=ctx["symbol"],
                    action="INSUFFICIENT_EVIDENCE",
                    confidence=0.0,
                    rationale=f"Position Decision API error: {exc}",
                    source="error",
                    assessed_at=now_iso,
                    observed_pnl_pct=round(float(ctx.get("gross_pnl_pct") or 0.0), 2),
                    observed_liquidity_usd=ctx.get("current_liquidity_usd"),
                )

        return results

    async def evaluate_telegram_call(
        self,
        *,
        caller_name: str,
        mint: str,
        symbol: str,
        call_age_seconds: float,
        birdeye_snapshot: dict[str, Any],
        safety_summary: dict[str, Any],
        raw_message_snippet: str = "",
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        """Evaluate an incoming Telegram memecoin call via gemini-decision-1.

        Screens specifically for post-call vertical spike exhaustion / exit-liquidity risk
        and returns a closed-set verdict: ENTER | PASS | INSUFFICIENT_EVIDENCE.
        """
        price_usd = birdeye_snapshot.get("price_usd")
        liq_usd = float(birdeye_snapshot.get("liquidity_usd") or 0.0)
        mc_usd = float(birdeye_snapshot.get("market_cap_usd") or 0.0)
        chg_since_call = birdeye_snapshot.get("price_change_since_call_pct")
        chg_5m = birdeye_snapshot.get("price_change_5m_pct")
        buys_5m = int(birdeye_snapshot.get("buys_5m") or 0)
        sells_5m = int(birdeye_snapshot.get("sells_5m") or 0)
        buy_vol_5m = float(birdeye_snapshot.get("buy_vol_5m_usd") or 0.0)
        sell_vol_5m = float(birdeye_snapshot.get("sell_vol_5m_usd") or 0.0)
        distinct_buyers = int(birdeye_snapshot.get("distinct_buyers") or 0)
        distinct_sellers = int(birdeye_snapshot.get("distinct_sellers") or 0)
        buy_ratio = buys_5m / max(1, buys_5m + sells_5m) if (buys_5m + sells_5m) > 0 else None

        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            if price_usd is None or liq_usd <= 0.0:
                return {
                    "verdict": "INSUFFICIENT_EVIDENCE",
                    "confidence": 0.0,
                    "reason": "INCOMPLETE_DATA: Missing Birdeye price or liquidity snapshot",
                    "reason_code": "INCOMPLETE_DATA",
                    "source": "deterministic_fallback",
                    "probabilities": {},
                }
            if chg_since_call is not None and float(chg_since_call) >= 35.0:
                return {
                    "verdict": "PASS",
                    "confidence": 0.78,
                    "reason": f"POST_CALL_SPIKE_EXHAUSTION: +{float(chg_since_call):.1f}% since call",
                    "reason_code": "POST_CALL_SPIKE_EXHAUSTION",
                    "source": "deterministic_fallback",
                    "probabilities": {},
                }
            if buy_ratio is not None and buy_ratio < 0.50:
                return {
                    "verdict": "PASS",
                    "confidence": 0.74,
                    "reason": f"SELL_PRESSURE_DOMINANCE: 5m buy_ratio={buy_ratio:.0%}",
                    "reason_code": "SELL_PRESSURE_DOMINANCE",
                    "source": "deterministic_fallback",
                    "probabilities": {},
                }
            return {
                "verdict": "ENTER",
                "confidence": 0.70,
                "reason": "HEALTHY_EARLY_ENTRY: Deterministic fallback (GEMINI_API_KEY unset)",
                "reason_code": "HEALTHY_EARLY_ENTRY",
                "source": "deterministic_fallback",
                "probabilities": {},
            }

        chg_call_str = f"{float(chg_since_call):+.1f}%" if chg_since_call is not None else "unknown"
        chg_5m_str = f"{float(chg_5m):+.1f}%" if chg_5m is not None else "unknown"
        br_str = f"{buy_ratio:.0%}" if buy_ratio is not None else "unknown"
        top10_str = (
            f"{float(safety_summary['top10_holders_pct']):.1f}%"
            if safety_summary.get("top10_holders_pct") is not None
            else "unknown"
        )
        lp_str = (
            f"{float(safety_summary['lp_locked_pct']):.1f}%"
            if safety_summary.get("lp_locked_pct") is not None
            else "unknown"
        )

        prompt_text = (
            "Evaluate this real-time Solana memecoin Telegram call for immediate paper entry. "
            "Screen strictly for post-call vertical spike exhaustion, exit-liquidity dumping, "
            "thin liquidity, or concentrated holder risk.\n"
            f"Caller: {caller_name} | Call Age: {call_age_seconds:.1f}s\n"
            f"Token: ${symbol} ({mint})\n"
            f"Birdeye Market: price=${price_usd or 0:.8g} | MC=${mc_usd:,.0f} | Liq=${liq_usd:,.0f} | "
            f"chg_since_call={chg_call_str} | chg_5m={chg_5m_str}\n"
            f"5m Swap Flow: {buys_5m}B/{sells_5m}S (buy_ratio={br_str}) | "
            f"buy_vol=${buy_vol_5m:,.0f} vs sell_vol=${sell_vol_5m:,.0f} | "
            f"distinct_wallets={distinct_buyers}B/{distinct_sellers}S\n"
            f"Security & Holders: safety_passed={safety_summary.get('passed')} | "
            f"top10_holders={top10_str} | lp_locked={lp_str} | "
            f"rugcheck_score={safety_summary.get('rugcheck_score')}\n"
            f"Message Snippet: {raw_message_snippet[:240]}"
        )

        questions: dict[str, dict[str, Any]] = {
            "telegram_call_verdict": {
                "type": "choice",
                "instructions": (
                    "Classify whether CHIBI should ENTER this Telegram call now, PASS due to "
                    "post-call spike exhaustion / exit-liquidity risk, or mark INSUFFICIENT_EVIDENCE."
                ),
                "criteria": {
                    "ENTER": "Fresh, constructive entry with adequate liquidity, organic net-buy swap flow, and no vertical spike exhaustion or exit-liquidity dumping.",
                    "PASS": "Post-call vertical spike exhaustion, exit-liquidity dump risk, heavy sell dominance, thin liquidity, or poor risk/reward.",
                    "INSUFFICIENT_EVIDENCE": "Market, swap flow, or security telemetry is missing or too ambiguous to justify entry.",
                },
            },
            "telegram_call_reason": {
                "type": "choice",
                "instructions": "Select the single primary reason code for the verdict.",
                "criteria": {
                    "HEALTHY_EARLY_ENTRY": "Early post-call flow is constructive with balanced buyers and manageable extension.",
                    "POST_CALL_SPIKE_EXHAUSTION": "Price already spiked vertically after the call; chasing risks buying the top.",
                    "EXIT_LIQUIDITY_RISK": "Flow shows distribution or large sells into retail call volume.",
                    "THIN_LIQUIDITY": "Liquidity is too shallow for safe entry/exit slippage.",
                    "SELL_PRESSURE_DOMINANCE": "5m swap flow is dominated by sellers or weak buy participation.",
                    "CONCENTRATED_HOLDERS": "Holder distribution or security metrics indicate elevated dump risk.",
                    "INCOMPLETE_DATA": "Required Birdeye or security fields are missing or stale.",
                },
            },
        }

        try:
            logger.info(
                "[Gemini] Calling %s for Telegram call %s ($%s, age=%.1fs)",
                self.model,
                caller_name,
                symbol,
                call_age_seconds,
            )
            resp = await asyncio.wait_for(
                self._get_client().aio.decisions.create(
                    model=self.model,
                    input=prompt_text,
                    questions=questions,
                ),
                timeout=timeout_seconds,
            )
            answers = normalize_decision_answers(resp)
            v_ans = answers.get("telegram_call_verdict") or {}
            r_ans = answers.get("telegram_call_reason") or {}
            raw_v = str(v_ans.get("choice") or "INSUFFICIENT_EVIDENCE").upper()
            verdict = raw_v if raw_v in ("ENTER", "PASS", "INSUFFICIENT_EVIDENCE") else "INSUFFICIENT_EVIDENCE"
            conf = float(v_ans.get("confidence") or 0.0)
            probs = v_ans.get("probabilities") if isinstance(v_ans.get("probabilities"), dict) else {}
            if conf <= 0.0 and probs:
                conf = float(probs.get(verdict, 0.0))
            reason_code = str(r_ans.get("choice") or "INCOMPLETE_DATA").upper()
            return {
                "verdict": verdict,
                "confidence": round(conf, 4),
                "reason": f"{reason_code}: Decision-1 {verdict} ({conf:.0%})",
                "reason_code": reason_code,
                "source": "gemini_live",
                "probabilities": probs,
            }
        except Exception as exc:
            logger.warning("[Gemini] evaluate_telegram_call failed: %s", exc)
            return {
                "verdict": "INSUFFICIENT_EVIDENCE",
                "confidence": 0.0,
                "reason": f"DECISION_API_ERROR: {exc}",
                "reason_code": "DECISION_API_ERROR",
                "source": "error",
                "probabilities": {},
            }
