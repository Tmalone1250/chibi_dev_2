"""6-layer WHALE_SCALP Exit Engine."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder
from chibi.strategies.chart_exits import active_cost_basis_sol


def evaluate_whale_exit(
    pos: dict[str, Any],
    *,
    current_sol: float,
    config: AgentConfig,
    now_dt: Optional[datetime] = None,
) -> Optional[PendingOrder]:
    """Evaluate 6-layer Whale exit rules and mutate position tracking fields in place."""
    now = now_dt or datetime.now(timezone.utc)
    token_amount = int(pos.get("token_amount") or 0)
    if token_amount <= 0:
        return None

    basis = active_cost_basis_sol(pos)
    if basis <= 0:
        return None

    pos["current_sol_value"] = round(current_sol, 6)
    peak_sol = max(float(pos.get("peak_sol_value") or 0.0), current_sol)
    pos["peak_sol_value"] = round(peak_sol, 6)

    pnl_pct = ((current_sol - basis) / basis) * 100.0
    peak_pnl_pct = ((peak_sol - basis) / basis) * 100.0
    pos["mfe_pct"] = round(max(float(pos.get("mfe_pct") or 0.0), pnl_pct), 2)
    pos["mae_pct"] = round(min(float(pos.get("mae_pct") or 0.0), pnl_pct), 2)

    if peak_pnl_pct >= config.WHALE_BREAKEVEN_ARM_PCT or pos.get("partial_tp_taken"):
        pos["breakeven_armed"] = True
    if peak_pnl_pct >= config.WHALE_TRAIL_ARM_PCT or pos.get("partial_tp_taken"):
        pos["trail_armed"] = True

    def _order(
        side: Literal["SELL", "PARTIAL_SELL"],
        amount: int,
        reason: str,
        apply_cooldown: bool = True,
    ) -> PendingOrder:
        return PendingOrder(
            lane="whale_slot",
            side=side,
            mint=pos["mint"],
            symbol=pos.get("symbol", ""),
            pair_address=pos.get("pair_address"),
            dex_id=pos.get("dex_id"),
            amount_atomic=amount,
            token_decimals=int(pos.get("token_decimals") or 6),
            strategy="WHALE_SCALP",
            reason=reason,
            target_state=FocusState.IN_POSITION.value if side == "PARTIAL_SELL" else FocusState.SCANNING.value,
            apply_cooldown=apply_cooldown,
            triggering_wallets=list(pos.get("triggering_wallets") or []),
            opened_at=pos.get("opened_at"),
            entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
        )

    # Layer 1: Whale Shadow Exit
    if pos.get("whale_shadow_exit_flag"):
        return _order("SELL", token_amount, "WHALE_SHADOW_EXIT")

    # Layer 2: Unconditional Hard Stop (-10%)
    if pnl_pct <= config.WHALE_HARD_STOP_PCT:
        return _order("SELL", token_amount, f"WHALE_HARD_STOP ({pnl_pct:+.1f}%)")

    # Layer 3: Partial TP (+15% -> sell 50%)
    if not pos.get("partial_tp_taken") and token_amount >= 2 and pnl_pct >= config.WHALE_PARTIAL_TP_TRIGGER_PCT:
        sell_amt = max(1, int(token_amount * config.WHALE_PARTIAL_TP_SELL_FRACTION))
        return _order("PARTIAL_SELL", sell_amt, f"WHALE_PARTIAL_TP_50PCT (+{pnl_pct:.1f}%)", apply_cooldown=False)

    # Layer 4: Peak Drawdown Trail (runner -10%, tight -2.5% >=+12%, normal -3.5% >=+8%)
    if (pos.get("trail_armed") or pos.get("partial_tp_taken")) and peak_sol > 0:
        pullback_pct = ((peak_sol - current_sol) / peak_sol) * 100.0
        if pos.get("partial_tp_taken"):
            trigger_drop = config.WHALE_RUNNER_TRAIL_PULLBACK_PCT
        elif peak_pnl_pct >= config.WHALE_TIGHT_TRAIL_ARM_PCT:
            trigger_drop = config.WHALE_TIGHT_TRAIL_DROP_PCT
        else:
            trigger_drop = config.WHALE_TRAIL_DROP_PCT
        if pullback_pct >= trigger_drop:
            return _order("SELL", token_amount, f"WHALE_PEAK_TRAIL (-{pullback_pct:.1f}%)")

    # Layer 5: Breakeven Shield (+1% pre-partial, +2% post-partial)
    if pos.get("breakeven_armed"):
        floor_pct = (
            max(config.WHALE_BREAKEVEN_FLOOR_PCT, config.BREAKEVEN_FLOOR_PCT * 100.0)
            if pos.get("partial_tp_taken")
            else config.WHALE_BREAKEVEN_FLOOR_PCT
        )
        if pnl_pct <= floor_pct:
            return _order("SELL", token_amount, f"WHALE_BREAKEVEN_SHIELD ({pnl_pct:+.1f}%)")

    # Layer 6: Time Stop (pre-partial only: >= 300s and < +4%)
    if not pos.get("partial_tp_taken"):
        try:
            opened_dt = datetime.fromisoformat(pos["opened_at"])
            if opened_dt.tzinfo is None:
                opened_dt = opened_dt.replace(tzinfo=timezone.utc)
            held_sec = max(0.0, (now - opened_dt).total_seconds())
            if held_sec >= config.WHALE_TIME_STOP_SECONDS and pnl_pct < config.WHALE_TIME_STOP_MIN_PNL_PCT:
                return _order("SELL", token_amount, f"WHALE_TIME_STOP ({int(held_sec)}s, {pnl_pct:+.1f}%)")
        except Exception:
            pass

    return None
