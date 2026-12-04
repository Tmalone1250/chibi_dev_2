"""Persistence repository for user-authorized position protections, presets, and non-executing price alerts."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.storage.database import AgentDatabase

SYSTEM_PROTECTION_PRESETS: list[dict[str, Any]] = [
    {
        "preset_id": "preset-conservative-be",
        "name": "Conservative Guard",
        "description": "10% SL, Break-even (+2% net) armed at +10% net PnL, 50% TP1 at +25% PnL, 100% TP2 at +60% PnL.",
        "is_system_template": True,
        "config": {
            "stop_loss": {"enabled": True, "pnl_pct": 10.0, "price_usd": None},
            "breakeven": {"enabled": True, "activation_pnl_pct": 10.0, "protected_net_return_pct": 2.0},
            "trailing_take_profit": {"enabled": False, "activation_pnl_pct": 20.0, "pullback_from_peak_price_pct": 10.0},
            "trailing_stop_loss": {"enabled": False, "pullback_from_peak_price_pct": 12.0},
            "take_profit_targets": [
                {"target_id": "tp-1", "trigger_mode": "PNL_PCT", "trigger_value": 25.0, "sell_pct_of_remaining": 50.0, "enabled": True},
                {"target_id": "tp-2", "trigger_mode": "PNL_PCT", "trigger_value": 60.0, "sell_pct_of_remaining": 100.0, "enabled": True},
            ],
        },
    },
    {
        "preset_id": "preset-runner-trail",
        "name": "Runner Trail",
        "description": "12% SL, Break-even (+1% net) armed at +8% net PnL, 35% TP1 at +20% PnL, Trailing TP (10% peak price pullback) armed at +18% PnL.",
        "is_system_template": True,
        "config": {
            "stop_loss": {"enabled": True, "pnl_pct": 12.0, "price_usd": None},
            "breakeven": {"enabled": True, "activation_pnl_pct": 8.0, "protected_net_return_pct": 1.0},
            "trailing_take_profit": {"enabled": True, "activation_pnl_pct": 18.0, "pullback_from_peak_price_pct": 10.0},
            "trailing_stop_loss": {"enabled": False, "pullback_from_peak_price_pct": 15.0},
            "take_profit_targets": [
                {"target_id": "tp-1", "trigger_mode": "PNL_PCT", "trigger_value": 20.0, "sell_pct_of_remaining": 35.0, "enabled": True},
            ],
        },
    },
]


def _utc_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()


def default_protection_state(config: dict[str, Any]) -> dict[str, Any]:
    """Initialize deterministic per-rule status & activation state from user config."""
    sl = config.get("stop_loss") or {}
    be = config.get("breakeven") or {}
    ttp = config.get("trailing_take_profit") or {}
    tsl = config.get("trailing_stop_loss") or {}
    targets = config.get("take_profit_targets") or []

    target_states: dict[str, dict[str, Any]] = {}
    for idx, t in enumerate(targets):
        tid = str(t.get("target_id") or f"tp-{idx + 1}")
        enabled = bool(t.get("enabled", True))
        target_states[tid] = {
            "status": "ACTIVE" if enabled else "DISABLED",
            "filled_tokens": 0,
            "filled_at": None,
            "last_error": None,
        }

    return {
        "stop_loss": {
            "status": "ACTIVE" if sl.get("enabled") else "DISABLED",
            "triggered_at": None,
            "last_error": None,
        },
        "breakeven": {
            "status": "PENDING" if be.get("enabled") else "DISABLED",
            "armed": False,
            "armed_at": None,
            "triggered_at": None,
            "guaranteed_fill_disclaimer": (
                "Break-even triggers on estimated net lifecycle return after known entry/exit fees; "
                "fills are not guaranteed under slippage, price gaps, or thin liquidity."
            ),
            "last_error": None,
        },
        "trailing_take_profit": {
            "status": "PENDING" if ttp.get("enabled") else "DISABLED",
            "armed": False,
            "armed_at": None,
            "peak_price_usd": None,
            "triggered_at": None,
            "percentage_semantics": {
                "activation": "PNL_PERCENTAGE_POINTS",
                "pullback": "PEAK_TOKEN_PRICE_PULLBACK_PCT",
            },
            "last_error": None,
        },
        "trailing_stop_loss": {
            "status": "ARMED" if tsl.get("enabled") else "DISABLED",
            "armed": bool(tsl.get("enabled")),
            "peak_price_usd": None,
            "triggered_at": None,
            "percentage_semantics": {
                "pullback": "PEAK_TOKEN_PRICE_PULLBACK_PCT",
            },
            "last_error": None,
        },
        "take_profit_targets": target_states,
    }


def _row_to_protection(row: Any) -> dict[str, Any]:
    return {
        "protection_id": row[0],
        "mint": row[1],
        "position_opened_at": row[2],
        "symbol": row[3],
        "authorized_by": row[4],
        "config_version": int(row[5]),
        "status": row[6],
        "remaining_quantity_atomic": int(row[7] or 0),
        "peak_price_usd": float(row[8]) if row[8] is not None else None,
        "peak_sol_value": float(row[9]) if row[9] is not None else None,
        "peak_net_pnl_pct": float(row[10]) if row[10] is not None else None,
        "config": json.loads(row[11]) if row[11] else {},
        "state": json.loads(row[12]) if row[12] else {},
        "warnings": json.loads(row[13]) if row[13] else [],
        "last_evaluated_at": row[14],
        "last_error": row[15],
        "created_at": row[16],
        "updated_at": row[17],
    }


def upsert_position_protection(
    db: AgentDatabase,
    *,
    mint: str,
    position_opened_at: str,
    symbol: str,
    remaining_quantity_atomic: int,
    config: dict[str, Any],
    authorized_by: str = "USER",
    initial_price_usd: Optional[float] = None,
    initial_sol_value: Optional[float] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Create or update a user-authorized position protection plan, preserving armed HWM where valid."""
    if authorized_by != "USER":
        raise PermissionError("Protection plans may only be created or modified by an explicit USER action.")
    now_iso = _utc_iso(now)
    with db._lock:
        existing_row = db._conn.execute(
            """
            SELECT protection_id, mint, position_opened_at, symbol, authorized_by,
                   config_version, status, remaining_quantity_atomic, peak_price_usd,
                   peak_sol_value, peak_net_pnl_pct, config_json, state_json, warnings_json,
                   last_evaluated_at, last_error, created_at, updated_at
            FROM position_protections
            WHERE mint = ? AND position_opened_at = ?
            """,
            [mint, position_opened_at],
        ).fetchone()

        if existing_row is None:
            prot_id = f"prot-{uuid.uuid4().hex[:12]}"
            state = default_protection_state(config)
            if initial_price_usd and initial_price_usd > 0:
                if (config.get("trailing_stop_loss") or {}).get("enabled"):
                    state["trailing_stop_loss"]["peak_price_usd"] = float(initial_price_usd)
            any_enabled = _has_any_enabled_rule(config)
            overall_status = "ACTIVE" if any_enabled else "DISABLED"
            db._conn.execute(
                """
                INSERT INTO position_protections (
                    protection_id, mint, position_opened_at, symbol, authorized_by,
                    config_version, status, remaining_quantity_atomic, peak_price_usd,
                    peak_sol_value, peak_net_pnl_pct, config_json, state_json, warnings_json,
                    last_evaluated_at, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'USER', 1, ?, ?, ?, ?, NULL, ?, ?, '[]', NULL, NULL, ?, ?)
                """,
                [
                    prot_id,
                    mint,
                    position_opened_at,
                    symbol,
                    overall_status,
                    int(remaining_quantity_atomic),
                    float(initial_price_usd) if (initial_price_usd and initial_price_usd > 0) else None,
                    float(initial_sol_value) if (initial_sol_value and initial_sol_value > 0) else None,
                    json.dumps(config),
                    json.dumps(state),
                    now_iso,
                    now_iso,
                ],
            )
            return get_position_protection(db, mint=mint, position_opened_at=position_opened_at)  # type: ignore[return-value]

        prev = _row_to_protection(existing_row)
        new_version = prev["config_version"] + 1
        prev_state = prev["state"] or {}
        new_state = default_protection_state(config)

        # Preserve prior filled targets and HWM/armed states where rules remain enabled
        for rule_key in ("breakeven", "trailing_take_profit", "trailing_stop_loss"):
            if (config.get(rule_key) or {}).get("enabled") and prev_state.get(rule_key, {}).get("armed"):
                new_state[rule_key]["armed"] = True
                new_state[rule_key]["armed_at"] = prev_state[rule_key].get("armed_at")
                new_state[rule_key]["status"] = "ARMED"
                if "peak_price_usd" in new_state[rule_key]:
                    new_state[rule_key]["peak_price_usd"] = prev_state[rule_key].get("peak_price_usd") or prev["peak_price_usd"]

        prev_targets = prev_state.get("take_profit_targets") or {}
        for tid, tstate in new_state["take_profit_targets"].items():
            if tid in prev_targets and prev_targets[tid].get("status") in ("FILLED", "PARTIALLY_FILLED"):
                tstate["status"] = prev_targets[tid]["status"]
                tstate["filled_tokens"] = prev_targets[tid].get("filled_tokens", 0)
                tstate["filled_at"] = prev_targets[tid].get("filled_at")

        any_enabled = _has_any_enabled_rule(config)
        overall_status = "ACTIVE" if any_enabled else "DISABLED"
        peak_px = prev["peak_price_usd"]
        if initial_price_usd and initial_price_usd > 0:
            peak_px = max(peak_px or 0.0, float(initial_price_usd))

        db._conn.execute(
            """
            UPDATE position_protections
            SET config_version = ?, status = ?, remaining_quantity_atomic = ?,
                peak_price_usd = ?, config_json = ?, state_json = ?,
                last_error = NULL, updated_at = ?
            WHERE protection_id = ?
            """,
            [
                new_version,
                overall_status,
                int(remaining_quantity_atomic),
                peak_px,
                json.dumps(config),
                json.dumps(new_state),
                now_iso,
                prev["protection_id"],
            ],
        )
        return get_position_protection(db, mint=mint, position_opened_at=position_opened_at)  # type: ignore[return-value]


def _has_any_enabled_rule(config: dict[str, Any]) -> bool:
    for key in ("stop_loss", "breakeven", "trailing_take_profit", "trailing_stop_loss"):
        if (config.get(key) or {}).get("enabled"):
            return True
    for t in config.get("take_profit_targets") or []:
        if t.get("enabled", True):
            return True
    return False


def get_position_protection(
    db: AgentDatabase,
    *,
    mint: str,
    position_opened_at: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    with db._lock:
        if position_opened_at:
            row = db._conn.execute(
                """
                SELECT protection_id, mint, position_opened_at, symbol, authorized_by,
                       config_version, status, remaining_quantity_atomic, peak_price_usd,
                       peak_sol_value, peak_net_pnl_pct, config_json, state_json, warnings_json,
                       last_evaluated_at, last_error, created_at, updated_at
                FROM position_protections
                WHERE mint = ? AND position_opened_at = ?
                """,
                [mint, position_opened_at],
            ).fetchone()
        else:
            row = db._conn.execute(
                """
                SELECT protection_id, mint, position_opened_at, symbol, authorized_by,
                       config_version, status, remaining_quantity_atomic, peak_price_usd,
                       peak_sol_value, peak_net_pnl_pct, config_json, state_json, warnings_json,
                       last_evaluated_at, last_error, created_at, updated_at
                FROM position_protections
                WHERE mint = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                [mint],
            ).fetchone()
    return _row_to_protection(row) if row is not None else None


def list_position_protections(
    db: AgentDatabase,
    *,
    active_only: bool = False,
    mint: Optional[str] = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if active_only:
        clauses.append("status IN ('ACTIVE', 'ARMED', 'PENDING', 'PARTIALLY_FILLED')")
    if mint:
        clauses.append("mint = ?")
        params.append(mint)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db._lock:
        rows = db._conn.execute(
            f"""
            SELECT protection_id, mint, position_opened_at, symbol, authorized_by,
                   config_version, status, remaining_quantity_atomic, peak_price_usd,
                   peak_sol_value, peak_net_pnl_pct, config_json, state_json, warnings_json,
                   last_evaluated_at, last_error, created_at, updated_at
            FROM position_protections
            {where_sql}
            ORDER BY updated_at DESC
            """,
            params,
        ).fetchall()
    return [_row_to_protection(r) for r in rows]


def save_protection_runtime_state(
    db: AgentDatabase,
    *,
    protection_id: str,
    status: str,
    remaining_quantity_atomic: int,
    peak_price_usd: Optional[float],
    peak_sol_value: Optional[float],
    peak_net_pnl_pct: Optional[float],
    state: dict[str, Any],
    warnings: list[dict[str, Any]],
    last_error: Optional[str] = None,
    now: Optional[datetime] = None,
) -> None:
    now_iso = _utc_iso(now)
    with db._lock:
        db._conn.execute(
            """
            UPDATE position_protections
            SET status = ?, remaining_quantity_atomic = ?, peak_price_usd = ?,
                peak_sol_value = ?, peak_net_pnl_pct = ?, state_json = ?,
                warnings_json = ?, last_evaluated_at = ?, last_error = ?, updated_at = ?
            WHERE protection_id = ?
            """,
            [
                status,
                int(max(0, remaining_quantity_atomic)),
                peak_price_usd,
                peak_sol_value,
                peak_net_pnl_pct,
                json.dumps(state),
                json.dumps(warnings),
                now_iso,
                last_error,
                now_iso,
                protection_id,
            ],
        )


def disable_or_cancel_protection(
    db: AgentDatabase,
    *,
    mint: str,
    position_opened_at: Optional[str] = None,
    new_status: str = "CANCELED",
    reason: str = "CANCELED_BY_USER",
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    prot = get_position_protection(db, mint=mint, position_opened_at=position_opened_at)
    if prot is None:
        return None
    now_iso = _utc_iso(now)
    st = prot["state"] or {}
    for k in ("stop_loss", "breakeven", "trailing_take_profit", "trailing_stop_loss"):
        if k in st and st[k].get("status") not in ("FILLED",):
            st[k]["status"] = new_status
    for tid, ts in (st.get("take_profit_targets") or {}).items():
        if ts.get("status") not in ("FILLED",):
            ts["status"] = new_status
    warnings = list(prot.get("warnings") or [])
    warnings.append({"code": reason, "at": now_iso})
    with db._lock:
        db._conn.execute(
            """
            UPDATE position_protections
            SET status = ?, config_version = config_version + 1,
                state_json = ?, warnings_json = ?, updated_at = ?
            WHERE protection_id = ?
            """,
            [new_status, json.dumps(st), json.dumps(warnings[-20:]), now_iso, prot["protection_id"]],
        )
    return get_position_protection(db, mint=mint, position_opened_at=prot["position_opened_at"])


def reconcile_protections_after_manual_sell(
    db: AgentDatabase,
    *,
    mint: str,
    position_opened_at: Optional[str],
    remaining_tokens: int,
    is_full_sell: bool,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Update, resize, or cancel persisted protections and conditional SELL orders after a manual sale."""
    now_iso = _utc_iso(now)
    prot = get_position_protection(db, mint=mint, position_opened_at=position_opened_at)
    prot_outcome = "none"
    if prot is not None and prot["status"] not in ("FILLED", "CANCELED"):
        if is_full_sell or remaining_tokens <= 0:
            disable_or_cancel_protection(
                db,
                mint=mint,
                position_opened_at=prot["position_opened_at"],
                new_status="CANCELED",
                reason="CANCELED_BY_MANUAL_FULL_SELL",
                now=now,
            )
            prot_outcome = "canceled"
        else:
            warnings = list(prot.get("warnings") or [])
            warnings.append(
                {
                    "code": "RESIZED_BY_MANUAL_PARTIAL_SELL",
                    "remaining_quantity_atomic": int(remaining_tokens),
                    "at": now_iso,
                }
            )
            with db._lock:
                db._conn.execute(
                    """
                    UPDATE position_protections
                    SET remaining_quantity_atomic = ?, config_version = config_version + 1,
                        warnings_json = ?, updated_at = ?
                    WHERE protection_id = ?
                    """,
                    [int(remaining_tokens), json.dumps(warnings[-20:]), now_iso, prot["protection_id"]],
                )
            prot_outcome = "resized"

    # Also reconcile conditional SELL orders in conditional_orders table
    cond_canceled = 0
    cond_resized = 0
    active_conds = [
        c
        for c in db.list_conditional_orders(active_only=True, limit=200)
        if c.get("mint") == mint
        and str(c.get("side") or "").upper() == "SELL"
        and (not position_opened_at or not c.get("position_opened_at") or c.get("position_opened_at") == position_opened_at)
    ]
    for c in active_conds:
        if is_full_sell or remaining_tokens <= 0:
            db.update_conditional_order(
                c["order_id"],
                status="CANCELLED",
                reserved_tokens=0,
                error_detail="CANCELED_BY_MANUAL_FULL_SELL",
            )
            cond_canceled += 1
        else:
            cur_tok = int(c.get("token_amount") or 0)
            if cur_tok > remaining_tokens:
                db.update_conditional_order(
                    c["order_id"],
                    token_amount=int(remaining_tokens),
                    reserved_tokens=int(remaining_tokens),
                )
                cond_resized += 1

    return {
        "protection_outcome": prot_outcome,
        "conditional_orders_canceled": cond_canceled,
        "conditional_orders_resized": cond_resized,
    }


# --- Presets (never authorize transactions on their own) ---
def list_protection_presets(db: AgentDatabase) -> list[dict[str, Any]]:
    with db._lock:
        rows = db._conn.execute(
            """
            SELECT preset_id, name, description, config_json, is_system_template, created_at, updated_at
            FROM protection_presets
            ORDER BY is_system_template DESC, name ASC
            """
        ).fetchall()
    user_presets = [
        {
            "preset_id": r[0],
            "name": r[1],
            "description": r[2],
            "config": json.loads(r[3]) if r[3] else {},
            "is_system_template": bool(r[4]),
            "created_at": r[5],
            "updated_at": r[6],
        }
        for r in rows
    ]
    existing_ids = {p["preset_id"] for p in user_presets}
    combined = [p for p in SYSTEM_PROTECTION_PRESETS if p["preset_id"] not in existing_ids] + user_presets
    return combined


def create_protection_preset(
    db: AgentDatabase,
    *,
    name: str,
    description: Optional[str],
    config: dict[str, Any],
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("Preset name is required")
    now_iso = _utc_iso(now)
    preset_id = f"preset-{uuid.uuid4().hex[:10]}"
    with db._lock:
        dup = db._conn.execute(
            "SELECT preset_id FROM protection_presets WHERE LOWER(name) = LOWER(?)",
            [clean_name],
        ).fetchone()
        if dup is not None:
            raise ValueError(f"Preset '{clean_name}' already exists")
        db._conn.execute(
            """
            INSERT INTO protection_presets (
                preset_id, name, description, config_json, is_system_template, created_at, updated_at
            ) VALUES (?, ?, ?, ?, FALSE, ?, ?)
            """,
            [preset_id, clean_name, description, json.dumps(config), now_iso, now_iso],
        )
    return {
        "preset_id": preset_id,
        "name": clean_name,
        "description": description,
        "config": config,
        "is_system_template": False,
        "created_at": now_iso,
        "updated_at": now_iso,
    }


def delete_protection_preset(db: AgentDatabase, preset_id: str) -> bool:
    with db._lock:
        row = db._conn.execute(
            "SELECT preset_id, is_system_template FROM protection_presets WHERE preset_id = ?",
            [preset_id],
        ).fetchone()
        if row is None or bool(row[1]):
            return False
        db._conn.execute("DELETE FROM protection_presets WHERE preset_id = ?", [preset_id])
        return True


# --- Non-Executing Price Alerts ---
def create_price_alert(
    db: AgentDatabase,
    *,
    mint: str,
    symbol: str,
    condition_type: str,
    threshold_value: float,
    position_opened_at: Optional[str] = None,
    note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    ctype = str(condition_type).strip().upper()
    if ctype not in ("PRICE_ABOVE", "PRICE_BELOW", "PNL_ABOVE", "PNL_BELOW"):
        raise ValueError(f"Unsupported alert condition_type: {condition_type}")
    now_iso = _utc_iso(now)
    alert_id = f"alert-{uuid.uuid4().hex[:12]}"
    with db._lock:
        db._conn.execute(
            """
            INSERT INTO price_alerts (
                alert_id, mint, symbol, position_opened_at, condition_type,
                threshold_value, note, status, triggered_at, triggered_price_usd,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', NULL, NULL, ?, ?)
            """,
            [alert_id, mint, symbol, position_opened_at, ctype, float(threshold_value), note, now_iso, now_iso],
        )
    return {
        "alert_id": alert_id,
        "mint": mint,
        "symbol": symbol,
        "position_opened_at": position_opened_at,
        "condition_type": ctype,
        "threshold_value": float(threshold_value),
        "note": note,
        "status": "ACTIVE",
        "triggered_at": None,
        "triggered_price_usd": None,
        "created_at": now_iso,
        "updated_at": now_iso,
    }


def list_price_alerts(
    db: AgentDatabase,
    *,
    active_only: bool = False,
    mint: Optional[str] = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if active_only:
        clauses.append("status = 'ACTIVE'")
    if mint:
        clauses.append("mint = ?")
        params.append(mint)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db._lock:
        rows = db._conn.execute(
            f"""
            SELECT alert_id, mint, symbol, position_opened_at, condition_type,
                   threshold_value, note, status, triggered_at, triggered_price_usd,
                   created_at, updated_at
            FROM price_alerts
            {where_sql}
            ORDER BY created_at DESC
            """,
            params,
        ).fetchall()
    return [
        {
            "alert_id": r[0],
            "mint": r[1],
            "symbol": r[2],
            "position_opened_at": r[3],
            "condition_type": r[4],
            "threshold_value": float(r[5]),
            "note": r[6],
            "status": r[7],
            "triggered_at": r[8],
            "triggered_price_usd": float(r[9]) if r[9] is not None else None,
            "created_at": r[10],
            "updated_at": r[11],
        }
        for r in rows
    ]


def update_price_alert_status(
    db: AgentDatabase,
    *,
    alert_id: str,
    status: str,
    triggered_price_usd: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    now_iso = _utc_iso(now)
    trig_at = now_iso if status == "TRIGGERED" else None
    with db._lock:
        row = db._conn.execute("SELECT alert_id FROM price_alerts WHERE alert_id = ?", [alert_id]).fetchone()
        if row is None:
            return None
        if status == "TRIGGERED":
            db._conn.execute(
                """
                UPDATE price_alerts
                SET status = 'TRIGGERED', triggered_at = ?, triggered_price_usd = ?, updated_at = ?
                WHERE alert_id = ?
                """,
                [trig_at, triggered_price_usd, now_iso, alert_id],
            )
        else:
            db._conn.execute(
                "UPDATE price_alerts SET status = ?, updated_at = ? WHERE alert_id = ?",
                [status, now_iso, alert_id],
            )
    alerts = list_price_alerts(db)
    return next((a for a in alerts if a["alert_id"] == alert_id), None)
