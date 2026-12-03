"""Atomic buy slot reservations, transactional trade settlements, and exit idempotency guards."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from chibi.domain.models import FocusState
from chibi.domain.pool_identity import is_valid_pool_address
from chibi.storage.database import AgentDatabase, utc_now, utc_now_iso

logger = logging.getLogger("chibi.ledger")

RESERVATION_TTL_SEC = 60.0
SELL_GUARD_TTL_SEC = 60.0
SELL_GUARD_MAX = 64
ACTIVE_INTENT_STATUSES = (
    "PREPARED",
    "SUBMITTED",
    "UNRESOLVED",
    "SETTLEMENT_PENDING_PERSISTENCE",
)


@dataclass
class BuyReservation:
    reservation_id: str
    lane: Literal["chart_slot", "whale_slot"]
    mint: str
    required_sol: float
    created_at: float = field(default_factory=time.monotonic)
    intent_id: Optional[str] = None
    state: Literal["ACTIVE", "BROADCAST_UNRESOLVED"] = "ACTIVE"
    owner_task_ref: Optional[weakref.ref[asyncio.Task[Any]]] = None


@dataclass(frozen=True)
class ExitGuard:
    key: tuple[str, str, str, str, str]
    lane: str
    mint: str
    opened_at: str
    side: str


def _pos_identity_match(pos: dict[str, Any], mint: str, opened_at: Optional[str]) -> bool:
    if pos.get("mint") != mint:
        return False
    if opened_at and pos.get("opened_at"):
        return pos.get("opened_at") == opened_at
    return True


def _merge_monotonic_position(existing: Optional[dict[str, Any]], incoming: dict[str, Any]) -> dict[str, Any]:
    """Preserve whale_shadow_exit_flag, pinned pool identity, and newer ownership/protection monotonically."""
    merged = dict(incoming)
    if existing is not None:
        if existing.get("whale_shadow_exit_flag"):
            merged["whale_shadow_exit_flag"] = True
        if existing.get("entry_origin") and not merged.get("entry_origin"):
            merged["entry_origin"] = existing["entry_origin"]
        if existing.get("entry_price_usd") and not merged.get("entry_price_usd"):
            merged["entry_price_usd"] = existing["entry_price_usd"]

        ex_ver = int(existing.get("ownership_version") or 0)
        inc_ver = int(merged.get("ownership_version") or 0)
        if ex_ver > inc_ver:
            for key in (
                "management_ownership",
                "ownership_version",
                "effective_hard_stop_pct",
                "stop_loss_price_usd",
                "take_profit_pct",
                "take_profit_price_usd",
                "trailing_stop_pct",
                "breakeven_armed",
            ):
                if key in existing:
                    merged[key] = existing[key]
        else:
            merged.setdefault("management_ownership", existing.get("management_ownership", "AI_MANAGED"))
            merged["ownership_version"] = max(ex_ver, inc_ver)

        ex_pair = existing.get("pair_address")
        ex_mint = existing.get("mint") or merged.get("mint")
        if is_valid_pool_address(ex_pair, ex_mint):
            merged["pair_address"] = ex_pair
            if existing.get("dex_id"):
                merged["dex_id"] = existing["dex_id"]
            merged["pool_identity_status"] = "PINNED"
        else:
            inc_pair = merged.get("pair_address")
            if is_valid_pool_address(inc_pair, ex_mint):
                merged["pool_identity_status"] = "PINNED"
            else:
                merged["pair_address"] = None
                merged["pool_identity_status"] = "UNKNOWN"
    else:
        merged.setdefault("entry_origin", "AI")
        merged.setdefault("management_ownership", "AI_MANAGED")
        merged.setdefault("ownership_version", 0)
        inc_pair = merged.get("pair_address")
        if is_valid_pool_address(inc_pair, merged.get("mint")):
            merged["pool_identity_status"] = "PINNED"
        else:
            merged["pair_address"] = None
            merged["pool_identity_status"] = "UNKNOWN"
    return merged


class StateLedger:
    """In-process atomic reservation & exit guard coordinator backed by AgentDatabase."""

    def __init__(self, db: AgentDatabase) -> None:
        self._db = db
        self._reservations: dict[str, BuyReservation] = {}
        self._inflight_sells: set[tuple[str, str, str, str, str]] = set()
        self._recently_closed_sells: dict[tuple[str, str, str, str, str], float] = {}

    def _prune_reservations_locked(self) -> None:
        now_m = time.monotonic()
        stale: list[str] = []
        for res_id, res in self._reservations.items():
            if res.state == "BROADCAST_UNRESOLVED":
                continue
            if res.owner_task_ref is not None:
                task = res.owner_task_ref()
                if task is None or task.done():
                    stale.append(res_id)
            elif (now_m - res.created_at) > RESERVATION_TTL_SEC:
                stale.append(res_id)
        for res_id in stale:
            self._reservations.pop(res_id, None)

    def _prune_sell_guards_locked(self) -> None:
        now_m = time.monotonic()
        expired = [k for k, ts in self._recently_closed_sells.items() if (now_m - ts) > SELL_GUARD_TTL_SEC]
        for k in expired:
            self._recently_closed_sells.pop(k, None)
        if len(self._recently_closed_sells) > SELL_GUARD_MAX:
            ordered = sorted(self._recently_closed_sells.items(), key=lambda kv: kv[1])
            for k, _ in ordered[: len(self._recently_closed_sells) - SELL_GUARD_MAX]:
                self._recently_closed_sells.pop(k, None)

    def reserve_buy_slot(
        self,
        *,
        lane: Literal["chart_slot", "whale_slot"],
        mint: str,
        required_sol: float,
        max_lane_positions: int,
        max_open_positions: int,
        daily_max_loss_pct: Optional[float],
        tx_fee_sol: float = 0.0,
        is_reentry_same_mint: bool = False,
        is_manual_entry: bool = False,
        override_strategy_cooldown: bool = False,
        execution_mode: str = "paper",
        vampire_mode: str = "ADVISORY",
        live_wallet_sol: Optional[float] = None,
        live_min_sol_reserve: float = 0.05,
        live_fee_headroom_sol: float = 0.01,
        balance_divergence_warn_sol: float = 0.05,
        now: Optional[datetime] = None,
    ) -> tuple[Optional[BuyReservation], Optional[str]]:
        """Atomically validate all buy invariants and reserve a slot + SOL balance."""
        check_now = now or utc_now()
        with self._db._lock:
            self._db.rollover_daily_if_needed_locked(now=check_now)
            self._prune_reservations_locked()

            # 1. Cooldown check (paper-only explicit operator override for discretionary strategy cooldowns;
            #    discretionary vampire cooldowns are advisory/non-blocking when vampire_mode != ENFORCED)
            if not is_reentry_same_mint:
                cd = self._db.get_cooldown_detail(mint, now=check_now, vampire_mode=vampire_mode)
                if cd is not None and not cd.get("advisory_non_blocking", False):
                    if not cd["override_eligible"]:
                        return None, f"SAFETY_COOLDOWN_VETO:{cd['reason']}"
                    can_override = (
                        execution_mode == "paper"
                        and is_manual_entry
                        and override_strategy_cooldown
                    )
                    if not can_override:
                        return None, "ON_COOLDOWN"

            st = self._db.get_state(now=check_now)
            daily_start = float(st["daily_start_sol"])
            daily_pnl = float(st["daily_pnl_sol"])
            sol_bal = float(st["sol_balance"])

            # 2. Daily max loss circuit breaker
            if daily_max_loss_pct is not None and daily_start > 0 and daily_pnl <= -(daily_start * daily_max_loss_pct) + 1e-12:
                return None, "DAILY_MAX_LOSS_HIT"

            # 3. Merge durable active order_intents with in-memory reservations
            durable_rows = self._db._conn.execute(
                """
                SELECT intent_id, reservation_id, lane, mint, reserved_sol
                FROM order_intents
                WHERE status IN ('PREPARED', 'SUBMITTED', 'UNRESOLVED', 'SETTLEMENT_PENDING_PERSISTENCE')
                """
            ).fetchall()

            known_intent_ids = {r.intent_id for r in self._reservations.values() if r.intent_id}
            known_res_ids = set(self._reservations.keys())
            orphan_durable = [
                {
                    "intent_id": r[0],
                    "reservation_id": r[1],
                    "lane": r[2],
                    "mint": r[3],
                    "reserved_sol": float(r[4]),
                }
                for r in durable_rows
                if r[0] not in known_intent_ids and r[1] not in known_res_ids
            ]

            chart_positions = list(st["chart_positions"])
            whale_positions = list(st["whale_positions"])

            # 4. Duplicate mint check across all open & pending positions
            if not is_reentry_same_mint:
                open_mints = {
                    p.get("mint")
                    for p in chart_positions + whale_positions
                    if p.get("mint") and int(p.get("token_amount") or 0) > 0
                }
                pending_mints = {r.mint for r in self._reservations.values()} | {
                    d["mint"] for d in orphan_durable
                }
                if mint in open_mints or mint in pending_mints:
                    return None, "DUPLICATE_MINT"

            # 5. Lane & global capacity
            live_chart_cnt = sum(1 for p in chart_positions if int(p.get("token_amount") or 0) > 0)
            live_whale_cnt = sum(1 for p in whale_positions if int(p.get("token_amount") or 0) > 0)
            res_lane_cnt = sum(1 for r in self._reservations.values() if r.lane == lane) + sum(
                1 for d in orphan_durable if d["lane"] == lane
            )
            res_total_cnt = len(self._reservations) + len(orphan_durable)
            live_lane_cnt = live_chart_cnt if lane == "chart_slot" else live_whale_cnt
            total_cnt = live_chart_cnt + live_whale_cnt + res_total_cnt

            if (live_lane_cnt + res_lane_cnt) >= max_lane_positions or total_cnt >= max_open_positions:
                return None, "LANE_CAPACITY"

            # 6. Balance & live wallet checks (include reserved SOL from active conditional orders)
            cond_row = self._db._conn.execute(
                """
                SELECT COALESCE(SUM(reserved_sol), 0.0)
                FROM conditional_orders
                WHERE status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE', 'EXECUTING')
                """
            ).fetchone()
            cond_reserved_sol = float(cond_row[0] or 0.0) if cond_row else 0.0
            reserved_sol = (
                sum(r.required_sol for r in self._reservations.values())
                + sum(d["reserved_sol"] for d in orphan_durable)
                + cond_reserved_sol
            )
            duck_avail = sol_bal - reserved_sol

            if live_wallet_sol is not None:
                if not math.isfinite(live_wallet_sol) or live_wallet_sol < 0:
                    return None, "INVALID_LIVE_WALLET_BALANCE"
                if abs(live_wallet_sol - sol_bal) > balance_divergence_warn_sol:
                    logger.warning(
                        "[Ledger] Balance divergence: live=%.4f SOL vs duckdb=%.4f SOL",
                        live_wallet_sol,
                        sol_bal,
                    )
                live_avail = live_wallet_sol - live_min_sol_reserve - reserved_sol
                if min(duck_avail, live_avail) + 1e-9 < (required_sol + live_fee_headroom_sol):
                    return None, "INSUFFICIENT_SOL"
            else:
                if duck_avail + 1e-9 < (required_sol + tx_fee_sol):
                    return None, "INSUFFICIENT_SOL"

            owner_ref: Optional[weakref.ref[asyncio.Task[Any]]] = None
            try:
                task = asyncio.current_task()
                if task is not None:
                    owner_ref = weakref.ref(task)
            except RuntimeError:
                pass

            res = BuyReservation(
                reservation_id=f"res-{uuid.uuid4().hex[:12]}",
                lane=lane,
                mint=mint,
                required_sol=float(required_sol),
                owner_task_ref=owner_ref,
            )
            self._reservations[res.reservation_id] = res
            return res, None

    def attach_intent_to_reservation(self, reservation_id: str, intent_id: str) -> None:
        with self._db._lock:
            res = self._reservations.get(reservation_id)
            if res is not None:
                res.intent_id = intent_id

    def mark_buy_reservation_broadcast_unresolved(self, reservation_id: str) -> None:
        with self._db._lock:
            res = self._reservations.get(reservation_id)
            if res is not None:
                res.state = "BROADCAST_UNRESOLVED"

    def release_buy_reservation(self, reservation_id: Optional[str]) -> None:
        if not reservation_id:
            return
        with self._db._lock:
            self._reservations.pop(reservation_id, None)

    def apply_trade_settlement(
        self,
        *,
        lane: Literal["chart_slot", "whale_slot"],
        side: Literal["BUY", "PARTIAL_SELL", "SELL"],
        mint: str,
        sol_delta: float,
        pnl_delta: float,
        updated_position: Optional[dict[str, Any]],
        opened_at: Optional[str] = None,
        target_focus_state: Optional[str] = None,
        reservation_id: Optional[str] = None,
        intent_id: Optional[str] = None,
        intent_final_status: Optional[str] = None,
        trade_row: Optional[dict[str, Any]] = None,
        remove_from_watchlist: bool = False,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Atomically settle balance, positions, trade row, and order_intent in one DuckDB txn."""
        now_dt = now or utc_now()
        now_iso = now_dt.isoformat()
        with self._db._lock:
            self._db.rollover_daily_if_needed_locked(now=now_dt)
            conn = self._db._conn
            conn.execute("BEGIN TRANSACTION")
            try:
                row = conn.execute(
                    """
                    SELECT focus_state, sol_balance, daily_pnl_sol,
                           chart_positions_json, whale_positions_json
                    FROM agent_state WHERE id = 1
                    """
                ).fetchone()
                assert row is not None
                cur_focus, cur_sol, cur_pnl, chart_json, whale_json = row
                chart_positions: list[dict[str, Any]] = json.loads(chart_json) if chart_json else []
                whale_positions: list[dict[str, Any]] = json.loads(whale_json) if whale_json else []

                target_list = chart_positions if lane == "chart_slot" else whale_positions
                match_idx = next(
                    (i for i, p in enumerate(target_list) if _pos_identity_match(p, mint, opened_at)),
                    None,
                )

                if updated_position is None:
                    if match_idx is not None:
                        target_list.pop(match_idx)
                else:
                    existing = target_list[match_idx] if match_idx is not None else None
                    merged = _merge_monotonic_position(existing, updated_position)
                    if match_idx is not None:
                        target_list[match_idx] = merged
                    else:
                        target_list.append(merged)

                if lane == "chart_slot":
                    chart_positions = target_list
                else:
                    whale_positions = target_list

                new_sol = round(max(0.0, float(cur_sol) + float(sol_delta)), 6)
                new_pnl = round(float(cur_pnl) + float(pnl_delta), 6)

                if target_focus_state is not None:
                    new_focus = target_focus_state
                elif any(int(p.get("token_amount") or 0) > 0 for p in chart_positions):
                    new_focus = FocusState.IN_POSITION.value
                elif any(p.get("watch_started_at") for p in chart_positions):
                    new_focus = FocusState.WATCHING_REENTRY.value
                else:
                    new_focus = FocusState.SCANNING.value

                first_chart = chart_positions[0] if chart_positions else None
                first_whale = whale_positions[0] if whale_positions else None
                any_shadow = any(bool(p.get("whale_shadow_exit_flag")) for p in whale_positions)

                conn.execute(
                    """
                    UPDATE agent_state
                    SET focus_state = ?,
                        sol_balance = ?,
                        daily_pnl_sol = ?,
                        active_position_json = ?,
                        whale_position_json = ?,
                        chart_positions_json = ?,
                        whale_positions_json = ?,
                        whale_shadow_exit_requested = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    [
                        new_focus,
                        new_sol,
                        new_pnl,
                        json.dumps(first_chart) if first_chart else None,
                        json.dumps(first_whale) if first_whale else None,
                        json.dumps(chart_positions),
                        json.dumps(whale_positions),
                        any_shadow,
                        now_iso,
                    ],
                )

                if trade_row is not None:
                    self._db._insert_trade_locked(trade_row)

                if remove_from_watchlist:
                    conn.execute("DELETE FROM active_watchlist WHERE mint = ?", [mint])

                if intent_id and intent_final_status:
                    conn.execute(
                        """
                        UPDATE order_intents
                        SET status = ?, updated_at = ?
                        WHERE intent_id = ? AND status NOT IN ('RECONCILED', 'FAILED')
                        """,
                        [intent_final_status, now_iso, intent_id],
                    )

                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

            # Release reservation ONLY after commit succeeds
            if reservation_id:
                self._reservations.pop(reservation_id, None)

            return self._db.get_state(now=now_dt)

    def update_lane_positions_only(
        self,
        *,
        lane: Literal["chart_slot", "whale_slot"],
        positions: list[dict[str, Any]],
        focus_state: Optional[str] = None,
        monitored_keys: Optional[set[tuple[str, str]]] = None,
    ) -> dict[str, Any]:
        """Update only a lane's positions monotonically without touching SOL/PnL.

        When ``monitored_keys`` is provided (from an async monitor pass), positions
        that were concurrently closed (absent from ``existing_list``) are not
        resurrected, and positions concurrently opened (not in ``monitored_keys``)
        are preserved.
        """
        with self._db._lock:
            st = self._db.get_state()
            existing_list = st["chart_positions"] if lane == "chart_slot" else st["whale_positions"]
            merged_list: list[dict[str, Any]] = []
            for pos in positions:
                ex = next(
                    (e for e in existing_list if _pos_identity_match(e, pos.get("mint", ""), pos.get("opened_at"))),
                    None,
                )
                if monitored_keys is not None and ex is None:
                    # Position was closed concurrently while monitor awaited I/O; do not resurrect it.
                    continue
                merged_list.append(_merge_monotonic_position(ex, pos))

            if monitored_keys is not None:
                for ex in existing_list:
                    ex_key = (str(ex.get("mint") or ""), str(ex.get("opened_at") or ""))
                    if ex_key not in monitored_keys:
                        merged_list.append(ex)

            first = merged_list[0] if merged_list else None
            if lane == "chart_slot":
                if monitored_keys is not None:
                    if any(int(p.get("token_amount") or 0) > 0 for p in merged_list):
                        new_focus = FocusState.IN_POSITION.value
                    elif any(p.get("watch_started_at") for p in merged_list):
                        new_focus = FocusState.WATCHING_REENTRY.value
                    else:
                        new_focus = FocusState.SCANNING.value
                else:
                    new_focus = focus_state or st["focus_state"]
                self._db._conn.execute(
                    """
                    UPDATE agent_state
                    SET focus_state = ?,
                        chart_positions_json = ?,
                        active_position_json = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    [new_focus, json.dumps(merged_list), json.dumps(first) if first else None, utc_now_iso()],
                )
            else:
                any_shadow = any(bool(p.get("whale_shadow_exit_flag")) for p in merged_list)
                self._db._conn.execute(
                    """
                    UPDATE agent_state
                    SET whale_positions_json = ?,
                        whale_position_json = ?,
                        whale_shadow_exit_requested = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    [
                        json.dumps(merged_list),
                        json.dumps(first) if first else None,
                        any_shadow,
                        utc_now_iso(),
                    ],
                )
            return self._db.get_state()

    def acquire_exit_guard(
        self,
        *,
        lane: Literal["chart_slot", "whale_slot"],
        mint: str,
        side: Literal["PARTIAL_SELL", "SELL"],
        opened_at: Optional[str] = None,
        caller_pos: Optional[dict[str, Any]] = None,
        allow_repeat_partial: bool = False,
    ) -> tuple[Optional[ExitGuard], bool]:
        """Acquire idempotent exit lock. Returns (guard, duplicate_blocked)."""
        side_up = side.upper()
        with self._db._lock:
            self._prune_sell_guards_locked()
            st = self._db.get_state()
            lane_list = st["chart_positions"] if lane == "chart_slot" else st["whale_positions"]
            db_pos = next(
                (p for p in lane_list if _pos_identity_match(p, mint, opened_at)),
                None,
            )
            if db_pos is None and caller_pos is None:
                return None, True

            eff_open = str(
                opened_at
                or (db_pos.get("opened_at") if db_pos else None)
                or (caller_pos.get("opened_at") if caller_pos else "")
            )
            key = (self._db.db_path, lane, mint, eff_open, side_up)
            full_sell_key = (self._db.db_path, lane, mint, eff_open, "SELL")

            if (
                key in self._inflight_sells
                or full_sell_key in self._inflight_sells
                or full_sell_key in self._recently_closed_sells
            ):
                return None, True

            if not allow_repeat_partial and key in self._recently_closed_sells:
                return None, True

            if side_up == "PARTIAL_SELL" and not allow_repeat_partial:
                if (db_pos and db_pos.get("partial_tp_taken")) or (
                    caller_pos and caller_pos.get("partial_tp_taken")
                ):
                    return None, True

            self._inflight_sells.add(key)
            return ExitGuard(key=key, lane=lane, mint=mint, opened_at=eff_open, side=side_up), False

    def finalize_exit_guard(self, guard: Optional[ExitGuard], *, committed: bool) -> None:
        if guard is None:
            return
        with self._db._lock:
            if committed:
                self._recently_closed_sells[guard.key] = time.monotonic()
            self._inflight_sells.discard(guard.key)

    def get_capital_summary(self) -> dict[str, float]:
        """Return total SOL balance, reserved SOL (inflight + conditional), and available SOL."""
        with self._db._lock:
            self._prune_reservations_locked()
            st = self._db.get_state()
            sol_bal = float(st["sol_balance"])
            durable_rows = self._db._conn.execute(
                """
                SELECT intent_id, reservation_id, reserved_sol
                FROM order_intents
                WHERE status IN ('PREPARED', 'SUBMITTED', 'UNRESOLVED', 'SETTLEMENT_PENDING_PERSISTENCE')
                """
            ).fetchall()
            known_intent_ids = {r.intent_id for r in self._reservations.values() if r.intent_id}
            known_res_ids = set(self._reservations.keys())
            orphan_sol = sum(
                float(r[2])
                for r in durable_rows
                if r[0] not in known_intent_ids and r[1] not in known_res_ids
            )
            cond_row = self._db._conn.execute(
                """
                SELECT COALESCE(SUM(reserved_sol), 0.0)
                FROM conditional_orders
                WHERE status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE', 'EXECUTING')
                """
            ).fetchone()
            cond_sol = float(cond_row[0] or 0.0) if cond_row else 0.0
            inflight_sol = sum(r.required_sol for r in self._reservations.values()) + orphan_sol
            reserved_sol = round(inflight_sol + cond_sol, 6)
            available_sol = round(max(0.0, sol_bal - reserved_sol), 6)
            return {
                "sol_balance": round(sol_bal, 6),
                "reserved_sol": reserved_sol,
                "conditional_reserved_sol": round(cond_sol, 6),
                "inflight_reserved_sol": round(inflight_sol, 6),
                "available_sol": available_sol,
            }

    def set_position_ownership(
        self,
        *,
        mint: str,
        ownership: Literal["AI_MANAGED", "OPERATOR_MANAGED"],
        opened_at: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Atomically switch a position's management_ownership and increment ownership_version."""
        target_own = str(ownership).upper()
        if target_own not in ("AI_MANAGED", "OPERATOR_MANAGED"):
            raise ValueError(f"Invalid management_ownership: {ownership}")

        with self._db._lock:
            st = self._db.get_state()
            for lane_key, col_list, col_single in (
                ("chart_positions", "chart_positions_json", "active_position_json"),
                ("whale_positions", "whale_positions_json", "whale_position_json"),
            ):
                positions = list(st[lane_key])
                for idx, pos in enumerate(positions):
                    if _pos_identity_match(pos, mint, opened_at) and int(pos.get("token_amount") or 0) > 0:
                        updated = dict(pos)
                        updated["management_ownership"] = target_own
                        updated["ownership_version"] = int(updated.get("ownership_version") or 0) + 1
                        positions[idx] = updated
                        first = positions[0] if positions else None
                        self._db._conn.execute(
                            f"""
                            UPDATE agent_state
                            SET {col_list} = ?, {col_single} = ?, updated_at = ?
                            WHERE id = 1
                            """,
                            [json.dumps(positions), json.dumps(first) if first else None, utc_now_iso()],
                        )
                        return updated
            return None

    def update_position_protection(
        self,
        *,
        mint: str,
        max_hard_stop_pct: float,
        opened_at: Optional[str] = None,
        set_breakeven: bool = False,
        stop_loss_pct: Optional[float] = None,
        stop_loss_price_usd: Optional[float] = None,
        take_profit_pct: Optional[float] = None,
        take_profit_price_usd: Optional[float] = None,
        trailing_stop_pct: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Atomically update a position's protection rules while preserving mandatory risk floor."""
        with self._db._lock:
            st = self._db.get_state()
            for lane_key, col_list, col_single in (
                ("chart_positions", "chart_positions_json", "active_position_json"),
                ("whale_positions", "whale_positions_json", "whale_position_json"),
            ):
                positions = list(st[lane_key])
                for idx, pos in enumerate(positions):
                    if _pos_identity_match(pos, mint, opened_at) and int(pos.get("token_amount") or 0) > 0:
                        updated = dict(pos)
                        if set_breakeven:
                            updated["breakeven_armed"] = True
                            entry_px = updated.get("entry_price_usd")
                            if entry_px and float(entry_px) > 0:
                                updated["stop_loss_price_usd"] = float(entry_px)
                        if stop_loss_pct is not None:
                            val = float(stop_loss_pct)
                            if val <= 0:
                                raise ValueError("stop_loss_pct must be > 0")
                            # Enforce mandatory system risk floor: cannot loosen beyond max_hard_stop_pct
                            if val > float(max_hard_stop_pct):
                                raise ValueError(
                                    f"stop_loss_pct ({val:.2%}) cannot exceed mandatory system risk floor ({max_hard_stop_pct:.2%})"
                                )
                            updated["effective_hard_stop_pct"] = round(val, 4)
                        if stop_loss_price_usd is not None:
                            val_px = float(stop_loss_price_usd)
                            if val_px < 0:
                                raise ValueError("stop_loss_price_usd must be >= 0")
                            updated["stop_loss_price_usd"] = val_px if val_px > 0 else None
                        if take_profit_pct is not None:
                            val_tp = float(take_profit_pct)
                            updated["take_profit_pct"] = round(val_tp, 4) if val_tp > 0 else None
                        if take_profit_price_usd is not None:
                            val_tp_px = float(take_profit_price_usd)
                            updated["take_profit_price_usd"] = val_tp_px if val_tp_px > 0 else None
                        if trailing_stop_pct is not None:
                            val_tr = float(trailing_stop_pct)
                            updated["trailing_stop_pct"] = round(val_tr, 4) if val_tr > 0 else None

                        updated["ownership_version"] = int(updated.get("ownership_version") or 0) + 1
                        positions[idx] = updated
                        first = positions[0] if positions else None
                        self._db._conn.execute(
                            f"""
                            UPDATE agent_state
                            SET {col_list} = ?, {col_single} = ?, updated_at = ?
                            WHERE id = 1
                            """,
                            [json.dumps(positions), json.dumps(first) if first else None, utc_now_iso()],
                        )
                        return updated
            return None
