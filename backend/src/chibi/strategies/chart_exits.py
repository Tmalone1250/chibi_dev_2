"""5-layer Chart Exit Engine with strict priority and net-lifecycle fee accounting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder


@dataclass
class ExitDecision:
    priority: int
    order: PendingOrder


def active_cost_basis_sol(pos: dict[str, Any]) -> float:
    e_sol = float(pos.get("entry_sol") or 0.0)
    rem = float(pos.get("remaining_cost_basis_sol") or e_sol)
    if pos.get("partial_tp_taken") and rem > 0:
        return rem
    return e_sol


def compute_net_lifecycle_pnl(
    pos: dict[str, Any],
    *,
    current_sol: float,
    est_close_fee_sol: float,
) -> Optional[tuple[float, float]]:
    """Return (net_now_sol, net_now_pct) when fee accounting is PAPER_ASSUMED; else None."""
    if pos.get("fee_accounting_status") != "PAPER_ASSUMED":
        return None
    entry_fee = pos.get("entry_fee_sol")
    if entry_fee is None:
        return None
    init_sol = float(pos.get("initial_entry_sol") or pos.get("entry_sol") or 0.0)
    if init_sol <= 0:
        return None
    rem_basis = active_cost_basis_sol(pos)
    realized_partial = float(pos.get("realized_partial_pnl_sol") or 0.0)
    net_now_sol = realized_partial + (current_sol - rem_basis - est_close_fee_sol) - float(entry_fee)
    return net_now_sol, (net_now_sol / init_sol)


def evaluate_chart_exit(
    pos: dict[str, Any],
    *,
    current_sol: float,
    current_liquidity_usd: Optional[float],
    buys_5m: Optional[int],
    sells_5m: Optional[int],
    flow_available: bool,
    config: AgentConfig,
    now_dt: Optional[datetime] = None,
    current_price_usd: Optional[float] = None,
    price_source: Optional[str] = None,
    monitor_tick_id: Optional[str] = None,
    breach_observed_at: Optional[str] = None,
) -> Optional[ExitDecision]:
    """Evaluate 5-layer Chart Exit Engine and mutate position tracking fields in place."""
    now = now_dt or datetime.now(timezone.utc)
    now_ts = now.timestamp()
    token_amount = int(pos.get("token_amount") or 0)
    if token_amount <= 0:
        return None

    basis = active_cost_basis_sol(pos)
    if basis <= 0:
        return None

    is_operator_managed = str(pos.get("management_ownership") or "AI_MANAGED").upper() == "OPERATOR_MANAGED"

    pos["current_sol_value"] = round(current_sol, 6)
    if current_price_usd is not None and current_price_usd > 0:
        pos["current_price_usd"] = current_price_usd
    prev_peak = float(pos.get("peak_sol_value") or 0.0)
    peak_sol = max(prev_peak, current_sol)
    pos["peak_sol_value"] = round(peak_sol, 6)

    pnl_frac = (current_sol - basis) / basis
    pnl_pct = pnl_frac * 100.0
    peak_pnl_frac = (peak_sol - basis) / basis
    pos["mfe_pct"] = round(max(float(pos.get("mfe_pct") or 0.0), pnl_pct), 2)
    pos["mae_pct"] = round(min(float(pos.get("mae_pct") or 0.0), pnl_pct), 2)

    if current_liquidity_usd is not None:
        pos["last_liquidity_usd"] = round(current_liquidity_usd, 2)
    if buys_5m is not None and sells_5m is not None and (buys_5m + sells_5m) > 0:
        tot = buys_5m + sells_5m
        pos["last_5m_buy_ratio"] = round(buys_5m / tot, 4)
        pos["last_5m_sell_ratio"] = round(sells_5m / tot, 4)

    # Arm trail & breakeven automatically ONLY for AI_MANAGED positions
    if not is_operator_managed:
        if peak_pnl_frac >= config.TRAIL_ARM_PCT or pos.get("partial_tp_taken"):
            pos["trail_armed"] = True

    net_info = compute_net_lifecycle_pnl(
        pos,
        current_sol=current_sol,
        est_close_fee_sol=config.PAPER_TX_FEE_SOL if config.EXECUTION_MODE == "paper" else 0.0,
    )
    if not is_operator_managed and net_info is not None:
        net_peak = compute_net_lifecycle_pnl(
            pos,
            current_sol=peak_sol,
            est_close_fee_sol=config.PAPER_TX_FEE_SOL if config.EXECUTION_MODE == "paper" else 0.0,
        )
        if net_peak is not None and net_peak[1] >= config.BREAKEVEN_ARM_PCT:
            pos["breakeven_armed"] = True

    def _make_order(
        side: Literal["SELL", "PARTIAL_SELL"],
        amount: int,
        reason: str,
        target_state: str = FocusState.SCANNING.value,
        apply_cooldown: bool = True,
        exit_origin: Literal["AI", "MANUAL", "PROTECTIVE"] = "PROTECTIVE",
    ) -> PendingOrder:
        return PendingOrder(
            lane="chart_slot",
            side=side,
            mint=pos["mint"],
            symbol=pos.get("symbol", ""),
            pair_address=pos.get("pair_address"),
            dex_id=pos.get("dex_id"),
            amount_atomic=amount,
            token_decimals=int(pos.get("token_decimals") or 6),
            strategy=str(pos.get("strategy") or "SCALPER"),
            reason=reason,
            entry_origin=str(pos.get("entry_origin") or "AI").upper(),  # type: ignore[arg-type]
            exit_origin=exit_origin,
            target_state=target_state,
            apply_cooldown=apply_cooldown,
            opened_at=pos.get("opened_at"),
            entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
            monitor_tick_id=monitor_tick_id,
            monitor_sol_value=round(current_sol, 6),
            price_source=price_source,
            breach_observed_at=breach_observed_at or now.isoformat(),
            decision_at=now.isoformat(),
        )

    # Priority 0: HARD_STOP_LOSS (unconditional regardless of ownership; never loosens past config floor)
    eff_sl_pct = config.HARD_STOP_LOSS_PCT
    raw_eff_sl = pos.get("effective_hard_stop_pct")
    if raw_eff_sl is not None:
        try:
            eff_sl_pct = min(eff_sl_pct, max(0.01, float(raw_eff_sl)))
        except (TypeError, ValueError):
            pass
    if pnl_frac <= -eff_sl_pct:
        return ExitDecision(
            priority=0,
            order=_make_order("SELL", token_amount, f"HARD_STOP_LOSS ({pnl_pct:+.1f}%)"),
        )

    # Priority 0b: Explicit Stop-Loss USD price trigger (honored for both AI & OPERATOR managed)
    sl_px = pos.get("stop_loss_price_usd")
    if sl_px is not None and current_price_usd is not None and current_price_usd > 0:
        try:
            if current_price_usd <= float(sl_px):
                return ExitDecision(
                    priority=0,
                    order=_make_order("SELL", token_amount, f"STOP_LOSS_PRICE (${current_price_usd:.6f} <= ${float(sl_px):.6f})"),
                )
        except (TypeError, ValueError):
            pass

    # Priority 1: EXODUS (liquidity drop OR confirmed sell flow — mandatory regardless of ownership)
    entry_liq = float(pos.get("entry_liquidity_usd") or 0.0)
    if entry_liq > 0 and current_liquidity_usd is not None and current_liquidity_usd > 0:
        liq_drop = (entry_liq - current_liquidity_usd) / entry_liq
        if liq_drop >= config.EXODUS_LIQ_DROP_PCT:
            return ExitDecision(
                priority=1,
                order=_make_order("SELL", token_amount, f"EXODUS_LIQ_DROP (-{liq_drop * 100:.1f}%)"),
            )

    if flow_available and buys_5m is not None and sells_5m is not None:
        held_sec = 0.0
        try:
            opened_dt = datetime.fromisoformat(pos["opened_at"])
            if opened_dt.tzinfo is None:
                opened_dt = opened_dt.replace(tzinfo=timezone.utc)
            held_sec = max(0.0, (now - opened_dt).total_seconds())
        except Exception:
            pass
        tot_5m = buys_5m + sells_5m
        sell_ratio = (sells_5m / tot_5m) if tot_5m > 0 else 0.0
        if (
            held_sec >= config.EXODUS_FLOW_WARMUP_SECONDS
            and tot_5m >= config.MIN_EXODUS_TXNS_5M
            and sell_ratio >= config.EXODUS_SELL_RATIO
        ):
            last_tick = pos.get("exodus_last_tick_ts")
            if last_tick is None or (now_ts - float(last_tick)) >= config.MONITOR_POLL_SECONDS:
                pos["exodus_confirm_ticks"] = int(pos.get("exodus_confirm_ticks") or 0) + 1
                pos["exodus_last_tick_ts"] = now_ts
            if int(pos.get("exodus_confirm_ticks") or 0) >= config.EXODUS_CONFIRMATION_TICKS:
                return ExitDecision(
                    priority=1,
                    order=_make_order("SELL", token_amount, f"EXODUS_SELL_FLOW ({sell_ratio:.0%})"),
                )
        else:
            pos["exodus_confirm_ticks"] = 0
            pos["exodus_last_tick_ts"] = None

    # Priority 2a: Explicit operator/configured Take-Profit price or % (honored regardless of ownership)
    tp_px = pos.get("take_profit_price_usd")
    if tp_px is not None and current_price_usd is not None and current_price_usd > 0:
        try:
            if current_price_usd >= float(tp_px):
                return ExitDecision(
                    priority=2,
                    order=_make_order("SELL", token_amount, f"TAKE_PROFIT_PRICE (${current_price_usd:.6f} >= ${float(tp_px):.6f})"),
                )
        except (TypeError, ValueError):
            pass

    tp_pct = pos.get("take_profit_pct")
    if tp_pct is not None and float(tp_pct) > 0 and pnl_frac >= float(tp_pct):
        return ExitDecision(
            priority=2,
            order=_make_order("SELL", token_amount, f"TAKE_PROFIT_PCT (+{pnl_pct:.1f}%)"),
        )

    # Priority 2b: Optional AI automatic PARTIAL_TP (+15% -> sell 50%) — skipped on OPERATOR_MANAGED
    if not is_operator_managed and not pos.get("partial_tp_taken") and token_amount >= 2 and pnl_pct >= config.PARTIAL_TP_TRIGGER_PCT:
        sell_amt = max(1, int(token_amount * config.PARTIAL_TP_SELL_FRACTION))
        return ExitDecision(
            priority=2,
            order=_make_order(
                "PARTIAL_SELL",
                sell_amt,
                f"PARTIAL_TP_50PCT (+{pnl_pct:.1f}%)",
                target_state=FocusState.IN_POSITION.value,
                apply_cooldown=False,
            ),
        )

    # Priority 3: TRAILING_TP (operator explicit trailing_stop_pct OR AI_MANAGED trail_armed)
    custom_trail = pos.get("trailing_stop_pct")
    if custom_trail is not None and float(custom_trail) > 0 and peak_sol > 0:
        pullback_frac = (peak_sol - current_sol) / peak_sol
        if pullback_frac >= float(custom_trail):
            return ExitDecision(
                priority=3,
                order=_make_order("SELL", token_amount, f"OPERATOR_TRAILING_STOP (-{pullback_frac * 100:.1f}% from peak)"),
            )
    elif not is_operator_managed and pos.get("trail_armed") and peak_sol > 0:
        pullback_frac = (peak_sol - current_sol) / peak_sol
        active_pb = (
            config.RUNNER_TRAIL_PULLBACK_PCT / 100.0
            if pos.get("partial_tp_taken")
            else config.TRAIL_PULLBACK_PCT
        )
        if pullback_frac >= active_pb:
            can_reenter = (
                "LEG2_ENTRY" in config.enabled_chart_strategies()
                and int(pos.get("reentry_count") or 0) < config.MAX_REENTRIES_PER_MINT
            )
            return ExitDecision(
                priority=3,
                order=_make_order(
                    "SELL",
                    token_amount,
                    f"TRAILING_TP (-{pullback_frac * 100:.1f}% from peak)",
                    target_state=FocusState.WATCHING_REENTRY.value if can_reenter else FocusState.SCANNING.value,
                    apply_cooldown=not can_reenter,
                ),
            )

    # Priority 4: BREAKEVEN_SHIELD (suppressed if fees unknown / live mode)
    if pos.get("breakeven_armed") and net_info is not None:
        if net_info[1] <= config.BREAKEVEN_FLOOR_PCT:
            return ExitDecision(
                priority=4,
                order=_make_order(
                    "SELL",
                    token_amount,
                    f"BREAKEVEN_SHIELD ({net_info[1] * 100:+.1f}% net)",
                ),
            )

    return None
