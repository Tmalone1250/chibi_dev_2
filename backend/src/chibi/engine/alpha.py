"""Alpha node: OHLCV context + AI_DIRECTED_ENTRY (paper-only) + deterministic strategies."""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any

import httpx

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
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken, FocusState, PendingOrder
from chibi.domain.pool_identity import is_valid_pool_address
from chibi.storage.database import AgentDatabase, utc_now
from chibi.strategies.scalper_engine import evaluate_scalper_entry

logger = logging.getLogger("chibi.engine.alpha")


def evaluate_ai_directed_gates(
    cand: CandidateToken,
    dec: AlphaDecision,
    *,
    soak_seconds: float,
    safety_passed: bool,
    config: AgentConfig,
) -> tuple[bool, str]:
    """Evaluate paper-only AI_DIRECTED_ENTRY gates. Returns (eligible, exact_reason)."""
    if config.EXECUTION_MODE != "paper":
        return False, "PAPER_ONLY_LIVE_BLOCKED"
    if not config.AI_DIRECTED_ENTRY_ENABLED:
        return False, "AI_DIRECTED_DISABLED"
    if not safety_passed:
        return False, "SAFETY_UNVERIFIED"
    if soak_seconds < config.AI_DIRECTED_MIN_SOAK_SECONDS:
        return False, f"SOAKING ({int(soak_seconds)}/{int(config.AI_DIRECTED_MIN_SOAK_SECONDS)}s)"
    if not is_valid_pool_address(cand.pair_address, cand.mint):
        return False, "INVALID_PINNED_POOL"
    if dec.rationale.startswith("Decision API error"):
        return False, "DECISION_API_ERROR"
    if dec.action != "BUY":
        return False, f"AI_ACTION_{dec.action}"
    if dec.action_confidence < config.AI_DIRECTED_MIN_CONFIDENCE:
        return (
            False,
            f"LOW_CONFIDENCE ({int(dec.action_confidence * 100)}% < {int(config.AI_DIRECTED_MIN_CONFIDENCE * 100)}%)",
        )
    if dec.narrative_strength < config.AI_DIRECTED_MIN_NARRATIVE_SCORE:
        return (
            False,
            f"LOW_NARRATIVE ({dec.narrative_strength:.1f} < {config.AI_DIRECTED_MIN_NARRATIVE_SCORE:.1f})",
        )
    if dec.momentum_quality < config.AI_DIRECTED_MIN_MOMENTUM_SCORE:
        return (
            False,
            f"LOW_MOMENTUM ({dec.momentum_quality:.1f} < {config.AI_DIRECTED_MIN_MOMENTUM_SCORE:.1f})",
        )
    if (
        config.vampire_mode() == "ENFORCED"
        and dec.vamp_evidence_status == "SUBSTANTIATED"
        and dec.is_copycat_vamp > config.AI_DIRECTED_MAX_VAMP_SCORE
    ):
        return (
            False,
            f"HIGH_VAMP ({dec.is_copycat_vamp:.2f} > {config.AI_DIRECTED_MAX_VAMP_SCORE:.2f})",
        )
    min_mc = config.MIN_MC_USD
    max_mc = config.MAX_MC_USD
    # Fail closed on missing, non-finite, or malformed market data regardless of volume mode
    if (
        not math.isfinite(cand.market_cap_usd)
        or cand.market_cap_usd <= 0
        or not math.isfinite(cand.liquidity_usd)
        or cand.liquidity_usd <= 0
        or not math.isfinite(cand.volume_1h_usd)
        or cand.volume_1h_usd < 0
    ):
        return False, "MISSING_OR_MALFORMED_MARKET_DATA"

    if cand.liquidity_usd < config.MIN_LIQUIDITY_USD:
        return False, f"LOW_LIQUIDITY (${cand.liquidity_usd:,.0f})"
    if not (min_mc <= cand.market_cap_usd <= max_mc):
        return False, f"MC_OUT_OF_RANGE (${cand.market_cap_usd:,.0f})"

    vol_mode = config.ai_directed_volume_mode()
    if cand.volume_1h_usd < config.MIN_VOL_1H_USD:
        if vol_mode == "ENFORCED":
            return False, f"LOW_VOLUME_1H (${cand.volume_1h_usd:,.0f})"
        if vol_mode == "ADVISORY":
            return True, f"APPROVED:AI_DIRECTED_ENTRY [LOW_VOLUME_1H_ADVISORY:${cand.volume_1h_usd:,.0f}]"

    return True, "APPROVED:AI_DIRECTED_ENTRY"


async def run_alpha_node(
    state: dict[str, Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    http_client: httpx.AsyncClient,
    decision_client: GeminiDecisionClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
) -> dict[str, Any]:
    """Evaluate safe watchlist candidates and emit at most one PendingOrder BUY."""
    now_dt = utc_now()
    now_ts = now_dt.timestamp()
    enabled_strats = config.enabled_chart_strategies()
    ai_directed_active = config.is_ai_directed_active()
    deterministic_strats = enabled_strats - {"AI_DIRECTED_ENTRY"}

    watchlist = db.get_watchlist()
    safe_mints = {
        c["mint"] for c in (state.get("safe_candidates") or []) if isinstance(c, dict) and c.get("mint")
    }
    safe_entries = [w for w in watchlist if w["mint"] in safe_mints and w.get("safety_passed")]
    safe_entries.sort(
        key=lambda w: float((w.get("leg2_breakdown") or {}).get("rank_score") or 0.0),
        reverse=True,
    )
    safe_entries = safe_entries[: max(1, int(config.AI_CANDIDATE_BATCH_SIZE))]
    if not safe_entries:
        return {"pending_order": None}

    candidates: list[CandidateToken] = []
    soak_sec_by_mint: dict[str, float] = {}
    scalper_by_mint: dict[str, Any] = {}
    bt_score_by_mint: dict[str, int] = {}

    # 1. Contextual OHLCV + Scalper/Breakout telemetry (preserved for research even in AI-directed mode)
    for entry in safe_entries:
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

    # 2. Gemini Decisions batch evaluation (30m narrative cache for routine monitoring)
    decisions = await decision_client.evaluate_batch(
        candidates, config=config, breakout_scores=bt_score_by_mint
    )

    approved_pool: list[tuple[CandidateToken, str, AlphaDecision, dict[str, Any]]] = []
    latest_rationale = ""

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
            evict_reason is None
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

        if ai_directed_active:
            ai_ok, ai_reason = evaluate_ai_directed_gates(
                cand,
                dec,
                soak_seconds=soak_sec,
                safety_passed=bool(entry.get("safety_passed", False)),
                config=config,
            )
            if ai_ok:
                # Never allow a stale cached BUY to authorize execution — refresh live market + Gemini decision!
                if dec.from_narrative_cache:
                    live_pairs = await fetch_dexscreener_pairs_batched(http_client, config, [mint])
                    pinned, pin_status = select_pinned_dexscreener_pair(
                        live_pairs, mint=mint, pair_address=cand.pair_address
                    )
                    if pinned is None or pin_status not in ("MATCHED", "INCOMPLETE_DATA"):
                        ai_ok = False
                        ai_reason = f"FRESH_MARKET_UNAVAILABLE ({pin_status})"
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
                        ai_ok, ai_reason = evaluate_ai_directed_gates(
                            cand,
                            dec,
                            soak_seconds=soak_sec,
                            safety_passed=bool(entry.get("safety_passed", False)),
                            config=config,
                        )
                        if not ai_ok:
                            ai_reason = f"FRESH_RECHECK:{ai_reason}"

            if ai_ok:
                approved = True
                entry_eligible = True
                chosen_strategy = "AI_DIRECTED_ENTRY"
                entry_reason = ai_reason
                dec.low_volume_advisory = "LOW_VOLUME_1H_ADVISORY" in ai_reason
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
        dec.setup_type = chosen_strategy if approved else sig.setup_type
        dec.leg2_score = leg2_score
        dec.breakout_telemetry = sig.breakout_telemetry.model_dump() if sig.breakout_telemetry else None

        scores_payload = {
            **dec.model_dump(),
            "last_vamp_strike_assessment_id": last_strike_assess_id,
        }
        db.log_decision(
            mint=mint,
            symbol=cand.symbol,
            phase="ENTRY",
            action=dec.action,
            confidence=dec.action_confidence,
            scores=scores_payload,
            rationale=dec.rationale,
            now=now_dt,
        )
        db.log_discovery_events_batch(
            [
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
                    "provenance": "cache" if dec.from_narrative_cache else "gemini_live",
                }
            ],
            max_rows=config.DISCOVERY_TELEMETRY_MAX_ROWS,
        )
        db.log_action(
            mode=config.EXECUTION_MODE,
            action="DECISION_1",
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
            breakout_score=sig.breakout_telemetry.score if sig.breakout_telemetry else None,
            breakout_state=sig.breakout_telemetry.state if sig.breakout_telemetry else None,
            strategy=chosen_strategy if approved else ("AI_DIRECTED_ENTRY" if ai_directed_active else sig.setup_type),
            reason=entry_reason,
            pair_address=cand.pair_address,
            dex_id=cand.dex_id,
        )
        db.upsert_watchlist_entry(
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

    if latest_rationale:
        db.set_last_decision_rationale(latest_rationale)

    if not approved_pool:
        return {"pending_order": None, "last_decision_rationale": latest_rationale}

    # Winner Selection
    approved_pool.sort(
        key=lambda item: (
            item[2].action_confidence,
            item[2].narrative_strength + item[2].momentum_quality,
            -item[2].is_copycat_vamp,
        ),
        reverse=True,
    )
    winner_cand, winner_strat, winner_dec, _ = approved_pool[0]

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
        reason=winner_strat if winner_strat == "AI_DIRECTED_ENTRY" else f"ALPHA_{winner_strat}",
        rationale=winner_dec.rationale,
        entry_confidence=winner_dec.action_confidence,
        entry_assessment_source=(
            "narrative_cache"
            if winner_dec.from_narrative_cache
            else ("deterministic_fallback" if str(winner_dec.assessment_id or "").startswith("fb-") else "gemini_live")
        ),
        entry_assessed_at=winner_dec.assessed_at or now_dt.isoformat(),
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
        logger.info(
            "[Alpha] Operating mode ASSISTED — queued proposal %s for $%s (%s)",
            prop.get("proposal_id"),
            winner_cand.symbol,
            winner_cand.mint[:8],
        )
        return {"pending_order": None, "last_decision_rationale": latest_rationale}

    return {"pending_order": order.model_dump(), "last_decision_rationale": latest_rationale}
