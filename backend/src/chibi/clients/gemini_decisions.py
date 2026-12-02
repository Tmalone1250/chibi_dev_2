"""Gemini Decisions API (gemini-decision-1, v1beta) client + 30m narrative cache."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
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

        for cand in candidates:
            cached = None if force_refresh else self.get_cached_narrative(cand.mint)
            if cached is not None:
                narr = float(cached["narrative_strength"])
                vamp = float(cached["is_copycat_vamp"])
                comp_tokens = list(cached.get("vamp_comparison_tokens") or [])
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
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=narr,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=f"[Cache] narr={narr:.1f} vamp={vamp:.2f}({vamp_cls}) live_mom={mom:.1f}",
                    from_narrative_cache=True,
                    assessment_id=cached.get("assessment_id"),
                    assessed_at=cached.get("assessed_at"),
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
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=3.0,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp_val,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale="Deterministic fallback (GEMINI_API_KEY unset)",
                    assessment_id=f"fb-{uuid.uuid4().hex[:10]}",
                    assessed_at=now_iso,
                    vamp_mode=vamp_mode,  # type: ignore[arg-type]
                    vamp_classification=vamp_cls,
                    vamp_evidence_status=vamp_ev,
                    vamp_comparison_tokens=comp_tokens,
                )
            return decisions

        lines = ["Evaluate each Solana memecoin candidate objectively for momentum entry:"]
        questions: dict[str, dict[str, Any]] = {}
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
            lines.append(
                f"[{tag}] name={cand.name} mint={cand.mint} | "
                f"mc=${cand.market_cap_usd:,.0f} | liq=${cand.liquidity_usd:,.0f} | "
                f"vol_1h=${cand.volume_1h_usd:,.0f} | vol_5m=${cand.volume_5m_usd:,.0f} | "
                f"vol_accel={vol_accel:.2f}x | vol_to_liq={vol_to_liq:.2f} | "
                f"5m={cand.buys_5m}B/{cand.sells_5m}S (buy_ratio={buy_ratio:.2f}) | txns_1h={total_1h} | "
                f"d5m={cand.price_change_5m_pct:+.1f}% | d1h={cand.price_change_1h_pct:+.1f}% | "
                f"breakout={bt_map.get(cand.mint, 0)}/100 | src={cand.discovery_source}{comp_note}"
            )
            questions[f"{prefix}_narrative_strength"] = {
                "type": "score",
                "instructions": f"Rate the narrative strength of {tag} from 0 to 5.",
                "criteria": NARRATIVE_RUBRIC,
            }
            questions[f"{prefix}_momentum_quality"] = {
                "type": "score",
                "instructions": f"Rate the momentum quality of {tag} from 0 to 5.",
                "criteria": MOMENTUM_RUBRIC,
            }
            if vamp_mode != "DISABLED":
                questions[f"{prefix}_is_copycat_vamp"] = {
                    "type": "noul",
                    "instructions": (
                        f"Is {tag} a low-effort copycat or vampire derivative trying to mimic a larger existing token? "
                        "If no comparative token evidence is provided, treat this strictly as an unverified advisory signal."
                    ),
                }
            questions[f"{prefix}_action"] = {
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
                narr = float((answers.get(f"{prefix}_narrative_strength") or {}).get("score", 0.0))
                mom = float((answers.get(f"{prefix}_momentum_quality") or {}).get("score", 0.0))
                vamp = (
                    0.0
                    if vamp_mode == "DISABLED"
                    else float((answers.get(f"{prefix}_is_copycat_vamp") or {}).get("noul", 0.5))
                )
                act_entry = answers.get(f"{prefix}_action") or {}
                act_raw = str(act_entry.get("choice", "WATCH")).upper()
                action = act_raw if act_raw in ("BUY", "WATCH", "REJECT") else "WATCH"
                conf = float(act_entry.get("confidence", 0.5))
                if conf <= 0.0 and isinstance(act_entry.get("probabilities"), dict):
                    conf = float(act_entry["probabilities"].get(action, 0.5))

                comp_tokens = list(comp_map.get(cand.mint) or [])
                vamp_cls, vamp_ev = classify_vamp_evidence(
                    vamp,
                    vamp_mode=vamp_mode,
                    comparison_tokens=comp_tokens,
                    config=config,
                )
                assess_id = f"dec-{uuid.uuid4().hex[:12]}"

                self._narrative_cache[cand.mint] = {
                    "narrative_strength": narr,
                    "is_copycat_vamp": vamp,
                    "cached_at": now_ts,
                    "assessment_id": assess_id,
                    "assessed_at": now_iso,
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
                    rationale=f"Decision-1: {action} ({conf:.0%}) N={narr:.1f} M={mom:.1f} V={vamp:.2f}({vamp_cls})",
                    from_narrative_cache=False,
                    assessment_id=assess_id,
                    assessed_at=now_iso,
                    vamp_mode=vamp_mode,  # type: ignore[arg-type]
                    vamp_classification=vamp_cls,
                    vamp_evidence_status=vamp_ev,
                    vamp_comparison_tokens=comp_tokens,
                )
        except Exception as exc:
            logger.warning("Gemini Decisions batch call failed: %s", exc)
            for cand in uncached:
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    action="WATCH",
                    rationale=f"Decision API error: {exc}",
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
