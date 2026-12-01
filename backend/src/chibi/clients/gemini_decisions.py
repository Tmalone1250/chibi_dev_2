"""Gemini Decisions API (gemini-decision-1, v1beta) client + 30m narrative cache."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken, ReentryDecision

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


def compute_live_momentum_and_action(
    candidate: CandidateToken,
    *,
    narrative_strength: float,
    is_copycat_vamp: float,
    breakout_score: int = 0,
    config: AgentConfig,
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

    if is_copycat_vamp >= config.VAMP_EVICT_THRESHOLD or (narrative_strength < 2.0 and mom < 2.0):
        return mom, "REJECT", 0.75
    if (
        narrative_strength >= config.MIN_NARRATIVE_SCORE
        and mom >= config.MIN_MOMENTUM_SCORE
        and is_copycat_vamp <= config.MAX_VAMP_ENTRY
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
        force_refresh: bool = False,
    ) -> dict[str, AlphaDecision]:
        decisions: dict[str, AlphaDecision] = {}
        uncached: list[CandidateToken] = []
        bt_map = breakout_scores or {}

        for cand in candidates:
            cached = None if force_refresh else self.get_cached_narrative(cand.mint)
            if cached is not None:
                narr = float(cached["narrative_strength"])
                vamp = float(cached["is_copycat_vamp"])
                mom, action, conf = compute_live_momentum_and_action(
                    cand,
                    narrative_strength=narr,
                    is_copycat_vamp=vamp,
                    breakout_score=bt_map.get(cand.mint, 0),
                    config=config,
                )
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=narr,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=f"[Cache] narr={narr:.1f} vamp={vamp:.2f} live_mom={mom:.1f}",
                    from_narrative_cache=True,
                )
            else:
                uncached.append(cand)

        if not uncached:
            return decisions

        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            for cand in uncached:
                mom, action, conf = compute_live_momentum_and_action(
                    cand,
                    narrative_strength=3.0,
                    is_copycat_vamp=0.2,
                    breakout_score=bt_map.get(cand.mint, 0),
                    config=config,
                )
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=3.0,
                    momentum_quality=mom,
                    is_copycat_vamp=0.2,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale="Deterministic fallback (GEMINI_API_KEY unset)",
                )
            return decisions

        lines = ["Evaluate each Solana memecoin candidate objectively for momentum entry:"]
        questions: dict[str, dict[str, Any]] = {}
        for idx, cand in enumerate(uncached):
            total_5m = cand.buys_5m + cand.sells_5m
            buy_ratio = (cand.buys_5m / total_5m) if total_5m > 0 else 0.0
            tag = f"TOKEN_{idx} ({cand.symbol})"
            prefix = f"t{idx}"
            lines.append(
                f"[{tag}] name={cand.name} mint={cand.mint} | "
                f"mc=${cand.market_cap_usd:,.0f} | liq=${cand.liquidity_usd:,.0f} | "
                f"vol_1h=${cand.volume_1h_usd:,.0f} | vol_5m=${cand.volume_5m_usd:,.0f} | "
                f"5m={cand.buys_5m}B/{cand.sells_5m}S (buy_ratio={buy_ratio:.2f}) | "
                f"d5m={cand.price_change_5m_pct:+.1f}% | d1h={cand.price_change_1h_pct:+.1f}% | "
                f"breakout={bt_map.get(cand.mint, 0)}/100 | src={cand.discovery_source}"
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
            questions[f"{prefix}_is_copycat_vamp"] = {
                "type": "noul",
                "instructions": f"Is {tag} a low-effort copycat or vampire derivative trying to mimic a larger existing token?",
            }
            questions[f"{prefix}_action"] = {
                "type": "choice",
                "instructions": f"Select the trading action for {tag}.",
                "criteria": {
                    "BUY": "High-conviction momentum & narrative setup ready for immediate entry.",
                    "WATCH": "Interesting setup but needs stronger confirmation before entering.",
                    "REJECT": "Unattractive, risky, or copycat token to skip.",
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
            for idx, cand in enumerate(uncached):
                prefix = f"t{idx}"
                narr = float((answers.get(f"{prefix}_narrative_strength") or {}).get("score", 0.0))
                mom = float((answers.get(f"{prefix}_momentum_quality") or {}).get("score", 0.0))
                vamp = float((answers.get(f"{prefix}_is_copycat_vamp") or {}).get("noul", 0.5))
                act_entry = answers.get(f"{prefix}_action") or {}
                act_raw = str(act_entry.get("choice", "WATCH")).upper()
                action = act_raw if act_raw in ("BUY", "WATCH", "REJECT") else "WATCH"
                conf = float(act_entry.get("confidence", 0.5))
                if conf <= 0.0 and isinstance(act_entry.get("probabilities"), dict):
                    conf = float(act_entry["probabilities"].get(action, 0.5))

                self._narrative_cache[cand.mint] = {
                    "narrative_strength": narr,
                    "is_copycat_vamp": vamp,
                    "cached_at": now_ts,
                }
                decisions[cand.mint] = AlphaDecision(
                    mint=cand.mint,
                    symbol=cand.symbol,
                    narrative_strength=narr,
                    momentum_quality=mom,
                    is_copycat_vamp=vamp,
                    action=action,  # type: ignore[arg-type]
                    action_confidence=conf,
                    rationale=f"Decision-1: {action} ({conf:.0%}) N={narr:.1f} M={mom:.1f} V={vamp:.2f}",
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
