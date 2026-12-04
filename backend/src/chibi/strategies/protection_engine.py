"""Deterministic evaluator for explicitly user-authorized position protection plans & price alerts.

Explicit Percentage Semantics:
- PnL thresholds (stop_loss.pnl_pct, breakeven.activation_pnl_pct, breakeven.protected_net_return_pct,
  trailing_take_profit.activation_pnl_pct, take_profit_targets with trigger_mode='PNL_PCT'):
  measured in percentage points of position return (gross or net lifecycle PnL %).
- Trailing pullbacks (trailing_take_profit.pullback_from_peak_price_pct,
  trailing_stop_loss.pullback_from_peak_price_pct):
  measured as percentage pullback relative to the persisted peak token USD price:
  pullback_pct = ((peak_price_usd - current_price_usd) / peak_price_usd) * 100.0.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder
from chibi.storage.database import AgentDatabase
from chibi.storage.protection_repo import (
    list_price_alerts,
    save_protection_runtime_state,
    update_price_alert_status,
)
from chibi.strategies.chart_exits import active_cost_basis_sol, compute_net_lifecycle_pnl

_INVALID_PRICE_SOURCES: frozenset[str] = frozenset({"", "unavailable", "fabricated", "stale", "replay"})


@dataclass
class ProtectionTriggerResult:
    protection_id: str
    config_version: int
    rule_key: str
    target_id: Optional[str]
    priority: int
    order: PendingOrder
    superseded_rules: list[str] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)


def _utc_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()


def _append_warning(
    warnings: list[dict[str, Any]],
    code: str,
    detail: str,
    now_iso: str,
) -> None:
    if warnings and warnings[-1].get("code") == code and warnings[-1].get("detail") == detail:
        return
    warnings.append({"code": code, "detail": detail, "at": now_iso})
    if len(warnings) > 25:
        del warnings[:-25]


def evaluate_user_protection_plan(
    *,
    db: AgentDatabase,
    pos: dict[str, Any],
    plan: dict[str, Any],
    current_sol: float,
    current_price_usd: Optional[float],
    current_liquidity_usd: Optional[float],
    valuation_age_s: Optional[float],
    price_source: Optional[str],
    config: AgentConfig,
    is_historical_replay: bool = False,
    now_dt: Optional[datetime] = None,
    monitor_tick_id: Optional[str] = None,
) -> Optional[ProtectionTriggerResult]:
    """Deterministically evaluate a single persisted USER-authorized protection plan.

    Never initiates a BUY, never modifies user thresholds, and rejects stale/fabricated/replay data.
    """
    now = now_dt or datetime.now(timezone.utc)
    now_iso = _utc_iso(now)

    # Strict authorization scope check
    if str(plan.get("authorized_by") or "").upper() != "USER":
        return None
    if str(plan.get("status") or "").upper() in ("DISABLED", "CANCELED", "FILLED"):
        return None

    remaining_tokens = int(pos.get("token_amount") or 0)
    if remaining_tokens <= 0:
        return None

    cfg = plan.get("config") or {}
    state = plan.get("state") or {}
    warnings = list(plan.get("warnings") or [])
    prev_peak_px = plan.get("peak_price_usd")
    prev_peak_sol = plan.get("peak_sol_value")
    prev_peak_net = plan.get("peak_net_pnl_pct")

    # 1. Freshness, validity & anti-replay guards (Req 14)
    src_norm = str(price_source or "").strip().lower()
    if is_historical_replay:
        _append_warning(warnings, "HISTORICAL_REPLAY_BLOCKED", "Historical replay data cannot trigger protection orders.", now_iso)
        save_protection_runtime_state(
            db,
            protection_id=plan["protection_id"],
            status=plan["status"],
            remaining_quantity_atomic=remaining_tokens,
            peak_price_usd=prev_peak_px,
            peak_sol_value=prev_peak_sol,
            peak_net_pnl_pct=prev_peak_net,
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    if (
        src_norm in _INVALID_PRICE_SOURCES
        or current_price_usd is None
        or not math.isfinite(current_price_usd)
        or current_price_usd <= 0.0
        or not math.isfinite(current_sol)
        or current_sol <= 0.0
    ):
        _append_warning(
            warnings,
            "UNAVAILABLE_MARKET_DATA",
            f"Valid live price unavailable (source={price_source or 'missing'}).",
            now_iso,
        )
        save_protection_runtime_state(
            db,
            protection_id=plan["protection_id"],
            status=plan["status"],
            remaining_quantity_atomic=remaining_tokens,
            peak_price_usd=prev_peak_px,
            peak_sol_value=prev_peak_sol,
            peak_net_pnl_pct=prev_peak_net,
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    if valuation_age_s is not None and float(valuation_age_s) > float(config.PROTECTION_MAX_MARKET_DATA_AGE_SECONDS):
        _append_warning(
            warnings,
            "STALE_MARKET_DATA",
            f"Market valuation age {float(valuation_age_s):.1f}s exceeds {config.PROTECTION_MAX_MARKET_DATA_AGE_SECONDS:.0f}s limit.",
            now_iso,
        )
        save_protection_runtime_state(
            db,
            protection_id=plan["protection_id"],
            status=plan["status"],
            remaining_quantity_atomic=remaining_tokens,
            peak_price_usd=prev_peak_px,
            peak_sol_value=prev_peak_sol,
            peak_net_pnl_pct=prev_peak_net,
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    # 2. Operational risk warnings (Req 15)
    if current_liquidity_usd is not None and current_liquidity_usd < float(config.PROTECTION_LOW_LIQUIDITY_WARN_USD):
        _append_warning(
            warnings,
            "LOW_LIQUIDITY",
            f"Observed pool liquidity ${current_liquidity_usd:,.0f} is below ${config.PROTECTION_LOW_LIQUIDITY_WARN_USD:,.0f} warning floor.",
            now_iso,
        )
    prev_px = pos.get("current_price_usd")
    if prev_px and float(prev_px) > 0:
        gap_pct = abs((current_price_usd - float(prev_px)) / float(prev_px)) * 100.0
        if gap_pct >= float(config.PROTECTION_PRICE_GAP_WARN_PCT):
            _append_warning(
                warnings,
                "PRICE_GAP_DETECTED",
                f"Single-tick price move of {gap_pct:.1f}% detected; execution slippage may differ from trigger.",
                now_iso,
            )

    # 3. Valuation & HWM updates
    basis = active_cost_basis_sol(pos)
    if basis <= 0:
        return None
    gross_pnl_pct = ((current_sol - basis) / basis) * 100.0
    est_exit_fee = config.PAPER_TX_FEE_SOL if config.EXECUTION_MODE == "paper" else 0.0
    net_info = compute_net_lifecycle_pnl(pos, current_sol=current_sol, est_close_fee_sol=est_exit_fee)
    net_pnl_pct = (net_info[1] * 100.0) if net_info is not None else gross_pnl_pct

    peak_px = max(float(prev_peak_px or 0.0), float(current_price_usd))
    peak_sol = max(float(prev_peak_sol or 0.0), float(current_sol))
    peak_net = max(float(prev_peak_net) if prev_peak_net is not None else net_pnl_pct, net_pnl_pct)

    # Sync position HWM fields for display consistency
    pos["current_sol_value"] = round(current_sol, 6)
    pos["current_price_usd"] = float(current_price_usd)
    pos["peak_sol_value"] = round(max(float(pos.get("peak_sol_value") or 0.0), peak_sol), 6)
    pos["mfe_pct"] = round(max(float(pos.get("mfe_pct") or 0.0), gross_pnl_pct), 2)
    pos["mae_pct"] = round(min(float(pos.get("mae_pct") or 0.0), gross_pnl_pct), 2)

    def _build_exit_order(
        *,
        side: Literal["SELL", "PARTIAL_SELL"],
        qty_atomic: int,
        reason: str,
    ) -> PendingOrder:
        clamped = max(1, min(remaining_tokens, int(qty_atomic)))
        actual_side: Literal["SELL", "PARTIAL_SELL"] = "SELL" if clamped >= remaining_tokens else side
        return PendingOrder(
            lane=str(pos.get("slot") or "chart_slot"),  # type: ignore[arg-type]
            side=actual_side,
            mint=pos["mint"],
            symbol=str(pos.get("symbol") or plan.get("symbol") or ""),
            pair_address=pos.get("pair_address"),
            dex_id=pos.get("dex_id"),
            amount_atomic=clamped,
            token_decimals=int(pos.get("token_decimals") or 6),
            strategy=str(pos.get("strategy") or "MANUAL_MARKET"),
            reason=reason,
            rationale=f"User-authorized protection v{plan['config_version']}: {reason}",
            entry_origin=str(pos.get("entry_origin") or "MANUAL").upper(),  # type: ignore[arg-type]
            exit_origin="PROTECTIVE",
            authorization_origin="USER_CONDITIONAL_PROTECTION",
            authorized_protection_id=plan["protection_id"],
            authorized_config_version=int(plan["config_version"]),
            management_ownership="OPERATOR_MANAGED",
            target_state=FocusState.SCANNING.value if actual_side == "SELL" else FocusState.IN_POSITION.value,
            apply_cooldown=False,
            opened_at=pos.get("opened_at"),
            entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
            monitor_tick_id=monitor_tick_id,
            monitor_sol_value=round(current_sol, 6),
            price_source=price_source,
            breach_observed_at=now_iso,
            decision_at=now_iso,
        )

    # Collect all triggered candidates for deterministic priority conflict resolution (Req 11)
    triggered_candidates: list[ProtectionTriggerResult] = []

    # Priority 0: Manual Stop Loss (PnL % or USD price)
    sl_cfg = cfg.get("stop_loss") or {}
    sl_st = state.setdefault("stop_loss", {"status": "DISABLED"})
    if sl_cfg.get("enabled") and sl_st.get("status") in ("ACTIVE", "ARMED", "PENDING", "FAILED"):
        sl_pnl = sl_cfg.get("pnl_pct")
        sl_px = sl_cfg.get("price_usd")
        hit_reason: Optional[str] = None
        if sl_pnl is not None and float(sl_pnl) > 0 and gross_pnl_pct <= -abs(float(sl_pnl)):
            hit_reason = f"USER_STOP_LOSS_PCT ({gross_pnl_pct:+.1f}% <= -{abs(float(sl_pnl)):.1f}%)"
        elif sl_px is not None and float(sl_px) > 0 and current_price_usd <= float(sl_px):
            hit_reason = f"USER_STOP_LOSS_PRICE (${current_price_usd:.6g} <= ${float(sl_px):.6g})"
        if hit_reason:
            triggered_candidates.append(
                ProtectionTriggerResult(
                    protection_id=plan["protection_id"],
                    config_version=int(plan["config_version"]),
                    rule_key="stop_loss",
                    target_id=None,
                    priority=0,
                    order=_build_exit_order(side="SELL", qty_atomic=remaining_tokens, reason=hit_reason),
                    warnings=warnings,
                )
            )

    # Priority 1: Trailing Stop Loss (percentage pullback from peak token USD price)
    tsl_cfg = cfg.get("trailing_stop_loss") or {}
    tsl_st = state.setdefault("trailing_stop_loss", {"status": "DISABLED", "armed": False, "peak_price_usd": None})
    if tsl_cfg.get("enabled") and tsl_st.get("status") in ("ACTIVE", "ARMED", "PENDING", "FAILED"):
        pb_limit = float(tsl_cfg.get("pullback_from_peak_price_pct") or 0.0)
        if pb_limit > 0:
            tsl_peak = max(float(tsl_st.get("peak_price_usd") or 0.0), float(current_price_usd))
            tsl_st["peak_price_usd"] = tsl_peak
            tsl_st["armed"] = True
            tsl_st["status"] = "ARMED"
            pullback_pct = ((tsl_peak - current_price_usd) / tsl_peak) * 100.0 if tsl_peak > 0 else 0.0
            if pullback_pct >= pb_limit:
                triggered_candidates.append(
                    ProtectionTriggerResult(
                        protection_id=plan["protection_id"],
                        config_version=int(plan["config_version"]),
                        rule_key="trailing_stop_loss",
                        target_id=None,
                        priority=1,
                        order=_build_exit_order(
                            side="SELL",
                            qty_atomic=remaining_tokens,
                            reason=f"USER_TRAILING_STOP_LOSS (-{pullback_pct:.1f}% from peak ${tsl_peak:.6g})",
                        ),
                        warnings=warnings,
                    )
                )

    # Priority 2: Break-Even Protection (net lifecycle PnL % after entry cost, partial exits, & est fees)
    be_cfg = cfg.get("breakeven") or {}
    be_st = state.setdefault("breakeven", {"status": "DISABLED", "armed": False})
    if be_cfg.get("enabled") and be_st.get("status") in ("PENDING", "ACTIVE", "ARMED", "FAILED"):
        act_pct = float(be_cfg.get("activation_pnl_pct") or 0.0)
        floor_pct = float(be_cfg.get("protected_net_return_pct") or 0.0)
        if not be_st.get("armed") and net_pnl_pct >= act_pct:
            be_st["armed"] = True
            be_st["armed_at"] = now_iso
            be_st["status"] = "ARMED"
            pos["breakeven_armed"] = True
        if be_st.get("armed") and net_pnl_pct <= floor_pct:
            triggered_candidates.append(
                ProtectionTriggerResult(
                    protection_id=plan["protection_id"],
                    config_version=int(plan["config_version"]),
                    rule_key="breakeven",
                    target_id=None,
                    priority=2,
                    order=_build_exit_order(
                        side="SELL",
                        qty_atomic=remaining_tokens,
                        reason=f"USER_BREAKEVEN_FLOOR (net {net_pnl_pct:+.1f}% <= {floor_pct:+.1f}%)",
                    ),
                    warnings=warnings,
                )
            )

    # Priority 3: Trailing Take Profit (arms at PnL %, triggers on % pullback from peak token USD price)
    ttp_cfg = cfg.get("trailing_take_profit") or {}
    ttp_st = state.setdefault("trailing_take_profit", {"status": "DISABLED", "armed": False, "peak_price_usd": None})
    if ttp_cfg.get("enabled") and ttp_st.get("status") in ("PENDING", "ACTIVE", "ARMED", "FAILED"):
        act_pnl = float(ttp_cfg.get("activation_pnl_pct") or 0.0)
        pb_limit = float(ttp_cfg.get("pullback_from_peak_price_pct") or 0.0)
        if not ttp_st.get("armed") and gross_pnl_pct >= act_pnl:
            ttp_st["armed"] = True
            ttp_st["armed_at"] = now_iso
            ttp_st["peak_price_usd"] = float(current_price_usd)
            ttp_st["status"] = "ARMED"
            pos["trail_armed"] = True
        if ttp_st.get("armed") and pb_limit > 0:
            ttp_peak = max(float(ttp_st.get("peak_price_usd") or 0.0), float(current_price_usd))
            ttp_st["peak_price_usd"] = ttp_peak
            pullback_pct = ((ttp_peak - current_price_usd) / ttp_peak) * 100.0 if ttp_peak > 0 else 0.0
            if pullback_pct >= pb_limit:
                triggered_candidates.append(
                    ProtectionTriggerResult(
                        protection_id=plan["protection_id"],
                        config_version=int(plan["config_version"]),
                        rule_key="trailing_take_profit",
                        target_id=None,
                        priority=3,
                        order=_build_exit_order(
                            side="SELL",
                            qty_atomic=remaining_tokens,
                            reason=f"USER_TRAILING_TP (-{pullback_pct:.1f}% from peak ${ttp_peak:.6g})",
                        ),
                        warnings=warnings,
                    )
                )

    # Priority 4: Multiple / Partial Take-Profit Targets
    targets = list(cfg.get("take_profit_targets") or [])
    t_states = state.setdefault("take_profit_targets", {})
    sorted_targets = sorted(
        targets,
        key=lambda t: float(t.get("trigger_value") or 0.0),
    )
    for idx, tgt in enumerate(sorted_targets):
        tid = str(tgt.get("target_id") or f"tp-{idx + 1}")
        if not tgt.get("enabled", True):
            continue
        tst = t_states.setdefault(tid, {"status": "ACTIVE", "filled_tokens": 0, "filled_at": None})
        if tst.get("status") not in ("ACTIVE", "PENDING", "FAILED"):
            continue
        mode = str(tgt.get("trigger_mode") or "PNL_PCT").upper()
        val = float(tgt.get("trigger_value") or 0.0)
        sell_pct = float(tgt.get("sell_pct_of_remaining") or 100.0)
        if val <= 0 or sell_pct <= 0:
            continue
        matched = False
        reason_str = ""
        if mode == "PNL_PCT" and gross_pnl_pct >= val:
            matched = True
            reason_str = f"USER_TP_TARGET[{tid}] (+{gross_pnl_pct:.1f}% >= +{val:.1f}%, sell {sell_pct:.0f}%)"
        elif mode == "PRICE_USD" and current_price_usd >= val:
            matched = True
            reason_str = f"USER_TP_TARGET[{tid}] (${current_price_usd:.6g} >= ${val:.6g}, sell {sell_pct:.0f}%)"
        if matched:
            qty = (
                remaining_tokens
                if sell_pct >= 99.9
                else max(1, min(remaining_tokens, int(remaining_tokens * (sell_pct / 100.0))))
            )
            side: Literal["SELL", "PARTIAL_SELL"] = "SELL" if qty >= remaining_tokens else "PARTIAL_SELL"
            triggered_candidates.append(
                ProtectionTriggerResult(
                    protection_id=plan["protection_id"],
                    config_version=int(plan["config_version"]),
                    rule_key="take_profit_target",
                    target_id=tid,
                    priority=4,
                    order=_build_exit_order(side=side, qty_atomic=qty, reason=reason_str),
                    warnings=warnings,
                )
            )
            break  # Only one TP target per tick; subsequent targets evaluate on updated remaining quantity

    # Determine overall non-triggered status
    any_armed = bool(
        (be_st.get("armed") and be_st.get("status") == "ARMED")
        or (ttp_st.get("armed") and ttp_st.get("status") == "ARMED")
        or (tsl_st.get("armed") and tsl_st.get("status") == "ARMED")
    )
    overall_status = "ARMED" if any_armed else plan["status"]

    if not triggered_candidates:
        save_protection_runtime_state(
            db,
            protection_id=plan["protection_id"],
            status=overall_status,
            remaining_quantity_atomic=remaining_tokens,
            peak_price_usd=peak_px,
            peak_sol_value=peak_sol,
            peak_net_pnl_pct=round(peak_net, 2),
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    # Deterministic conflict resolution: pick lowest priority number
    triggered_candidates.sort(key=lambda c: c.priority)
    winner = triggered_candidates[0]
    winner.superseded_rules = [
        f"{c.rule_key}:{c.target_id}" if c.target_id else c.rule_key
        for c in triggered_candidates[1:]
    ]

    # Mark winning rule TRIGGERED before execution
    if winner.rule_key == "take_profit_target" and winner.target_id:
        state["take_profit_targets"][winner.target_id]["status"] = "TRIGGERED"
    else:
        state[winner.rule_key]["status"] = "TRIGGERED"
        state[winner.rule_key]["triggered_at"] = now_iso

    save_protection_runtime_state(
        db,
        protection_id=plan["protection_id"],
        status="TRIGGERED",
        remaining_quantity_atomic=remaining_tokens,
        peak_price_usd=peak_px,
        peak_sol_value=peak_sol,
        peak_net_pnl_pct=round(peak_net, 2),
        state=state,
        warnings=warnings,
        now=now,
    )
    return winner


def finalize_protection_execution(
    db: AgentDatabase,
    *,
    plan: dict[str, Any],
    trigger: ProtectionTriggerResult,
    exec_result: dict[str, Any],
    remaining_tokens_after: int,
    now_dt: Optional[datetime] = None,
) -> None:
    """Persist post-execution FILLED / PARTIALLY_FILLED / FAILED / CANCELED state deterministically."""
    now = now_dt or datetime.now(timezone.utc)
    now_iso = _utc_iso(now)
    state = plan.get("state") or {}
    warnings = list(plan.get("warnings") or [])

    if exec_result.get("executed"):
        is_full = trigger.order.side == "SELL" or remaining_tokens_after <= 0
        if trigger.rule_key == "take_profit_target" and trigger.target_id:
            tst = state.setdefault("take_profit_targets", {}).setdefault(trigger.target_id, {})
            tst["status"] = "FILLED"
            tst["filled_tokens"] = int(tst.get("filled_tokens") or 0) + int(trigger.order.amount_atomic)
            tst["filled_at"] = now_iso
            tst["last_error"] = None
        else:
            rst = state.setdefault(trigger.rule_key, {})
            rst["status"] = "FILLED"
            rst["last_error"] = None

        if is_full:
            # Cancel all competing/remaining non-filled rules on full exit
            for k in ("stop_loss", "breakeven", "trailing_take_profit", "trailing_stop_loss"):
                if k in state and state[k].get("status") not in ("FILLED", "DISABLED"):
                    state[k]["status"] = "CANCELED"
            for tid, tst in (state.get("take_profit_targets") or {}).items():
                if tst.get("status") not in ("FILLED", "DISABLED"):
                    tst["status"] = "CANCELED"
            final_status = "FILLED"
        else:
            final_status = "PARTIALLY_FILLED"

        save_protection_runtime_state(
            db,
            protection_id=plan["protection_id"],
            status=final_status,
            remaining_quantity_atomic=max(0, int(remaining_tokens_after)),
            peak_price_usd=plan.get("peak_price_usd"),
            peak_sol_value=plan.get("peak_sol_value"),
            peak_net_pnl_pct=plan.get("peak_net_pnl_pct"),
            state=state,
            warnings=warnings,
            last_error=None,
            now=now,
        )
    else:
        err_reason = str(exec_result.get("reason") or "EXECUTION_FAILED")
        if trigger.rule_key == "take_profit_target" and trigger.target_id:
            tst = state.setdefault("take_profit_targets", {}).setdefault(trigger.target_id, {})
            tst["status"] = "FAILED"
            tst["last_error"] = err_reason
        else:
            rst = state.setdefault(trigger.rule_key, {})
            rst["status"] = "FAILED"
            rst["last_error"] = err_reason
        warn_code = "HIGH_PRICE_IMPACT" if "IMPACT" in err_reason.upper() else "EXECUTION_FAILED"
        _append_warning(warnings, warn_code, f"Protective exit failed: {err_reason}", now_iso)
        save_protection_runtime_state(
            db,
            protection_id=plan["protection_id"],
            status="FAILED",
            remaining_quantity_atomic=max(0, int(remaining_tokens_after)),
            peak_price_usd=plan.get("peak_price_usd"),
            peak_sol_value=plan.get("peak_sol_value"),
            peak_net_pnl_pct=plan.get("peak_net_pnl_pct"),
            state=state,
            warnings=warnings,
            last_error=err_reason,
            now=now,
        )


def evaluate_price_alerts(
    *,
    db: AgentDatabase,
    prices_by_mint: dict[str, float],
    pnl_pct_by_mint: Optional[dict[str, float]] = None,
    now_dt: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """Evaluate non-executing user price/PnL alerts against fresh prices. Never submits orders."""
    triggered: list[dict[str, Any]] = []
    active_alerts = list_price_alerts(db, active_only=True)
    pnl_map = pnl_pct_by_mint or {}
    for alert in active_alerts:
        mint = alert["mint"]
        px = prices_by_mint.get(mint)
        ctype = alert["condition_type"]
        thresh = float(alert["threshold_value"])
        hit = False
        if ctype == "PRICE_ABOVE" and px is not None and px > 0 and px >= thresh:
            hit = True
        elif ctype == "PRICE_BELOW" and px is not None and px > 0 and px <= thresh:
            hit = True
        elif ctype == "PNL_ABOVE" and mint in pnl_map and pnl_map[mint] >= thresh:
            hit = True
        elif ctype == "PNL_BELOW" and mint in pnl_map and pnl_map[mint] <= thresh:
            hit = True
        if hit:
            upd = update_price_alert_status(
                db,
                alert_id=alert["alert_id"],
                status="TRIGGERED",
                triggered_price_usd=px,
                now=now_dt,
            )
            if upd is not None:
                triggered.append(upd)
    return triggered
