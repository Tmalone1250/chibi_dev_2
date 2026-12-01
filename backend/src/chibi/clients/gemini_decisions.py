"""Gemini Decisions API (gemini-decision-1, v1beta) client + 30m narrative cache."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken, ReentryDecision

logger = logging.getLogger("chibi.clients.gemini_decisions")

NARRATIVE_CACHE_TTL_SECONDS = 1800.0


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

    # Order-flow component (0..1.8)
    flow_pts = max(0.0, min(1.8, (buy_ratio - 0.35) / 0.35 * 1.8))
    # Structure / breakout component (0.45..1.8)
    struct_pts = 0.45 + (max(0, min(100, breakout_score)) / 100.0) * 1.35
    # Volume expansion component (0.25..1.4)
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
    ) -> dict[str, AlphaDecision]:
        """Evaluate watchlist candidates using 30m narrative cache + Gemini Decisions API."""
        decisions: dict[str, AlphaDecision] = {}
        uncached: list[CandidateToken] = []
        bt_map = breakout_scores or {}

        for cand in candidates:
            cached = self.get_cached_narrative(cand.mint)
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
            # Deterministic offline/no-key fallback for local testing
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
        questions: list[dict[str, Any]] = []
        for idx, cand in enumerate(uncached):
            total_5m = cand.buys_5m + cand.sells_5m
            buy_ratio = (cand.buys_5m / total_5m) if total_5m > 0 else 0.0
            lines.append(
                f"t{idx}: ${cand.symbol} ({cand.name}) mint={cand.mint} "
                f"MC=${cand.market_cap_usd:,.0f} Liq=${cand.liquidity_usd:,.0f} "
                f"Vol1h=${cand.volume_1h_usd:,.0f} Vol5m=${cand.volume_5m_usd:,.0f} "
                f"5m={cand.buys_5m}B/{cand.sells_5m}S ({buy_ratio:.0%}) "
                f"d5m={cand.price_change_5m_pct:+.1f}% d1h={cand.price_change_1h_pct:+.1f}% "
                f"breakout={bt_map.get(cand.mint, 0)}/100 src={cand.discovery_source}"
            )
            questions.extend(
                [
                    {
                        "id": f"t{idx}_narrative_strength",
                        "type": "score",
                        "question": f"Rate meme narrative originality & staying power for t{idx} (${cand.symbol}) from 0 to 5.",
                    },
                    {
                        "id": f"t{idx}_momentum_quality",
                        "type": "score",
                        "question": f"Rate short-term price/volume momentum quality for t{idx} (${cand.symbol}) from 0 to 5.",
                    },
                    {
                        "id": f"t{idx}_is_copycat_vamp",
                        "type": "noul",
                        "question": f"Probability that t{idx} (${cand.symbol}) is a derivative copycat/vamp token.",
                    },
                    {
                        "id": f"t{idx}_action",
                        "type": "choice",
                        "question": f"Recommended action for t{idx} (${cand.symbol}).",
                        "choices": ["BUY", "WATCH", "REJECT"],
                    },
                ]
            )

        try:
            client = self._get_client()
            resp = await client.aio.decisions.create(
                model=self.model,
                input="\n".join(lines),
                questions=questions,
            )
            answers = _extract_answers_map(resp)
            now_ts = time.time()
            for idx, cand in enumerate(uncached):
                narr = float(_get_answer_val(answers, f"t{idx}_narrative_strength", 0.0))
                mom = float(_get_answer_val(answers, f"t{idx}_momentum_quality", 0.0))
                vamp = float(_get_answer_val(answers, f"t{idx}_is_copycat_vamp", 0.5))
                act_raw = str(_get_answer_val(answers, f"t{idx}_action", "WATCH")).upper()
                action = act_raw if act_raw in ("BUY", "WATCH", "REJECT") else "WATCH"
                conf = float(_get_answer_conf(answers, f"t{idx}_action", 0.5))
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
        questions = [
            {
                "id": "leg_2_momentum",
                "type": "score",
                "question": "Rate Leg 2 continuation momentum from 0 to 5.",
            },
            {
                "id": "is_dead_cat_bounce",
                "type": "noul",
                "question": "Probability this bounce is a dead-cat bounce.",
            },
        ]
        try:
            resp = await self._get_client().aio.decisions.create(
                model=self.model,
                input=prompt,
                questions=questions,
            )
            answers = _extract_answers_map(resp)
            mom = float(_get_answer_val(answers, "leg_2_momentum", 0.0))
            dcb = float(_get_answer_val(answers, "is_dead_cat_bounce", 1.0))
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


def _extract_answers_map(resp: Any) -> dict[str, Any]:
    raw_answers = getattr(resp, "answers", None)
    if raw_answers is None and isinstance(resp, dict):
        raw_answers = resp.get("answers")
    result: dict[str, Any] = {}
    if isinstance(raw_answers, list):
        for item in raw_answers:
            qid = getattr(item, "id", None) or (item.get("id") if isinstance(item, dict) else None)
            if qid:
                result[str(qid)] = item
    elif isinstance(raw_answers, dict):
        result = raw_answers
    return result


def _get_answer_val(answers: dict[str, Any], key: str, default: Any) -> Any:
    item = answers.get(key)
    if item is None:
        return default
    if isinstance(item, dict):
        for field in ("value", "score", "probability", "choice", "answer"):
            if item.get(field) is not None:
                return item[field]
        return default
    for field in ("value", "score", "probability", "choice", "answer"):
        val = getattr(item, field, None)
        if val is not None:
            return val
    return default


def _get_answer_conf(answers: dict[str, Any], key: str, default: float) -> float:
    item = answers.get(key)
    if item is None:
        return default
    val = item.get("confidence") if isinstance(item, dict) else getattr(item, "confidence", None)
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default
