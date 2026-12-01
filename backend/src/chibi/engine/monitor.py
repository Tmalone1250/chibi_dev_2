"""Position monitor node: deterministic exits first, then scheduled paper-only AI position management."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.dexscreener import fetch_dexscreener_pairs_batched, select_pinned_dexscreener_pair
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder
from chibi.domain.pool_identity import WSOL_MINT
from chibi.storage.database import AgentDatabase, utc_now
from chibi.storage.ledger import StateLedger
from chibi.strategies.chart_exits import (
    active_cost_basis_sol,
    compute_net_lifecycle_pnl,
    evaluate_chart_exit,
)
from chibi.strategies.leg2_predictor import compute_leg2_score

logger = logging.getLogger("chibi.engine.monitor")


def is_position_assessment_due(
    pos: dict[str, Any],
    *,
    current_pnl_pct: float,
    current_liquidity_usd: Optional[float],
    config: AgentConfig,
    now_dt: datetime,
) -> bool:
    """Schedule AI position assessment every 30-60s or on bounded material market changes."""
    last = pos.get("last_ai_assessment")
    if not isinstance(last, dict) or not last.get("assessed_at"):
        return True
    try:
        last_dt = datetime.fromisoformat(str(last["assessed_at"]))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        elapsed = (now_dt - last_dt).total_seconds()
    except Exception:
        return True

    if elapsed >= config.AI_POSITION_POLL_SECONDS:
        return True
    if elapsed < config.AI_POSITION_MIN_REASSESS_SECONDS:
        return False

    prev_pnl = last.get("observed_pnl_pct")
    if prev_pnl is not None and abs(current_pnl_pct - float(prev_pnl)) >= config.AI_POSITION_MATERIAL_PNL_DELTA_PCT:
        return True

    prev_liq = last.get("observed_liquidity_usd")
    if (
        prev_liq is not None
        and float(prev_liq) > 0
        and current_liquidity_usd is not None
        and current_liquidity_usd > 0
    ):
        drop_pct = ((float(prev_liq) - current_liquidity_usd) / float(prev_liq)) * 100.0
        if drop_pct >= config.AI_POSITION_MATERIAL_LIQ_DROP_PCT:
            return True

    return False


async def resolve_position_sol_value(
    pos: dict[str, Any],
    *,
    est_sol_per_token: Optional[float],
    jupiter: JupiterClient,
    http_client: httpx.AsyncClient,
    config: AgentConfig,
    proximity_pct: float = 2.0,
) -> tuple[float, str]:
    """Estimate position SOL value via batched price, upgrading to exact Jupiter quote near triggers."""
    token_amount = int(pos.get("token_amount") or pos.get("reference_token_amount") or 0)
    decimals = int(pos.get("token_decimals") or 6)
    if token_amount <= 0:
        return 0.0, "zero_amount"

    est_sol = (
        (token_amount / (10**decimals)) * est_sol_per_token
        if (est_sol_per_token is not None and est_sol_per_token > 0)
        else float(pos.get("current_sol_value") or 0.0)
    )

    basis = active_cost_basis_sol(pos)
    need_exact = bool(pos.get("whale_shadow_exit_flag")) or bool(pos.get("pending_exit_reason")) or est_sol <= 0
    if not need_exact and basis > 0:
        pnl_pct = ((est_sol - basis) / basis) * 100.0
        eff_sl = config.HARD_STOP_LOSS_PCT
        if pos.get("effective_hard_stop_pct") is not None:
            eff_sl = min(eff_sl, float(pos["effective_hard_stop_pct"]))
        sl_pct = -(eff_sl * 100.0)
        if pnl_pct <= sl_pct + proximity_pct:
            need_exact = True
        elif not pos.get("partial_tp_taken") and pnl_pct >= (config.PARTIAL_TP_TRIGGER_PCT - proximity_pct):
            need_exact = True
        elif pos.get("breakeven_armed") and pnl_pct <= (config.BREAKEVEN_FLOOR_PCT * 100.0 + proximity_pct):
            need_exact = True
        elif pos.get("trail_armed"):
            peak = float(pos.get("peak_sol_value") or est_sol)
            if peak > 0:
                pb_pct = ((peak - est_sol) / peak) * 100.0
                active_pb = (
                    config.RUNNER_TRAIL_PULLBACK_PCT
                    if pos.get("partial_tp_taken")
                    else (config.TRAIL_PULLBACK_PCT * 100.0)
                )
                if pb_pct >= (active_pb - proximity_pct):
                    need_exact = True

    if need_exact:
        order = await jupiter.fetch_swap_order(
            http_client,
            input_mint=pos["mint"],
            output_mint=WSOL_MINT,
            amount_atomic=token_amount,
        )
        if order and order.get("outAmount"):
            try:
                exact_sol = int(order["outAmount"]) / 1e9
                if exact_sol > 0:
                    return exact_sol, "jupiter_swap_v2_quote"
            except (TypeError, ValueError):
                pass

    return est_sol, "jupiter_price_v3"


async def run_position_monitor_node(
    state: dict[str, Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    decision_client: GeminiDecisionClient,
) -> dict[str, Any]:
    """Monitor open Chart positions: deterministic protection ALWAYS runs first, then paper-only AI assessment."""
    now_dt = utc_now()
    st = db.get_state(now=now_dt)
    chart_positions = [dict(p) for p in (st["chart_positions"] or [])]
    if not chart_positions:
        if st["focus_state"] != FocusState.SCANNING.value:
            db.set_focus_state(FocusState.SCANNING.value)
        return {"focus_state": FocusState.SCANNING.value, "chart_positions": [], "pending_order": None}

    mints = list(dict.fromkeys(p["mint"] for p in chart_positions if p.get("mint")))
    prices_sol, _ = await jupiter.fetch_prices_in_sol(http_client, mints)
    pairs = await fetch_dexscreener_pairs_batched(http_client, config, mints)

    exit_candidates: list[tuple[int, int, PendingOrder]] = []
    reentry_order: Optional[PendingOrder] = None
    surviving_positions: list[dict[str, Any]] = []
    due_ai_contexts: list[tuple[int, dict[str, Any], dict[str, Any]]] = []

    for idx, pos in enumerate(chart_positions):
        mint = pos["mint"]
        pinned_pair, pin_status = select_pinned_dexscreener_pair(
            pairs, mint=mint, pair_address=pos.get("pair_address")
        )
        liq_usd = (
            float((pinned_pair.get("liquidity") or {}).get("usd") or 0.0)
            if pinned_pair and pin_status in ("MATCHED", "INCOMPLETE_DATA")
            else None
        )
        flow_available = pinned_pair is not None and pin_status == "MATCHED"
        m5 = ((pinned_pair or {}).get("txns") or {}).get("m5") or {}
        buys_5m = int(m5.get("buys") or 0) if flow_available else None
        sells_5m = int(m5.get("sells") or 0) if flow_available else None

        curr_sol, _ = await resolve_position_sol_value(
            pos,
            est_sol_per_token=prices_sol.get(mint),
            jupiter=jupiter,
            http_client=http_client,
            config=config,
        )

        # Case A: Open position (token_amount > 0)
        if int(pos.get("token_amount") or 0) > 0:
            # 1. Deterministic protective exits ALWAYS run first (independent of AI)
            ex = evaluate_chart_exit(
                pos,
                current_sol=curr_sol,
                current_liquidity_usd=liq_usd,
                buys_5m=buys_5m,
                sells_5m=sells_5m,
                flow_available=flow_available,
                config=config,
                now_dt=now_dt,
            )
            surviving_positions.append(pos)

            if ex is not None:
                exit_candidates.append((ex.priority, idx, ex.order))
                continue

            # 2. Retry any preserved pending_exit_reason (from prior unavailable paper quote)
            if pos.get("pending_exit_reason"):
                exit_candidates.append(
                    (
                        1,
                        idx,
                        PendingOrder(
                            lane="chart_slot",
                            side="SELL",
                            mint=mint,
                            symbol=pos.get("symbol", ""),
                            pair_address=pos.get("pair_address"),
                            dex_id=pos.get("dex_id"),
                            amount_atomic=int(pos["token_amount"]),
                            token_decimals=int(pos.get("token_decimals") or 6),
                            strategy=str(pos.get("strategy") or "AI_DIRECTED_ENTRY"),
                            reason=str(pos["pending_exit_reason"]),
                            target_state=FocusState.SCANNING.value,
                            apply_cooldown=True,
                            opened_at=pos.get("opened_at"),
                            entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
                        ),
                    )
                )
                continue

            # 3. Paper-only scheduled AI position assessment (only when no mandatory exit triggered)
            if config.is_ai_position_manager_active():
                basis = active_cost_basis_sol(pos)
                gross_pnl_sol = (curr_sol - basis) if basis > 0 else 0.0
                gross_pnl_pct = ((gross_pnl_sol / basis) * 100.0) if basis > 0 else 0.0
                if is_position_assessment_due(
                    pos,
                    current_pnl_pct=gross_pnl_pct,
                    current_liquidity_usd=liq_usd,
                    config=config,
                    now_dt=now_dt,
                ):
                    try:
                        opened_dt = datetime.fromisoformat(str(pos["opened_at"]))
                        if opened_dt.tzinfo is None:
                            opened_dt = opened_dt.replace(tzinfo=timezone.utc)
                        held_sec = max(0.0, (now_dt - opened_dt).total_seconds())
                    except Exception:
                        held_sec = 0.0

                    peak_sol = float(pos.get("peak_sol_value") or curr_sol)
                    peak_pnl_pct = ((peak_sol - basis) / basis) * 100.0 if basis > 0 else 0.0
                    net_info = compute_net_lifecycle_pnl(
                        pos,
                        current_sol=curr_sol,
                        est_close_fee_sol=config.PAPER_TX_FEE_SOL,
                    )
                    entry_liq = float(pos.get("entry_liquidity_usd") or 0.0)
                    liq_drop_pct = (
                        ((liq_usd - entry_liq) / entry_liq) * 100.0
                        if (entry_liq > 0 and liq_usd is not None and liq_usd > 0)
                        else None
                    )
                    prev_assess = pos.get("last_ai_assessment") or {}
                    prev_pnl = prev_assess.get("observed_pnl_pct")
                    pnl_delta_last = (gross_pnl_pct - float(prev_pnl)) if prev_pnl is not None else None

                    vol = (pinned_pair or {}).get("volume") or {}
                    pc = (pinned_pair or {}).get("priceChange") or {}
                    eff_sl = config.HARD_STOP_LOSS_PCT
                    if pos.get("effective_hard_stop_pct") is not None:
                        eff_sl = min(eff_sl, float(pos["effective_hard_stop_pct"]))

                    ctx = {
                        "mint": mint,
                        "opened_at": str(pos.get("opened_at") or ""),
                        "symbol": str(pos.get("symbol") or ""),
                        "holding_seconds": held_sec,
                        "entry_sol": float(pos.get("entry_sol") or 0.0),
                        "remaining_basis_sol": basis,
                        "current_sol_value": curr_sol,
                        "gross_pnl_sol": gross_pnl_sol,
                        "gross_pnl_pct": gross_pnl_pct,
                        "est_net_pnl_sol": net_info[0] if net_info is not None else None,
                        "est_exit_fee_sol": config.PAPER_TX_FEE_SOL,
                        "peak_pnl_pct": peak_pnl_pct,
                        "mfe_pct": float(pos.get("mfe_pct") or 0.0),
                        "mae_pct": float(pos.get("mae_pct") or 0.0),
                        "pnl_delta_since_last_pct": pnl_delta_last,
                        "price_change_5m_pct": float(pc.get("m5") or 0.0),
                        "price_change_1h_pct": float(pc.get("h1") or 0.0),
                        "volume_5m_usd": float(vol.get("m5") or 0.0),
                        "volume_1h_usd": float(vol.get("h1") or 0.0),
                        "buys_5m": buys_5m or 0,
                        "sells_5m": sells_5m or 0,
                        "buy_ratio_5m": pos.get("last_5m_buy_ratio"),
                        "current_liquidity_usd": liq_usd,
                        "liquidity_drop_pct": liq_drop_pct,
                        "effective_sl_pct": eff_sl * 100.0,
                        "breakeven_armed": bool(pos.get("breakeven_armed", False)),
                        "trail_armed": bool(pos.get("trail_armed", False)),
                        "partial_tp_taken": bool(pos.get("partial_tp_taken", False)),
                        "entry_confidence": pos.get("entry_confidence"),
                        "entry_rationale": pos.get("entry_rationale") or "",
                    }
                    due_ai_contexts.append((idx, pos, ctx))
            continue

        # Case B: WATCHING_REENTRY (token_amount == 0, watch_started_at set)
        if pos.get("watch_started_at"):
            run_peak = float(pos.get("run_peak_sol") or pos.get("peak_sol_value") or curr_sol)
            retrace_low = (
                min(float(pos.get("retrace_low_sol") or curr_sol), curr_sol)
                if curr_sol > 0
                else float(pos.get("retrace_low_sol") or 0.0)
            )
            pos["current_sol_value"] = round(curr_sol, 6)
            pos["retrace_low_sol"] = round(retrace_low, 6)
            pos["run_peak_sol"] = round(run_peak, 6)

            try:
                watch_dt = datetime.fromisoformat(pos["watch_started_at"])
                if watch_dt.tzinfo is None:
                    watch_dt = watch_dt.replace(tzinfo=timezone.utc)
                watch_min = (now_dt - watch_dt).total_seconds() / 60.0
            except Exception:
                watch_min = 0.0

            bleed_frac = ((run_peak - curr_sol) / run_peak) if run_peak > 0 and curr_sol > 0 else 0.0
            enabled_strats = config.enabled_chart_strategies()
            abandon_reason: Optional[str] = None
            if (
                "LEG2_ENTRY" not in enabled_strats
                or int(pos.get("reentry_count") or 0) >= config.MAX_REENTRIES_PER_MINT
            ):
                abandon_reason = "LEG2_DISABLED_OR_MAX"
            elif bleed_frac >= config.WATCH_MAX_BLEED_PCT:
                abandon_reason = f"WATCH_BLEED (-{bleed_frac * 100:.1f}%)"
            elif watch_min >= config.WATCH_TIMEOUT_MINUTES:
                abandon_reason = f"WATCH_TIMEOUT ({watch_min:.1f}m)"

            if abandon_reason:
                db.set_cooldown(mint, minutes=config.COOLDOWN_HOURS * 60.0, reason=abandon_reason, now=now_dt)
                continue

            curl_frac = ((curr_sol - retrace_low) / retrace_low) if retrace_low > 0 else 0.0
            tot_5m = (buys_5m or 0) + (sells_5m or 0)
            buy_ratio = ((buys_5m or 0) / tot_5m) if tot_5m > 0 else 0.0

            if (
                reentry_order is None
                and curl_frac >= config.REENTRY_CURL_PCT
                and tot_5m > 0
                and buy_ratio >= config.REENTRY_MIN_BUY_RATIO
                and float(st["sol_balance"]) >= config.TRADE_SIZE_SOL
            ):
                vol = (pinned_pair or {}).get("volume") or {}
                pc = (pinned_pair or {}).get("priceChange") or {}
                leg2 = compute_leg2_score(
                    buys_5m=buys_5m or 0,
                    sells_5m=sells_5m or 0,
                    vol_5m_usd=float(vol.get("m5") or 0.0),
                    vol_1h_usd=float(vol.get("h1") or 0.0),
                    price_change_5m_pct=float(pc.get("m5") or 0.0),
                    price_change_1h_pct=float(pc.get("h1") or 0.0),
                    market_cap_usd=float((pinned_pair or {}).get("marketCap") or 0.0),
                    liquidity_usd=liq_usd or 0.0,
                    entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
                )
                if leg2.score >= config.REENTRY_MIN_LEG2_PREDICTOR_SCORE:
                    re_dec = await decision_client.evaluate_leg2_reentry(
                        mint=mint,
                        symbol=pos.get("symbol", ""),
                        curl_pct=curl_frac,
                        buy_ratio_5m=buy_ratio,
                        leg2_score=leg2.score,
                        config=config,
                    )
                    if re_dec.approved:
                        live_sol, _ = await resolve_position_sol_value(
                            pos, est_sol_per_token=None, jupiter=jupiter, http_client=http_client, config=config
                        )
                        chase_frac = ((live_sol - curr_sol) / curr_sol) if curr_sol > 0 else 0.0
                        if chase_frac > config.MAX_REENTRY_CHASE_PCT or live_sol > run_peak:
                            continue
                        reentry_order = PendingOrder(
                            lane="chart_slot",
                            side="BUY",
                            mint=mint,
                            symbol=pos.get("symbol", ""),
                            pair_address=pos.get("pair_address"),
                            dex_id=pos.get("dex_id"),
                            amount_atomic=int(round(config.TRADE_SIZE_SOL * 1e9)),
                            token_decimals=int(pos.get("token_decimals") or 6),
                            strategy="LEG2_ENTRY",
                            reason="LEG_2_REENTRY",
                            rationale=re_dec.rationale,
                            target_state=FocusState.IN_POSITION.value,
                            is_reentry_same_mint=True,
                            entry_liquidity_usd=liq_usd or float(pos.get("entry_liquidity_usd") or 0.0),
                        )

            surviving_positions.append(pos)

    # 4. Run batched AI position assessments ONLY if no higher-priority deterministic exit already queued
    if due_ai_contexts and not exit_candidates and config.is_ai_position_manager_active():
        assessments = await decision_client.evaluate_positions_batch(
            [ctx for _, _, ctx in due_ai_contexts],
            config=config,
        )
        # Re-read live DB open positions so we reject assessments for already-closed positions
        live_open_keys = {
            f"{p.get('mint')}:{p.get('opened_at')}"
            for p in (db.get_state(now=now_dt)["chart_positions"] or [])
            if int(p.get("token_amount") or 0) > 0
        }
        now_post = utc_now()

        for idx, pos, ctx in due_ai_contexts:
            key = f"{pos['mint']}:{pos.get('opened_at', '')}"
            if key not in live_open_keys:
                continue
            assess = assessments.get(key)
            if assess is None:
                continue
            # Reject mismatched position identity
            if assess.mint != pos["mint"] or assess.opened_at != str(pos.get("opened_at") or ""):
                continue
            # Reject stale assessments
            try:
                a_dt = datetime.fromisoformat(assess.assessed_at)
                if a_dt.tzinfo is None:
                    a_dt = a_dt.replace(tzinfo=timezone.utc)
                if (now_post - a_dt).total_seconds() > config.AI_POSITION_MAX_AGE_SECONDS:
                    continue
            except Exception:
                continue

            pos["last_ai_assessment"] = assess.model_dump()
            entry_reason = f"POSITION_{assess.action}"

            if assess.action == "PROTECT" and assess.source in ("gemini_live", "deterministic_fallback"):
                # PROTECT may ONLY tighten existing protection, never loosen it
                cur_sl = (
                    min(config.HARD_STOP_LOSS_PCT, float(pos["effective_hard_stop_pct"]))
                    if pos.get("effective_hard_stop_pct") is not None
                    else config.HARD_STOP_LOSS_PCT
                )
                pos["effective_hard_stop_pct"] = min(cur_sl, config.AI_POSITION_PROTECT_TIGHTEN_SL_PCT)
                pos["trail_armed"] = True
                if ctx["gross_pnl_pct"] >= config.BREAKEVEN_FLOOR_PCT * 100.0:
                    pos["breakeven_armed"] = True
                entry_reason = f"PROTECT_TIGHTENED (SL=-{pos['effective_hard_stop_pct']*100:.0f}%, TRAIL=ON)"

            elif (
                assess.action == "EXIT"
                and assess.source in ("gemini_live", "deterministic_fallback")
                and assess.confidence >= config.AI_POSITION_MIN_EXIT_CONFIDENCE
            ):
                entry_reason = f"AI_POSITION_EXIT ({assess.confidence:.0%})"
                exit_candidates.append(
                    (
                        5,  # Strictly lower priority than deterministic exits (0-4)
                        idx,
                        PendingOrder(
                            lane="chart_slot",
                            side="SELL",
                            mint=pos["mint"],
                            symbol=pos.get("symbol", ""),
                            pair_address=pos.get("pair_address"),
                            dex_id=pos.get("dex_id"),
                            amount_atomic=int(pos["token_amount"]),
                            token_decimals=int(pos.get("token_decimals") or 6),
                            strategy=str(pos.get("strategy") or "AI_DIRECTED_ENTRY"),
                            reason=entry_reason,
                            rationale=assess.rationale,
                            target_state=FocusState.SCANNING.value,
                            apply_cooldown=True,
                            opened_at=pos.get("opened_at"),
                            entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
                        ),
                    )
                )
            elif assess.action == "EXIT":
                entry_reason = (
                    f"EXIT_LOW_CONF ({assess.confidence:.0%} < {config.AI_POSITION_MIN_EXIT_CONFIDENCE:.0%})"
                )

            db.log_decision(
                mint=pos["mint"],
                symbol=pos.get("symbol", ""),
                phase="POSITION",
                action=assess.action,
                confidence=assess.confidence,
                scores={
                    "source": assess.source,
                    "approved": assess.action == "EXIT" and entry_reason.startswith("AI_POSITION_EXIT"),
                    "entry_reason": entry_reason,
                    "observed_pnl_pct": assess.observed_pnl_pct,
                },
                rationale=assess.rationale,
                now=now_post,
            )
            db.log_action(
                mode=config.EXECUTION_MODE,
                action="POSITION_DECISION",
                symbol=pos.get("symbol", ""),
                asset_id=pos["mint"],
                pnl_pct=assess.observed_pnl_pct,
                strategy=str(pos.get("strategy") or "AI_DIRECTED_ENTRY"),
                reason=entry_reason,
            )
            logger.info(
                "[Monitor/AI] $%s | action=%s(%.0f%%) src=%s | pnl=%+.1f%% | %s",
                pos.get("symbol", ""),
                assess.action,
                assess.confidence * 100,
                assess.source,
                assess.observed_pnl_pct,
                entry_reason,
            )

    new_focus = (
        FocusState.IN_POSITION.value
        if any(int(p.get("token_amount") or 0) > 0 for p in surviving_positions)
        else (
            FocusState.WATCHING_REENTRY.value
            if any(p.get("watch_started_at") for p in surviving_positions)
            else FocusState.SCANNING.value
        )
    )
    ledger.update_lane_positions_only(lane="chart_slot", positions=surviving_positions, focus_state=new_focus)

    chosen_order: Optional[PendingOrder] = None
    if exit_candidates:
        exit_candidates.sort(key=lambda t: (t[0], t[1]))
        chosen_order = exit_candidates[0][2]
    elif reentry_order is not None:
        chosen_order = reentry_order

    return {
        "focus_state": new_focus,
        "chart_positions": surviving_positions,
        "pending_order": chosen_order.model_dump() if chosen_order else None,
    }
