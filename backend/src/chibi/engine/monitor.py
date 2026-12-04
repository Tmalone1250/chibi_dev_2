"""Position monitor node: deterministic exits first, then scheduled paper-only AI position management."""

from __future__ import annotations

import logging
import uuid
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
from chibi.storage.protection_repo import get_position_protection
from chibi.strategies.chart_exits import (
    active_cost_basis_sol,
    compute_net_lifecycle_pnl,
    evaluate_chart_exit,
)
from chibi.strategies.leg2_predictor import compute_leg2_score
from chibi.strategies.protection_engine import (
    evaluate_price_alerts,
    evaluate_user_protection_plan,
    finalize_protection_execution,
)
from chibi.strategies.safety_gate import SafetyGate

logger = logging.getLogger("chibi.engine.monitor")


def _extract_pair_price_usd(
    pairs: list[dict[str, Any]],
    *,
    mint: str,
    pair_address: Optional[str],
) -> tuple[Optional[float], Optional[dict[str, Any]]]:
    pinned, status = select_pinned_dexscreener_pair(pairs, mint=mint, pair_address=pair_address)
    chosen = pinned if (pinned and status in ("MATCHED", "INCOMPLETE_DATA")) else None
    if chosen is None:
        matching = [
            p
            for p in pairs
            if str((p.get("baseToken") or {}).get("address") or "") == mint
            and float((p.get("priceUsd") or 0) or 0) > 0
        ]
        if matching:
            matching.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0), reverse=True)
            chosen = matching[0]
    if chosen is None:
        return None, None
    try:
        px = float(chosen.get("priceUsd") or 0.0)
        return (px if px > 0 else None), chosen
    except (TypeError, ValueError):
        return None, chosen


async def evaluate_conditional_orders(
    *,
    conditional_orders: list[dict[str, Any]],
    pairs: list[dict[str, Any]],
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    safety_gate: Optional[SafetyGate] = None,
) -> list[dict[str, Any]]:
    """Evaluate active paper conditional/limit orders against fresh market prices."""
    if config.EXECUTION_MODE != "paper" or not conditional_orders:
        return []

    from chibi.engine.executor import execute_pending_order

    results: list[dict[str, Any]] = []
    st = db.get_state()
    open_positions = [p for p in (st["chart_positions"] or []) if int(p.get("token_amount") or 0) > 0]

    for cond in conditional_orders:
        order_id = cond["order_id"]
        status = str(cond.get("status") or "PENDING").upper()
        if status not in ("PENDING", "TRIGGERED", "AWAITING_QUOTE"):
            continue

        mint = cond["mint"]
        side = str(cond["side"]).upper()
        order_type = str(cond["order_type"]).upper()
        price_usd, chosen_pair = _extract_pair_price_usd(
            pairs, mint=mint, pair_address=cond.get("pair_address")
        )
        if price_usd is None or price_usd <= 0:
            continue

        triggered = status in ("TRIGGERED", "AWAITING_QUOTE")
        if not triggered:
            if order_type == "LIMIT_BUY":
                lim = cond.get("limit_price_usd")
                if lim is not None and price_usd <= float(lim):
                    triggered = True
            elif order_type == "LIMIT_SELL":
                lim = cond.get("limit_price_usd")
                if lim is not None and price_usd >= float(lim):
                    triggered = True
            elif order_type == "STOP_LOSS":
                trig = cond.get("trigger_price_usd")
                if trig is not None and price_usd <= float(trig):
                    triggered = True
            elif order_type == "TAKE_PROFIT":
                trig = cond.get("trigger_price_usd")
                if trig is not None and price_usd >= float(trig):
                    triggered = True
            elif order_type == "TRAILING_STOP":
                trail_pct = float(cond.get("trailing_pct") or 0.0)
                if trail_pct > 0:
                    prev_peak = float(cond.get("peak_price_usd") or price_usd)
                    new_peak = max(prev_peak, price_usd)
                    if new_peak != prev_peak or cond.get("peak_price_usd") is None:
                        db.update_conditional_order(order_id, peak_price_usd=new_peak)
                    pullback_pct = ((new_peak - price_usd) / new_peak) * 100.0 if new_peak > 0 else 0.0
                    if pullback_pct >= trail_pct:
                        triggered = True

        if not triggered:
            continue

        db.update_conditional_order(order_id, status="TRIGGERED")

        if side == "BUY":
            amount_sol = float(cond.get("amount_sol") or 0.0)
            if amount_sol <= 0:
                db.update_conditional_order(order_id, status="REJECTED", reserved_sol=0.0, error_detail="INVALID_AMOUNT")
                continue
            prot = cond.get("protection") or {}
            # Temporarily clear conditional reserved_sol while executing so ledger does not double-count
            orig_reserved_sol = float(cond.get("reserved_sol") or amount_sol)
            db.update_conditional_order(order_id, status="EXECUTING", reserved_sol=0.0)
            liq_usd = float(((chosen_pair or {}).get("liquidity") or {}).get("usd") or 0.0)
            pending = PendingOrder(
                lane="chart_slot",
                side="BUY",
                mint=mint,
                symbol=str(cond.get("symbol") or mint[:6]),
                pair_address=cond.get("pair_address") or (chosen_pair or {}).get("pairAddress"),
                dex_id=cond.get("dex_id") or (chosen_pair or {}).get("dexId"),
                amount_atomic=int(round(amount_sol * 1e9)),
                strategy="MANUAL_LIMIT",
                reason=f"CONDITIONAL_{order_type}",
                rationale=f"Triggered {order_type} @ ${price_usd:.6f}",
                entry_origin="MANUAL",
                authorization_origin="MANUAL_USER",
                management_ownership=str(prot.get("management_ownership") or "OPERATOR_MANAGED").upper(),  # type: ignore[arg-type]
                entry_price_usd=price_usd,
                stop_loss_pct=prot.get("stop_loss_pct"),
                take_profit_pct=prot.get("take_profit_pct"),
                trailing_stop_pct=prot.get("trailing_stop_pct"),
                stop_loss_price_usd=prot.get("stop_loss_price_usd"),
                take_profit_price_usd=prot.get("take_profit_price_usd"),
                override_strategy_cooldown=bool(prot.get("override_strategy_cooldown", False)),
                cooldown_overridden_reason=prot.get("cooldown_overridden_reason"),
                entry_liquidity_usd=liq_usd,
                target_state=FocusState.IN_POSITION.value,
            )
            res = await execute_pending_order(
                pending,
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                safety_gate=safety_gate,
            )
            if res.get("executed"):
                db.update_conditional_order(order_id, status="FILLED", reserved_sol=0.0, error_detail=None)
                db.log_operator_action("CONDITIONAL_FILLED", mint=mint, order_id=order_id, detail=f"{order_type} BUY @ ${price_usd:.6f}")
            elif res.get("reason") in ("SWAP_QUOTE_FAILED", "PAPER_EXIT_QUOTE_UNAVAILABLE"):
                db.update_conditional_order(
                    order_id, status="AWAITING_QUOTE", reserved_sol=orig_reserved_sol, error_detail=str(res.get("reason"))
                )
            else:
                db.update_conditional_order(
                    order_id, status="REJECTED", reserved_sol=0.0, error_detail=str(res.get("reason") or "EXECUTION_FAILED")
                )
            results.append({"order_id": order_id, **res})
        else:
            # SELL conditional order (LIMIT_SELL, STOP_LOSS, TAKE_PROFIT, TRAILING_STOP)
            pos = next(
                (
                    p
                    for p in open_positions
                    if p.get("mint") == mint
                    and (not cond.get("position_opened_at") or p.get("opened_at") == cond.get("position_opened_at"))
                ),
                None,
            )
            if pos is None or int(pos.get("token_amount") or 0) <= 0:
                db.update_conditional_order(
                    order_id, status="CANCELLED", reserved_tokens=0, error_detail="POSITION_NOT_FOUND"
                )
                continue

            rem_tokens = int(pos["token_amount"])
            sell_pct = cond.get("sell_pct")
            req_tokens = int(cond.get("token_amount") or 0)
            if sell_pct is not None and float(sell_pct) > 0:
                sell_tokens = rem_tokens if float(sell_pct) >= 99.9 else max(1, int(rem_tokens * (float(sell_pct) / 100.0)))
            elif req_tokens > 0:
                sell_tokens = min(rem_tokens, req_tokens)
            else:
                sell_tokens = rem_tokens

            is_full = sell_tokens >= rem_tokens
            db.update_conditional_order(order_id, status="EXECUTING")
            exit_origin = "PROTECTIVE" if order_type in ("STOP_LOSS", "TRAILING_STOP") else "MANUAL"
            pending = PendingOrder(
                lane="chart_slot",
                side="SELL" if is_full else "PARTIAL_SELL",
                mint=mint,
                symbol=str(pos.get("symbol") or cond.get("symbol") or mint[:6]),
                pair_address=pos.get("pair_address"),
                dex_id=pos.get("dex_id"),
                amount_atomic=sell_tokens,
                token_decimals=int(pos.get("token_decimals") or 6),
                strategy=str(pos.get("strategy") or "MANUAL_LIMIT"),
                reason=f"CONDITIONAL_{order_type}",
                rationale=f"Triggered {order_type} @ ${price_usd:.6f}",
                entry_origin=str(pos.get("entry_origin") or "AI").upper(),  # type: ignore[arg-type]
                exit_origin=exit_origin,  # type: ignore[arg-type]
                authorization_origin="USER_CONDITIONAL_PROTECTION",
                target_state=FocusState.SCANNING.value if is_full else FocusState.IN_POSITION.value,
                apply_cooldown=False,
                opened_at=pos.get("opened_at"),
                entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
            )
            res = await execute_pending_order(
                pending,
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                safety_gate=safety_gate,
            )
            if res.get("executed"):
                db.update_conditional_order(order_id, status="FILLED", reserved_tokens=0, error_detail=None)
                db.log_operator_action("CONDITIONAL_FILLED", mint=mint, order_id=order_id, detail=f"{order_type} SELL @ ${price_usd:.6f}")
            elif res.get("reason") == "PAPER_EXIT_QUOTE_UNAVAILABLE":
                db.update_conditional_order(order_id, status="AWAITING_QUOTE", error_detail="PAPER_EXIT_QUOTE_UNAVAILABLE")
            else:
                db.update_conditional_order(
                    order_id, status="REJECTED", reserved_tokens=0, error_detail=str(res.get("reason") or "EXECUTION_FAILED")
                )
            results.append({"order_id": order_id, **res})

    return results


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

    return est_sol, ("jupiter_price_v3" if (est_sol_per_token is not None and est_sol_per_token > 0) else "cached_position_value")


def _tighten_protection(pos: dict[str, Any], *, gross_pnl_pct: float, config: AgentConfig) -> None:
    """Monotonically tighten position protection (never loosen)."""
    cur_sl = (
        min(config.HARD_STOP_LOSS_PCT, float(pos["effective_hard_stop_pct"]))
        if pos.get("effective_hard_stop_pct") is not None
        else config.HARD_STOP_LOSS_PCT
    )
    pos["effective_hard_stop_pct"] = min(cur_sl, config.AI_POSITION_PROTECT_TIGHTEN_SL_PCT)
    pos["trail_armed"] = True
    if gross_pnl_pct >= config.BREAKEVEN_FLOOR_PCT * 100.0:
        pos["breakeven_armed"] = True


async def apply_ai_position_assessments(
    due_ai_contexts: list[tuple[int, dict[str, Any], dict[str, Any], int]],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    decision_client: GeminiDecisionClient,
    now_dt: Optional[datetime] = None,
) -> tuple[list[tuple[int, int, PendingOrder]], dict[str, dict[str, Any]]]:
    """Run batched AI position assessment, validate identity/freshness/ownership, and return exit orders & mutated positions."""
    if not due_ai_contexts or not config.is_ai_position_manager_active():
        return [], {}

    ref_now = now_dt or utc_now()
    assessments = await decision_client.evaluate_positions_batch(
        [ctx for _, _, ctx, _ in due_ai_contexts],
        config=config,
    )
    live_open_by_key = {
        f"{p.get('mint')}:{p.get('opened_at')}": dict(p)
        for p in (db.get_state(now=ref_now)["chart_positions"] or [])
        if int(p.get("token_amount") or 0) > 0
    }
    now_post = utc_now()
    exit_orders: list[tuple[int, int, PendingOrder]] = []
    updated_positions_by_key: dict[str, dict[str, Any]] = {}

    for idx, pos, ctx, pre_ownership_ver in due_ai_contexts:
        key = f"{pos['mint']}:{pos.get('opened_at', '')}"
        live_pos = live_open_by_key.get(key)
        if live_pos is None:
            continue
        assess = assessments.get(key)
        if assess is None:
            continue
        if assess.mint != pos["mint"] or assess.opened_at != str(pos.get("opened_at") or ""):
            continue
        try:
            a_dt = datetime.fromisoformat(assess.assessed_at)
            if a_dt.tzinfo is None:
                a_dt = a_dt.replace(tzinfo=timezone.utc)
            if (now_post - a_dt).total_seconds() > config.AI_POSITION_MAX_AGE_SECONDS:
                continue
        except Exception:
            continue

        mutated = dict(live_pos)
        mutated["last_ai_assessment"] = assess.model_dump()
        entry_reason = f"POSITION_{assess.action}"

        live_ownership = str(live_pos.get("management_ownership") or "AI_MANAGED").upper()
        live_ver = int(live_pos.get("ownership_version") or 0)
        ownership_blocks_action = live_ownership == "OPERATOR_MANAGED" or live_ver != pre_ownership_ver

        suppression_reason: Optional[str] = None
        if ownership_blocks_action:
            suppression_reason = (
                f"ADVISORY_{assess.action} (OPERATOR_MANAGED)"
                if live_ownership == "OPERATOR_MANAGED"
                else f"STALE_OWNERSHIP_VERSION ({pre_ownership_ver}->{live_ver})"
            )
            entry_reason = suppression_reason
        elif assess.action == "PROTECT" and assess.source in ("gemini_live", "deterministic_fallback"):
            _tighten_protection(mutated, gross_pnl_pct=ctx["gross_pnl_pct"], config=config)
            entry_reason = f"PROTECT_TIGHTENED (SL=-{mutated['effective_hard_stop_pct']*100:.0f}%, TRAIL=ON)"
        elif (
            assess.action == "EXIT"
            and assess.source in ("gemini_live", "deterministic_fallback")
            and assess.confidence >= config.AI_POSITION_MIN_EXIT_CONFIDENCE
        ):
            entry_reason = f"AI_POSITION_EXIT ({assess.confidence:.0%})"
            exit_orders.append(
                (
                    5,
                    idx,
                    PendingOrder(
                        lane="chart_slot",
                        side="SELL",
                        mint=mutated["mint"],
                        symbol=mutated.get("symbol", ""),
                        pair_address=mutated.get("pair_address"),
                        dex_id=mutated.get("dex_id"),
                        amount_atomic=int(mutated["token_amount"]),
                        token_decimals=int(mutated.get("token_decimals") or 6),
                        strategy=str(mutated.get("strategy") or "AI_DIRECTED_ENTRY"),
                        reason=entry_reason,
                        rationale=assess.rationale,
                        entry_origin=str(mutated.get("entry_origin") or "AI").upper(),  # type: ignore[arg-type]
                        exit_origin="AI",
                        target_state=FocusState.SCANNING.value,
                        apply_cooldown=True,
                        opened_at=mutated.get("opened_at"),
                        entry_liquidity_usd=float(mutated.get("entry_liquidity_usd") or 0.0),
                        monitor_sol_value=round(float(ctx["current_sol_value"]), 6),
                        price_source=str(ctx.get("price_source") or "jupiter_price_v3"),
                        decision_at=now_post.isoformat(),
                    ),
                )
            )
        elif assess.action == "EXIT":
            suppression_reason = (
                f"EXIT_LOW_CONF ({assess.confidence:.0%} < {config.AI_POSITION_MIN_EXIT_CONFIDENCE:.0%})"
            )
            entry_reason = suppression_reason

        updated_positions_by_key[key] = mutated
        suppressed_exit_detail = (
            {
                "suppression_reason": suppression_reason,
                "recommended_action": assess.action,
                "confidence": assess.confidence,
                "min_exit_confidence": config.AI_POSITION_MIN_EXIT_CONFIDENCE,
                "assessed_at": assess.assessed_at,
                "observed_sol_value": ctx.get("current_sol_value"),
                "price_source": ctx.get("price_source"),
                "gross_pnl_pct": ctx.get("gross_pnl_pct"),
                "est_net_pnl_sol": ctx.get("est_net_pnl_sol"),
                "mfe_pct": ctx.get("mfe_pct"),
                "mae_pct": ctx.get("mae_pct"),
                "effective_sl_pct": ctx.get("effective_sl_pct"),
                "trail_armed": ctx.get("trail_armed"),
                "breakeven_armed": ctx.get("breakeven_armed"),
            }
            if assess.action == "EXIT" and suppression_reason is not None
            else None
        )
        db.log_decision(
            mint=mutated["mint"],
            symbol=mutated.get("symbol", ""),
            phase="POSITION",
            action=assess.action,
            confidence=assess.confidence,
            scores={
                "source": assess.source,
                "approved": assess.action == "EXIT" and entry_reason.startswith("AI_POSITION_EXIT"),
                "entry_reason": entry_reason,
                "observed_pnl_pct": assess.observed_pnl_pct,
                "suppressed_exit": suppressed_exit_detail,
            },
            rationale=assess.rationale,
            now=now_post,
        )
        db.log_action(
            mode=config.EXECUTION_MODE,
            action="POSITION_DECISION",
            symbol=mutated.get("symbol", ""),
            asset_id=mutated["mint"],
            pnl_pct=assess.observed_pnl_pct,
            strategy=str(mutated.get("strategy") or "AI_DIRECTED_ENTRY"),
            reason=entry_reason,
            monitor_sol_value=round(float(ctx["current_sol_value"]), 6),
            price_source=str(ctx.get("price_source") or "jupiter_price_v3"),
            position_mfe_pct=ctx.get("mfe_pct"),
            position_mae_pct=ctx.get("mae_pct"),
        )
        logger.info(
            "[Monitor/AI] $%s | action=%s(%.0f%%) src=%s | pnl=%+.1f%% | %s",
            mutated.get("symbol", ""),
            assess.action,
            assess.confidence * 100,
            assess.source,
            assess.observed_pnl_pct,
            entry_reason,
        )

    return exit_orders, updated_positions_by_key


async def run_position_monitor_node(
    state: dict[str, Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    decision_client: GeminiDecisionClient,
    safety_gate: Optional[SafetyGate] = None,
) -> dict[str, Any]:
    """Monitor open Chart positions & conditional orders: deterministic protection ALWAYS runs first, then paper-only AI assessment."""
    now_dt = utc_now()
    tick_id = str(state.get("monitor_tick_id") or f"mon-{uuid.uuid4().hex[:12]}")
    scheduled_at = str(state.get("monitor_scheduled_at") or now_dt.isoformat())
    started_at = str(state.get("monitor_started_at") or now_dt.isoformat())
    inter_tick_interval_s = state.get("monitor_inter_tick_interval_s")
    scheduling_drift_s = state.get("monitor_scheduling_drift_s")
    defer_ai = bool(state.get("defer_ai_assessment", False))

    st = db.get_state(now=now_dt)
    chart_positions = [dict(p) for p in (st["chart_positions"] or [])]
    active_cond = db.list_conditional_orders(active_only=True)
    if not chart_positions and not active_cond:
        if st["focus_state"] != FocusState.SCANNING.value:
            db.set_focus_state(FocusState.SCANNING.value)
        return {"focus_state": FocusState.SCANNING.value, "chart_positions": [], "pending_order": None, "due_ai_contexts": []}

    mints = list(
        dict.fromkeys(
            [p["mint"] for p in chart_positions if p.get("mint")]
            + [c["mint"] for c in active_cond if c.get("mint")]
        )
    )
    prices_sol, _ = await jupiter.fetch_prices_in_sol(http_client, mints) if mints else ({}, {})
    pairs = await fetch_dexscreener_pairs_batched(http_client, config, mints) if mints else []

    if active_cond and config.EXECUTION_MODE == "paper":
        await evaluate_conditional_orders(
            conditional_orders=active_cond,
            pairs=pairs,
            config=config,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            safety_gate=safety_gate,
        )
        # Re-read state after any conditional order settlements
        st = db.get_state(now=now_dt)
        chart_positions = [dict(p) for p in (st["chart_positions"] or [])]
        if not chart_positions:
            return {"focus_state": st["focus_state"], "chart_positions": [], "pending_order": None, "due_ai_contexts": []}

    monitored_keys = {(str(p.get("mint") or ""), str(p.get("opened_at") or "")) for p in chart_positions}
    exit_candidates: list[tuple[int, int, PendingOrder]] = []
    reentry_order: Optional[PendingOrder] = None
    surviving_positions: list[dict[str, Any]] = []
    due_ai_contexts: list[tuple[int, dict[str, Any], dict[str, Any], int]] = []
    tick_rows: list[dict[str, Any]] = []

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
        curr_price_usd, _ = _extract_pair_price_usd(pairs, mint=mint, pair_address=pos.get("pair_address"))
        flow_available = pinned_pair is not None and pin_status == "MATCHED"
        m5 = ((pinned_pair or {}).get("txns") or {}).get("m5") or {}
        buys_5m = int(m5.get("buys") or 0) if flow_available else None
        sells_5m = int(m5.get("sells") or 0) if flow_available else None

        val_req_dt = utc_now()
        curr_sol, price_source = await resolve_position_sol_value(
            pos,
            est_sol_per_token=prices_sol.get(mint),
            jupiter=jupiter,
            http_client=http_client,
            config=config,
        )
        val_done_dt = utc_now()
        if price_source in ("jupiter_price_v3", "jupiter_swap_v2_quote"):
            pos["last_valued_at"] = val_done_dt.isoformat()
            valuation_age_s: Optional[float] = round(max(0.0, (val_done_dt - val_req_dt).total_seconds()), 3)
        elif pos.get("last_valued_at"):
            try:
                lv_dt = datetime.fromisoformat(str(pos["last_valued_at"]))
                if lv_dt.tzinfo is None:
                    lv_dt = lv_dt.replace(tzinfo=timezone.utc)
                valuation_age_s = round(max(0.0, (val_done_dt - lv_dt).total_seconds()), 3)
            except Exception:
                valuation_age_s = None
        else:
            valuation_age_s = None

        # Case A: Open position (token_amount > 0)
        if int(pos.get("token_amount") or 0) > 0:
            basis = active_cost_basis_sol(pos)
            gross_pnl_pct_live = round(((curr_sol - basis) / basis) * 100.0, 4) if basis > 0 else None
            if curr_price_usd is not None and curr_price_usd > 0:
                evaluate_price_alerts(
                    db=db,
                    prices_by_mint={mint: curr_price_usd},
                    pnl_pct_by_mint={mint: gross_pnl_pct_live} if gross_pnl_pct_live is not None else None,
                    now_dt=now_dt,
                )

            # 0. Explicitly user-authorized persisted position protection plan (deterministic, paper-only)
            user_plan = get_position_protection(db, mint=mint, position_opened_at=pos.get("opened_at"))
            if user_plan is not None and str(user_plan.get("authorized_by") or "").upper() == "USER":
                trig = evaluate_user_protection_plan(
                    db=db,
                    pos=pos,
                    plan=user_plan,
                    current_sol=curr_sol,
                    current_price_usd=curr_price_usd,
                    current_liquidity_usd=liq_usd,
                    valuation_age_s=valuation_age_s,
                    price_source=price_source,
                    config=config,
                    now_dt=now_dt,
                    monitor_tick_id=tick_id,
                )
                if trig is not None:
                    from chibi.engine.executor import execute_pending_order

                    exec_res = await execute_pending_order(
                        trig.order,
                        config=config,
                        db=db,
                        ledger=ledger,
                        http_client=http_client,
                        jupiter=jupiter,
                        safety_gate=safety_gate,
                    )
                    st_after = db.get_state(now=now_dt)
                    pos_after = next(
                        (
                            p
                            for p in (st_after.get("chart_positions") or [])
                            if p.get("mint") == mint and p.get("opened_at") == pos.get("opened_at")
                        ),
                        None,
                    )
                    rem_after = int(pos_after.get("token_amount") or 0) if pos_after is not None else 0
                    finalize_protection_execution(
                        db,
                        plan=user_plan,
                        trigger=trig,
                        exec_result=exec_res,
                        remaining_tokens_after=rem_after,
                        now_dt=now_dt,
                    )
                    if pos_after is not None and rem_after > 0:
                        surviving_positions.append(pos_after)
                    continue
                if config.MANUAL_ONLY_EXECUTION_AUTHORITY:
                    surviving_positions.append(pos)
                    continue

            if config.MANUAL_ONLY_EXECUTION_AUTHORITY:
                # In manual-only authority mode, never execute strategy-imposed or AI-generated exits
                if curr_price_usd is not None and curr_price_usd > 0:
                    pos["current_price_usd"] = curr_price_usd
                pos["current_sol_value"] = round(curr_sol, 6)
                pos["peak_sol_value"] = round(max(float(pos.get("peak_sol_value") or 0.0), curr_sol), 6)
                if gross_pnl_pct_live is not None:
                    pos["mfe_pct"] = round(max(float(pos.get("mfe_pct") or 0.0), gross_pnl_pct_live), 2)
                    pos["mae_pct"] = round(min(float(pos.get("mae_pct") or 0.0), gross_pnl_pct_live), 2)
                surviving_positions.append(pos)
                continue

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
                current_price_usd=curr_price_usd,
                price_source=price_source,
                monitor_tick_id=tick_id,
            )
            surviving_positions.append(pos)

            basis = active_cost_basis_sol(pos)
            gross_pnl_pct = round(((curr_sol - basis) / basis) * 100.0, 4) if basis > 0 else None
            net_info = compute_net_lifecycle_pnl(
                pos,
                current_sol=curr_sol,
                est_close_fee_sol=config.PAPER_TX_FEE_SOL if config.EXECUTION_MODE == "paper" else 0.0,
            )
            est_net_pnl_pct = round(net_info[1] * 100.0, 4) if net_info is not None else None
            eff_sl = config.HARD_STOP_LOSS_PCT
            if pos.get("effective_hard_stop_pct") is not None:
                eff_sl = min(eff_sl, float(pos["effective_hard_stop_pct"]))
            trail_pb_pct = (
                config.RUNNER_TRAIL_PULLBACK_PCT
                if pos.get("partial_tp_taken")
                else (config.TRAIL_PULLBACK_PCT * 100.0)
            )
            breach_observed_at = ex.order.breach_observed_at if ex is not None else None
            tick_rows.append(
                {
                    "tick_id": tick_id,
                    "scheduled_at": scheduled_at,
                    "started_at": started_at,
                    "completed_at": None,  # filled after loop
                    "inter_tick_interval_s": inter_tick_interval_s,
                    "scheduling_drift_s": scheduling_drift_s,
                    "mint": mint,
                    "symbol": pos.get("symbol", ""),
                    "opened_at": pos.get("opened_at"),
                    "valuation_source": price_source,
                    "valuation_age_s": valuation_age_s,
                    "observed_sol_value": round(curr_sol, 6),
                    "gross_pnl_pct": gross_pnl_pct,
                    "est_net_pnl_pct": est_net_pnl_pct,
                    "mfe_pct": pos.get("mfe_pct"),
                    "mae_pct": pos.get("mae_pct"),
                    "effective_sl_pct": round(eff_sl * 100.0, 2),
                    "trail_armed": bool(pos.get("trail_armed", False)),
                    "trail_pullback_pct": round(trail_pb_pct, 2),
                    "breakeven_armed": bool(pos.get("breakeven_armed", False)),
                    "exit_triggered": ex is not None or bool(pos.get("pending_exit_reason")),
                    "exit_reason": ex.order.reason if ex is not None else pos.get("pending_exit_reason"),
                    "threshold_breached": ex is not None,
                    "breach_observed_at": breach_observed_at,
                }
            )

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
                            monitor_sol_value=round(curr_sol, 6),
                            price_source=price_source,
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
                        "price_source": price_source,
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
                    due_ai_contexts.append((idx, pos, ctx, int(pos.get("ownership_version") or 0)))
            continue

        # Case B: WATCHING_REENTRY (token_amount == 0, watch_started_at set)
        if pos.get("watch_started_at") and not config.MANUAL_ONLY_EXECUTION_AUTHORITY:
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

    # 4. Run batched AI position assessments ONLY if no higher-priority deterministic exit already queued.
    # When defer_ai_assessment=True (isolated 5s monitor loop), return due_ai_contexts so Gemini
    # inference runs in a non-blocking single-flight task without delaying deterministic protection.
    deferred_contexts: list[tuple[int, dict[str, Any], dict[str, Any], int]] = []
    if due_ai_contexts and not exit_candidates and config.is_ai_position_manager_active():
        if defer_ai:
            deferred_contexts = list(due_ai_contexts)
        else:
            ai_exits, ai_mutated = await apply_ai_position_assessments(
                due_ai_contexts,
                config=config,
                db=db,
                ledger=ledger,
                decision_client=decision_client,
                now_dt=now_dt,
            )
            exit_candidates.extend(ai_exits)
            for i, p in enumerate(surviving_positions):
                k = f"{p.get('mint')}:{p.get('opened_at', '')}"
                if k in ai_mutated:
                    surviving_positions[i] = ai_mutated[k]

    if tick_rows:
        completed_iso = utc_now().isoformat()
        for tr in tick_rows:
            tr["completed_at"] = completed_iso
        db.log_monitor_ticks_batch(tick_rows, max_rows=5000)

    new_focus = (
        FocusState.IN_POSITION.value
        if any(int(p.get("token_amount") or 0) > 0 for p in surviving_positions)
        else (
            FocusState.WATCHING_REENTRY.value
            if any(p.get("watch_started_at") for p in surviving_positions)
            else FocusState.SCANNING.value
        )
    )
    updated_state = ledger.update_lane_positions_only(
        lane="chart_slot",
        positions=surviving_positions,
        focus_state=new_focus,
        monitored_keys=monitored_keys,
    )

    chosen_order: Optional[PendingOrder] = None
    if exit_candidates:
        exit_candidates.sort(key=lambda t: (t[0], t[1]))
        chosen_order = exit_candidates[0][2]
        if chosen_order.queued_at is None:
            chosen_order.queued_at = utc_now().isoformat()
    elif reentry_order is not None:
        chosen_order = reentry_order
        if chosen_order.queued_at is None:
            chosen_order.queued_at = utc_now().isoformat()

    return {
        "focus_state": updated_state["focus_state"],
        "chart_positions": updated_state["chart_positions"],
        "pending_order": chosen_order.model_dump() if chosen_order else None,
        "due_ai_contexts": deferred_contexts,
    }
