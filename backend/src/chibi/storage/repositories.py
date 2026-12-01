"""Typed DuckDB repositories and CSV exporters mixed into AgentDatabase."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

ACTION_LOG_COLUMNS: list[str] = [
    "timestamp_utc",
    "bot",
    "mode",
    "action",
    "symbol",
    "asset_id",
    "qty",
    "notional",
    "unit",
    "price_or_value",
    "pnl_amount",
    "pnl_pct",
    "strategy",
    "reason",
    "sol_equity",
    "daily_realized_sol",
    "circuit_breaker",
    "mc_usd",
    "liq_usd",
    "soak_minutes",
    "rsi",
    "leg2_score",
    "narrative_score",
    "momentum_score",
    "vamp_score",
    "buy_confidence",
    "peak_pnl_pct",
    "hold_seconds",
    "triggering_whales",
    "whale_sol_flow",
    "breakout_score",
    "breakout_state",
    "breakout_timeframe",
    "breakout_vol_ratio",
    "breakout_ema_ext_pct",
    "breakout_failed_gates",
    "jupiter_price_impact_raw",
    "monitor_sol_value",
    "price_source",
    "position_mfe_pct",
    "position_mae_pct",
    "pair_address",
    "dex_id",
    "router",
    "route_pool_keys",
    "pool_route_status",
]

EXPORT_TYPE_ACTIONS: dict[str, Optional[list[str]]] = {
    "all": None,
    "trades": ["BUY", "SELL", "PARTIAL_SELL", "REENTRY_BUY"],
    "whales": ["WHALE_WEBHOOK", "WHALE_CONFLUENCE", "WHALE_DISCOVERY"],
    "watchlist": ["DECISION_1", "EVICT", "CIRCUIT_BREAKER"],
}

OUTCOME_COLUMNS: list[str] = [
    "id",
    "mint",
    "symbol",
    "source",
    "discovered_at",
    "decision",
    "decision_reason",
    "strategy",
    "entry_price_usd",
    "entry_mc_usd",
    "entry_liq_usd",
    "breakout_score",
    "breakout_state",
    "leg2_score",
    "vamp_score",
    "rsi",
    "whale_sol_flow",
    "triggering_wallet",
    "price_1m_pct",
    "price_5m_pct",
    "price_15m_pct",
    "price_30m_pct",
    "mfe_pct",
    "mae_pct",
    "finalized",
]

DECISION_LOG_COLUMNS: list[str] = [
    "timestamp",
    "mint",
    "symbol",
    "phase",
    "action",
    "confidence",
    "narrative_strength",
    "momentum_quality",
    "is_copycat_vamp",
    "approved",
    "setup_type",
    "leg2_score",
    "rationale",
]

_DISCOVERY_SOURCE_PRIORITY = {
    "WHALE": 5,
    "X": 4,
    "JUPITER": 3,
    "GECKO": 2,
    "DEXSCREENER": 1,
}


def resolve_export_action_filter(
    export_type: str = "all",
    actions_param: Optional[str] = None,
) -> Optional[list[str]]:
    if actions_param and actions_param.strip():
        parsed = [a.strip().upper() for a in actions_param.split(",") if a.strip()]
        return parsed or None
    return EXPORT_TYPE_ACTIONS.get((export_type or "all").strip().lower(), None)


def render_actions_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(ACTION_LOG_COLUMNS)
    for row in rows:
        writer.writerow(["" if row.get(col) is None else row.get(col) for col in ACTION_LOG_COLUMNS])
    return buf.getvalue()


def render_outcomes_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(OUTCOME_COLUMNS)
    for row in rows:
        writer.writerow(["" if row.get(col) is None else row.get(col) for col in OUTCOME_COLUMNS])
    return buf.getvalue()


def render_decisions_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(DECISION_LOG_COLUMNS)
    for row in rows:
        scores = row.get("scores") or {}
        flat = {
            "timestamp": row.get("timestamp"),
            "mint": row.get("mint"),
            "symbol": row.get("symbol"),
            "phase": row.get("phase"),
            "action": row.get("action"),
            "confidence": row.get("confidence"),
            "narrative_strength": scores.get("narrative_strength"),
            "momentum_quality": scores.get("momentum_quality"),
            "is_copycat_vamp": scores.get("is_copycat_vamp"),
            "approved": scores.get("approved"),
            "setup_type": scores.get("setup_type"),
            "leg2_score": scores.get("leg2_score"),
            "rationale": row.get("rationale"),
        }
        writer.writerow(["" if flat.get(col) is None else flat.get(col) for col in DECISION_LOG_COLUMNS])
    return buf.getvalue()


def _now_dt(now: Optional[datetime] = None) -> datetime:
    return now or datetime.now(timezone.utc)


class RepositoriesMixin:
    """Repository methods mixed into AgentDatabase (expects self._lock and self._conn)."""

    _lock: Any
    _conn: Any

    # --- Trades & Lifecycle Reconstruction ---
    def _insert_trade_locked(self, row: dict[str, Any]) -> None:
        self._conn.execute(
            """
            INSERT INTO trades (
                timestamp, mode, side, mint, symbol, in_amount, out_amount,
                sol_value, pnl_sol, pnl_pct, reason, tx_signature, rationale,
                strategy, triggering_wallets_json, opened_at,
                jupiter_price_impact_raw, pair_address, dex_id, tx_fee_sol, fee_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                row.get("timestamp") or _now_dt().isoformat(),
                row.get("mode", "paper"),
                row["side"],
                row["mint"],
                row.get("symbol", ""),
                int(row.get("in_amount") or 0),
                int(row.get("out_amount") or 0),
                float(row.get("sol_value") or 0.0),
                row.get("pnl_sol"),
                row.get("pnl_pct"),
                row.get("reason", ""),
                row.get("tx_signature"),
                row.get("rationale", ""),
                row.get("strategy", "SCALPER"),
                json.dumps(row.get("triggering_wallets") or []),
                row.get("opened_at"),
                row.get("jupiter_price_impact_raw"),
                row.get("pair_address"),
                row.get("dex_id"),
                row.get("tx_fee_sol"),
                row.get("fee_status", "UNKNOWN"),
            ],
        )

    def record_trade(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._insert_trade_locked(row)

    def _build_closed_lifecycles(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp, mode, side, mint, symbol, in_amount, out_amount,
                       sol_value, pnl_sol, pnl_pct, reason, tx_signature, rationale,
                       strategy, triggering_wallets_json, opened_at,
                       jupiter_price_impact_raw, pair_address, dex_id, tx_fee_sol, fee_status
                FROM trades
                ORDER BY id ASC
                """
            ).fetchall()

        buys_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        buys_by_mint_lifo: dict[str, list[dict[str, Any]]] = {}
        partials_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
        lifecycles: list[dict[str, Any]] = []

        for r in rows:
            item = {
                "id": r[0],
                "timestamp": r[1],
                "mode": r[2],
                "side": r[3],
                "mint": r[4],
                "symbol": r[5],
                "in_amount": int(r[6]),
                "out_amount": int(r[7]),
                "sol_value": float(r[8]),
                "pnl_sol": float(r[9]) if r[9] is not None else None,
                "pnl_pct": float(r[10]) if r[10] is not None else None,
                "reason": r[11],
                "tx_signature": r[12],
                "rationale": r[13] or "",
                "strategy": r[14] or "SCALPER",
                "triggering_wallets": json.loads(r[15]) if r[15] else [],
                "opened_at": r[16] or r[1],
                "jupiter_price_impact_raw": r[17],
                "pair_address": r[18],
                "dex_id": r[19],
                "tx_fee_sol": float(r[20]) if r[20] is not None else None,
                "fee_status": r[21] or "UNKNOWN",
            }
            key = (item["mint"], item["opened_at"])
            side = item["side"].upper()
            if side == "BUY":
                buys_by_key[key] = item
                buys_by_mint_lifo.setdefault(item["mint"], []).append(item)
            elif side == "PARTIAL_SELL":
                partials_by_key.setdefault(key, []).append(item)
            elif side == "SELL":
                buy_row = buys_by_key.pop(key, None)
                if buy_row is None and buys_by_mint_lifo.get(item["mint"]):
                    buy_row = buys_by_mint_lifo[item["mint"]].pop()
                partials = partials_by_key.pop(key, [])

                legs = ([buy_row] if buy_row else []) + partials + [item]
                fees_known = (
                    buy_row is not None
                    and all(
                        leg.get("fee_status") in ("PAPER_ASSUMED", "OBSERVED")
                        and leg.get("tx_fee_sol") is not None
                        for leg in legs
                    )
                )
                gross_known = (
                    buy_row is not None
                    and item["pnl_sol"] is not None
                    and all(p["pnl_sol"] is not None for p in partials)
                )

                entry_sol = float(buy_row["sol_value"]) if buy_row else None
                exit_sol = float(item["sol_value"]) + sum(float(p["sol_value"]) for p in partials)
                net_pnl_known = fees_known and gross_known

                if net_pnl_known and entry_sol and entry_sol > 0:
                    total_fees = sum(float(leg["tx_fee_sol"] or 0.0) for leg in legs)
                    net_pnl_sol = round(exit_sol - entry_sol - total_fees, 6)
                    net_pnl_pct = round((net_pnl_sol / entry_sol) * 100.0, 2)
                    fee_accounting_status = legs[-1]["fee_status"]
                else:
                    net_pnl_sol = None
                    net_pnl_pct = None
                    fee_accounting_status = "UNKNOWN"

                hold_sec = 0.0
                try:
                    t_open = datetime.fromisoformat(item["opened_at"])
                    t_close = datetime.fromisoformat(item["timestamp"])
                    hold_sec = max(0.0, (t_close - t_open).total_seconds())
                except Exception:
                    pass

                lifecycles.append(
                    {
                        "id": item["id"],
                        "timestamp": item["timestamp"],
                        "opened_at": item["opened_at"],
                        "mode": item["mode"],
                        "side": "SELL",
                        "mint": item["mint"],
                        "symbol": item["symbol"],
                        "strategy": item["strategy"],
                        "triggering_wallets": item["triggering_wallets"],
                        "entry_sol": round(entry_sol, 6) if entry_sol is not None else None,
                        "exit_sol": round(exit_sol, 6),
                        "sol_value": round(exit_sol, 6),
                        "pnl_sol": net_pnl_sol,
                        "pnl_pct": net_pnl_pct,
                        "net_pnl_known": net_pnl_known,
                        "fee_accounting_status": fee_accounting_status,
                        "partial_tp_taken": len(partials) > 0,
                        "hold_seconds": round(hold_sec, 1),
                        "reason": item["reason"],
                        "tx_signature": item["tx_signature"],
                        "rationale": item["rationale"],
                    }
                )

        lifecycles.reverse()
        return lifecycles[:limit]

    def get_recent_closed_trades(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._build_closed_lifecycles(limit=limit)

    def get_closed_trades_summary(self) -> dict[str, Any]:
        all_closed = self._build_closed_lifecycles(limit=10000)
        known = [t for t in all_closed if t["net_pnl_known"] and t["pnl_sol"] is not None]
        unknown_cnt = len(all_closed) - len(known)
        wins = sum(1 for t in known if t["pnl_sol"] > 0)
        losses = sum(1 for t in known if t["pnl_sol"] <= 0)
        win_rate = round((wins / len(known)) * 100.0, 2) if known else None
        net_pnl = round(sum(float(t["pnl_sol"]) for t in known), 6) if known else None
        return {
            "total_trades": len(all_closed),
            "known_trades": len(known),
            "unknown_trades": unknown_cnt,
            "wins": wins,
            "losses": losses,
            "win_rate_pct": win_rate,
            "win_rate_basis": "known_net_pnl" if known else "unknown",
            "net_pnl_sol": net_pnl,
        }

    # --- Cooldowns ---
    def set_cooldown(self, mint: str, *, minutes: float, reason: str, now: Optional[datetime] = None) -> None:
        expires = (_now_dt(now) + timedelta(minutes=minutes)).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cooldowns (mint, expires_at, reason)
                VALUES (?, ?, ?)
                ON CONFLICT (mint) DO UPDATE SET expires_at = excluded.expires_at, reason = excluded.reason
                """,
                [mint, expires, reason],
            )

    def is_on_cooldown(self, mint: str, *, now: Optional[datetime] = None) -> bool:
        now_iso = _now_dt(now).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM cooldowns WHERE mint = ? AND expires_at > ?",
                [mint, now_iso],
            ).fetchone()
            return row is not None

    def get_active_cooldowns(self, *, now: Optional[datetime] = None) -> list[dict[str, str]]:
        now_iso = _now_dt(now).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT mint, expires_at, reason FROM cooldowns WHERE expires_at > ? ORDER BY expires_at ASC",
                [now_iso],
            ).fetchall()
            return [{"mint": r[0], "expires_at": r[1], "reason": r[2]} for r in rows]

    # --- Decisions Log ---
    def log_decision(
        self,
        *,
        mint: str,
        symbol: str,
        phase: str,
        action: str,
        confidence: Optional[float],
        scores: dict[str, Any],
        rationale: str,
        now: Optional[datetime] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO decisions_log (timestamp, mint, symbol, phase, action, confidence, scores_json, rationale)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    _now_dt(now).isoformat(),
                    mint,
                    symbol,
                    phase,
                    action,
                    confidence,
                    json.dumps(scores),
                    rationale,
                ],
            )

    def get_recent_decisions(self, limit: int = 15) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT timestamp, mint, symbol, phase, action, confidence, scores_json, rationale
                FROM decisions_log
                ORDER BY id DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()
            return [
                {
                    "timestamp": r[0],
                    "mint": r[1],
                    "symbol": r[2],
                    "phase": r[3],
                    "action": r[4],
                    "confidence": r[5],
                    "scores": json.loads(r[6]) if r[6] else {},
                    "rationale": r[7],
                }
                for r in rows
            ]

    def get_latest_decisions_per_mint(self, limit: int = 25) -> list[dict[str, Any]]:
        """Return the latest decision row for each distinct (mint, phase), newest first."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT timestamp, mint, symbol, phase, action, confidence, scores_json, rationale
                FROM (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY mint, phase ORDER BY id DESC) AS rn
                    FROM decisions_log
                )
                WHERE rn = 1
                ORDER BY id DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()
            return [
                {
                    "timestamp": r[0],
                    "mint": r[1],
                    "symbol": r[2],
                    "phase": r[3],
                    "action": r[4],
                    "confidence": r[5],
                    "scores": json.loads(r[6]) if r[6] else {},
                    "rationale": r[7],
                }
                for r in rows
            ]

    # --- Active Watchlist ---
    def upsert_watchlist_entry(self, entry: dict[str, Any]) -> None:
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT pair_address, dex_id, peak_mc, low_mc, discovery_source,
                       safety_passed, safety_checked_at, added_at, entry_liquidity_usd, vamp_strikes
                FROM active_watchlist WHERE mint = ?
                """,
                [entry["mint"]],
            ).fetchone()

            cand = entry.get("candidate") or {}
            mc = float(cand.get("market_cap_usd") or 0.0)
            liq = float(cand.get("liquidity_usd") or 0.0)
            new_source = str(entry.get("discovery_source") or "DEXSCREENER").upper()

            if existing is not None:
                ex_pair, ex_dex, ex_peak, ex_low, ex_src, ex_safe, ex_safe_at, ex_added, ex_liq, ex_vamp = existing
                pair_address = ex_pair if ex_pair else (entry.get("pair_address") or "")
                dex_id = ex_dex if ex_dex else entry.get("dex_id")
                peak_mc = max(float(ex_peak or 0.0), mc)
                if float(ex_low or 0.0) > 0 and mc > 0:
                    low_mc = min(float(ex_low), mc)
                else:
                    low_mc = float(ex_low or 0.0) or mc
                ex_prio = _DISCOVERY_SOURCE_PRIORITY.get(str(ex_src or "").upper(), 0)
                new_prio = _DISCOVERY_SOURCE_PRIORITY.get(new_source, 0)
                discovery_source = new_source if new_prio >= ex_prio else str(ex_src)
                safety_passed = bool(entry["safety_passed"]) if "safety_passed" in entry else bool(ex_safe)
                safety_checked_at = entry.get("safety_checked_at") or ex_safe_at
                added_at = ex_added
                entry_liq = float(ex_liq or 0.0) or liq
                vamp_strikes = int(entry["vamp_strikes"]) if "vamp_strikes" in entry else int(ex_vamp or 0)
            else:
                pair_address = entry.get("pair_address") or ""
                dex_id = entry.get("dex_id")
                peak_mc = max(float(entry.get("peak_mc") or 0.0), mc)
                low_mc = float(entry.get("low_mc") or 0.0) or mc
                discovery_source = new_source
                safety_passed = bool(entry.get("safety_passed", False))
                safety_checked_at = entry.get("safety_checked_at")
                added_at = entry.get("added_at") or _now_dt().isoformat()
                entry_liq = float(entry.get("entry_liquidity_usd") or 0.0) or liq
                vamp_strikes = int(entry.get("vamp_strikes") or 0)

            self._conn.execute(
                """
                INSERT INTO active_watchlist (
                    mint, symbol, pair_address, dex_id, added_at, safety_passed, safety_checked_at,
                    entry_liquidity_usd, peak_mc, low_mc, leg2_score, leg2_breakdown_json,
                    vamp_strikes, rsi_5m, setup_type, scalper_eligible, dist_from_1h_high_pct,
                    discovery_source, jup_organic_score, jup_meta_json,
                    last_evaluated_at, latest_scores_json, candidate_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (mint) DO UPDATE SET
                    symbol = excluded.symbol,
                    pair_address = excluded.pair_address,
                    dex_id = excluded.dex_id,
                    safety_passed = excluded.safety_passed,
                    safety_checked_at = excluded.safety_checked_at,
                    entry_liquidity_usd = excluded.entry_liquidity_usd,
                    peak_mc = excluded.peak_mc,
                    low_mc = excluded.low_mc,
                    leg2_score = excluded.leg2_score,
                    leg2_breakdown_json = excluded.leg2_breakdown_json,
                    vamp_strikes = excluded.vamp_strikes,
                    rsi_5m = excluded.rsi_5m,
                    setup_type = excluded.setup_type,
                    scalper_eligible = excluded.scalper_eligible,
                    dist_from_1h_high_pct = excluded.dist_from_1h_high_pct,
                    discovery_source = excluded.discovery_source,
                    jup_organic_score = excluded.jup_organic_score,
                    jup_meta_json = excluded.jup_meta_json,
                    last_evaluated_at = excluded.last_evaluated_at,
                    latest_scores_json = excluded.latest_scores_json,
                    candidate_json = excluded.candidate_json
                """,
                [
                    entry["mint"],
                    entry.get("symbol", ""),
                    pair_address,
                    dex_id,
                    added_at,
                    safety_passed,
                    safety_checked_at,
                    entry_liq,
                    peak_mc,
                    low_mc,
                    float(entry.get("leg2_score") or 0.0),
                    json.dumps(entry["leg2_breakdown"]) if entry.get("leg2_breakdown") is not None else None,
                    vamp_strikes,
                    entry.get("rsi_5m"),
                    entry.get("setup_type") or "NONE",
                    bool(entry.get("scalper_eligible", False)),
                    entry.get("dist_from_1h_high_pct"),
                    discovery_source,
                    entry.get("jup_organic_score"),
                    json.dumps(entry["jup_meta"]) if entry.get("jup_meta") is not None else None,
                    entry.get("last_evaluated_at"),
                    json.dumps(entry["latest_scores"]) if entry.get("latest_scores") is not None else None,
                    json.dumps(cand),
                ],
            )

    def remove_from_watchlist(self, mint: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM active_watchlist WHERE mint = ?", [mint])

    def get_watchlist(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mint, symbol, pair_address, dex_id, added_at, safety_passed, safety_checked_at,
                       entry_liquidity_usd, peak_mc, low_mc, leg2_score, leg2_breakdown_json,
                       vamp_strikes, rsi_5m, setup_type, scalper_eligible, dist_from_1h_high_pct,
                       discovery_source, jup_organic_score, jup_meta_json,
                       last_evaluated_at, latest_scores_json, candidate_json
                FROM active_watchlist
                ORDER BY added_at ASC
                """
            ).fetchall()
            return [
                {
                    "mint": r[0],
                    "symbol": r[1],
                    "pair_address": r[2] or "",
                    "dex_id": r[3],
                    "added_at": r[4],
                    "safety_passed": bool(r[5]),
                    "safety_checked_at": r[6],
                    "entry_liquidity_usd": float(r[7] or 0.0),
                    "peak_mc": float(r[8] or 0.0),
                    "low_mc": float(r[9] or 0.0),
                    "leg2_score": float(r[10] or 0.0),
                    "leg2_breakdown": json.loads(r[11]) if r[11] else None,
                    "vamp_strikes": int(r[12] or 0),
                    "rsi_5m": r[13],
                    "setup_type": r[14] or "NONE",
                    "scalper_eligible": bool(r[15]),
                    "dist_from_1h_high_pct": r[16],
                    "discovery_source": r[17] or "DEXSCREENER",
                    "jup_organic_score": r[18],
                    "jup_meta": json.loads(r[19]) if r[19] else None,
                    "last_evaluated_at": r[20],
                    "latest_scores": json.loads(r[21]) if r[21] else None,
                    "candidate": json.loads(r[22]) if r[22] else {},
                }
                for r in rows
            ]

    # --- Action Log ---
    def log_action(self, **fields: Any) -> None:
        with self._lock:
            row = dict(fields)
            row.setdefault("timestamp_utc", _now_dt().isoformat())
            row.setdefault("bot", "solana_meme")
            row.setdefault("mode", "paper")
            row.setdefault("unit", "SOL")

            if row.get("sol_equity") is None or row.get("daily_realized_sol") is None:
                st_row = self._conn.execute(
                    "SELECT sol_balance, daily_pnl_sol, daily_start_sol FROM agent_state WHERE id = 1"
                ).fetchone()
                if st_row:
                    row.setdefault("sol_equity", round(float(st_row[0]), 6))
                    row.setdefault("daily_realized_sol", round(float(st_row[1]), 6))
                    if row.get("circuit_breaker") is None:
                        start = float(st_row[2] or 0.0)
                        row["circuit_breaker"] = bool(start > 0 and (-float(st_row[1]) / start) >= 0.20)

            cols = ACTION_LOG_COLUMNS
            placeholders = ", ".join("?" for _ in cols)
            values = [row.get(c) for c in cols]
            self._conn.execute(
                f"INSERT INTO action_log ({', '.join(cols)}) VALUES ({placeholders})",
                values,
            )

    def get_action_log(
        self,
        *,
        limit: int = 1000,
        actions: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        cols_sql = ", ".join(ACTION_LOG_COLUMNS)
        with self._lock:
            if actions:
                placeholders = ", ".join("?" for _ in actions)
                rows = self._conn.execute(
                    f"SELECT {cols_sql} FROM action_log WHERE action IN ({placeholders}) ORDER BY id DESC LIMIT ?",
                    [*actions, limit],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT {cols_sql} FROM action_log ORDER BY id DESC LIMIT ?",
                    [limit],
                ).fetchall()
            return [dict(zip(ACTION_LOG_COLUMNS, r)) for r in rows]

    # --- Order Intents (Live Durability) ---
    def create_order_intent(self, intent: dict[str, Any]) -> None:
        now_iso = _now_dt().isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO order_intents (
                    intent_id, reservation_id, lane, mint, symbol, pair_address, dex_id,
                    side, strategy, router, order_mode, jupiter_request_id, tx_signature,
                    last_valid_block_height, expire_at, input_mint, output_mint,
                    amount_atomic, expected_out_amount, other_amount_threshold,
                    token_decimals, taker_pubkey, reserved_sol, status, error_detail,
                    order_snapshot_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    intent["intent_id"],
                    intent.get("reservation_id"),
                    intent["lane"],
                    intent["mint"],
                    intent.get("symbol", ""),
                    intent.get("pair_address"),
                    intent.get("dex_id"),
                    intent["side"],
                    intent.get("strategy", "SCALPER"),
                    intent.get("router"),
                    intent.get("order_mode"),
                    intent.get("jupiter_request_id"),
                    intent.get("tx_signature"),
                    intent.get("last_valid_block_height"),
                    intent.get("expire_at"),
                    intent["input_mint"],
                    intent["output_mint"],
                    int(intent["amount_atomic"]),
                    intent.get("expected_out_amount"),
                    intent.get("other_amount_threshold"),
                    intent.get("token_decimals"),
                    intent.get("taker_pubkey"),
                    float(intent.get("reserved_sol") or 0.0),
                    intent.get("status", "PREPARED"),
                    intent.get("error_detail"),
                    json.dumps(intent.get("order_snapshot") or {}),
                    now_iso,
                    now_iso,
                ],
            )

    def transition_order_intent(
        self,
        intent_id: str,
        *,
        status: str,
        tx_signature: Optional[str] = None,
        error_detail: Optional[str] = None,
        order_snapshot: Optional[dict[str, Any]] = None,
    ) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT status, order_snapshot_json FROM order_intents WHERE intent_id = ?",
                [intent_id],
            ).fetchone()
            if row is None or row[0] in ("RECONCILED", "FAILED"):
                return False
            snap_json = json.dumps(order_snapshot) if order_snapshot is not None else row[1]
            self._conn.execute(
                """
                UPDATE order_intents
                SET status = ?,
                    tx_signature = COALESCE(?, tx_signature),
                    error_detail = COALESCE(?, error_detail),
                    order_snapshot_json = ?,
                    updated_at = ?
                WHERE intent_id = ?
                """,
                [status, tx_signature, error_detail, snap_json, _now_dt().isoformat(), intent_id],
            )
            return True

    def get_unresolved_order_intents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT intent_id, reservation_id, lane, mint, symbol, pair_address, dex_id,
                       side, strategy, router, order_mode, jupiter_request_id, tx_signature,
                       last_valid_block_height, expire_at, input_mint, output_mint,
                       amount_atomic, expected_out_amount, other_amount_threshold,
                       token_decimals, taker_pubkey, reserved_sol, status, error_detail,
                       order_snapshot_json, created_at, updated_at
                FROM order_intents
                WHERE status IN ('PREPARED', 'SUBMITTED', 'UNRESOLVED', 'SETTLEMENT_PENDING_PERSISTENCE')
                ORDER BY created_at ASC
                """
            ).fetchall()
            cols = [
                "intent_id", "reservation_id", "lane", "mint", "symbol", "pair_address", "dex_id",
                "side", "strategy", "router", "order_mode", "jupiter_request_id", "tx_signature",
                "last_valid_block_height", "expire_at", "input_mint", "output_mint",
                "amount_atomic", "expected_out_amount", "other_amount_threshold",
                "token_decimals", "taker_pubkey", "reserved_sol", "status", "error_detail",
                "order_snapshot_json", "created_at", "updated_at",
            ]
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(zip(cols, r))
                d["order_snapshot"] = json.loads(d.pop("order_snapshot_json") or "{}")
                out.append(d)
            return out

    # --- Whale Events, Signals, Roster, Decisions & Fast-Track Triggers ---
    def record_whale_event(
        self,
        *,
        signature: str,
        wallet: str,
        mint: str,
        side: str,
        sol_amount: float,
        token_amount: float,
        timestamp_utc: str,
    ) -> bool:
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM whale_events WHERE signature = ?",
                [signature],
            ).fetchone()
            if exists is not None:
                return False
            self._conn.execute(
                """
                INSERT INTO whale_events (signature, wallet, mint, side, sol_amount, token_amount, timestamp_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [signature, wallet, mint, side.upper(), float(sol_amount), float(token_amount), timestamp_utc],
            )
            return True

    def recompute_whale_signals(
        self,
        mints: list[str],
        *,
        ttl_minutes: float = 30.0,
        now: Optional[datetime] = None,
    ) -> None:
        cutoff = (_now_dt(now) - timedelta(minutes=ttl_minutes)).isoformat()
        with self._lock:
            for mint in set(mints):
                row = self._conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN side = 'BUY' THEN 1 ELSE 0 END) AS buy_cnt,
                        COUNT(DISTINCT CASE WHEN side = 'BUY' THEN wallet END) AS uniq_w,
                        COALESCE(SUM(CASE WHEN side = 'BUY' THEN sol_amount ELSE 0 END), 0.0) AS sol_spent,
                        SUM(CASE WHEN side = 'SELL' THEN 1 ELSE 0 END) AS sell_cnt,
                        MAX(timestamp_utc) AS last_seen
                    FROM whale_events
                    WHERE mint = ? AND timestamp_utc >= ?
                    """,
                    [mint, cutoff],
                ).fetchone()
                if row and row[4] is not None:
                    self._conn.execute(
                        """
                        INSERT INTO whale_signals (mint, buy_count, unique_whales, total_sol_spent, sell_count, last_seen_utc)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT (mint) DO UPDATE SET
                            buy_count = excluded.buy_count,
                            unique_whales = excluded.unique_whales,
                            total_sol_spent = excluded.total_sol_spent,
                            sell_count = excluded.sell_count,
                            last_seen_utc = excluded.last_seen_utc
                        """,
                        [mint, int(row[0] or 0), int(row[1] or 0), round(float(row[2] or 0.0), 6), int(row[3] or 0), row[4]],
                    )

    def get_active_whale_signals(
        self,
        *,
        ttl_minutes: float = 30.0,
        min_buys: int = 1,
        now: Optional[datetime] = None,
    ) -> dict[str, dict[str, Any]]:
        cutoff = (_now_dt(now) - timedelta(minutes=ttl_minutes)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mint, buy_count, unique_whales, total_sol_spent, sell_count, last_seen_utc
                FROM whale_signals
                WHERE last_seen_utc >= ? AND buy_count >= ?
                ORDER BY unique_whales DESC, total_sol_spent DESC
                """,
                [cutoff, min_buys],
            ).fetchall()
            return {
                r[0]: {
                    "mint": r[0],
                    "buy_count": int(r[1]),
                    "unique_whales": int(r[2]),
                    "total_sol_spent": round(float(r[3]), 4),
                    "sell_count": int(r[4]),
                    "last_seen_utc": r[5],
                }
                for r in rows
            }

    def get_recent_whale_events(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT signature, wallet, mint, side, sol_amount, token_amount, timestamp_utc
                FROM whale_events
                ORDER BY timestamp_utc DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()
            return [
                {
                    "signature": r[0],
                    "wallet": r[1],
                    "mint": r[2],
                    "side": r[3],
                    "sol_amount": round(float(r[4]), 4),
                    "token_amount": float(r[5]),
                    "timestamp_utc": r[6],
                }
                for r in rows
            ]

    def get_whale_today_stats(self, *, now: Optional[datetime] = None) -> tuple[int, float]:
        day_start = _now_dt(now).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(sol_amount), 0.0) FROM whale_events WHERE timestamp_utc >= ?",
                [day_start],
            ).fetchone()
            return (int(row[0] or 0), round(float(row[1] or 0.0), 4)) if row else (0, 0.0)

    def get_whale_roster_stats(
        self,
        wallets: list[str],
        *,
        window_hours: int = 24,
        now: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        cutoff = (_now_dt(now) - timedelta(hours=window_hours)).isoformat()
        out: list[dict[str, Any]] = []
        with self._lock:
            for w in wallets:
                agg = self._conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN side = 'BUY' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN side = 'SELL' THEN 1 ELSE 0 END),
                        COALESCE(SUM(sol_amount), 0.0)
                    FROM whale_events
                    WHERE wallet = ? AND timestamp_utc >= ?
                    """,
                    [w, cutoff],
                ).fetchone()
                last = self._conn.execute(
                    """
                    SELECT side, mint, sol_amount, timestamp_utc
                    FROM whale_events
                    WHERE wallet = ?
                    ORDER BY timestamp_utc DESC
                    LIMIT 1
                    """,
                    [w],
                ).fetchone()
                out.append(
                    {
                        "wallet": w,
                        "buys_24h": int((agg[0] if agg else 0) or 0),
                        "sells_24h": int((agg[1] if agg else 0) or 0),
                        "sol_volume_24h": round(float((agg[2] if agg else 0.0) or 0.0), 4),
                        "last_side": last[0] if last else None,
                        "last_mint": last[1] if last else None,
                        "last_sol": round(float(last[2]), 4) if last else None,
                        "last_active_utc": last[3] if last else None,
                    }
                )
        return out

    def set_whale_decision(
        self,
        mint: str,
        *,
        status: str,
        reason: str,
        breakout_telemetry: Optional[dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> None:
        bt_json = json.dumps(breakout_telemetry) if breakout_telemetry is not None else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO whale_decisions (mint, status, reason, updated_at, breakout_telemetry_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (mint) DO UPDATE SET
                    status = excluded.status,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at,
                    breakout_telemetry_json = COALESCE(excluded.breakout_telemetry_json, whale_decisions.breakout_telemetry_json)
                """,
                [mint, status, reason, _now_dt(now).isoformat(), bt_json],
            )

    def get_whale_decisions(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT mint, status, reason, updated_at, breakout_telemetry_json FROM whale_decisions"
            ).fetchall()
            return {
                r[0]: {
                    "mint": r[0],
                    "status": r[1],
                    "reason": r[2],
                    "updated_at": r[3],
                    "breakout_telemetry": json.loads(r[4]) if r[4] else None,
                }
                for r in rows
            }

    def get_whale_fast_track_triggers(
        self,
        *,
        min_unique_wallets: int = 2,
        min_solo_buy_sol: float = 1.5,
        max_age_seconds: float = 60.0,
        confluence_window_minutes: float = 5.0,
        now: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        now_dt = _now_dt(now)
        window_cutoff = (now_dt - timedelta(minutes=confluence_window_minutes)).isoformat()
        fresh_cutoff = (now_dt - timedelta(seconds=max_age_seconds)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mint, wallet, sol_amount, timestamp_utc
                FROM whale_events
                WHERE side = 'BUY' AND timestamp_utc >= ?
                ORDER BY timestamp_utc DESC
                """,
                [window_cutoff],
            ).fetchall()

        by_mint: dict[str, list[tuple[str, float, str]]] = {}
        for mint, wallet, sol_amt, ts in rows:
            by_mint.setdefault(mint, []).append((wallet, float(sol_amt), ts))

        triggers: list[dict[str, Any]] = []
        for mint, evs in by_mint.items():
            latest_ts = max(ts for _, _, ts in evs)
            if latest_ts < fresh_cutoff:
                continue
            unique_wallets = list(dict.fromkeys(w for w, _, _ in evs))
            total_sol = round(sum(s for _, s, _ in evs), 4)
            solo_fresh = [s for _, s, ts in evs if ts >= fresh_cutoff and s >= min_solo_buy_sol]

            if len(unique_wallets) >= min_unique_wallets:
                trig_type = "CONFLUENCE"
            elif solo_fresh:
                trig_type = "SOLO"
            else:
                continue

            triggers.append(
                {
                    "mint": mint,
                    "trigger_type": trig_type,
                    "triggering_wallets": unique_wallets,
                    "unique_wallets": len(unique_wallets),
                    "total_sol": total_sol,
                    "latest_buy_utc": latest_ts,
                }
            )

        triggers.sort(key=lambda t: (t["trigger_type"] == "CONFLUENCE", t["total_sol"]), reverse=True)
        return triggers

    # --- X Discovery ---
    def count_x_tweets_today(self, *, now: Optional[datetime] = None) -> int:
        day_start = _now_dt(now).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM x_seen_tweets WHERE fetched_at_utc >= ?",
                [day_start],
            ).fetchone()
            return int(row[0] or 0) if row else 0

    def record_x_tweet(
        self,
        *,
        tweet_id: str,
        author_username: str,
        author_followers: int,
        like_count: int,
        text: str,
        extracted_mints: list[str],
        now: Optional[datetime] = None,
    ) -> bool:
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM x_seen_tweets WHERE tweet_id = ?",
                [tweet_id],
            ).fetchone()
            if exists is not None:
                return False
            self._conn.execute(
                """
                INSERT INTO x_seen_tweets (tweet_id, fetched_at_utc, author_username, author_followers, like_count, text, extracted_mints)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    tweet_id,
                    _now_dt(now).isoformat(),
                    author_username,
                    int(author_followers),
                    int(like_count),
                    text,
                    json.dumps(extracted_mints),
                ],
            )
            return True

    def upsert_social_signal(
        self,
        *,
        mint: str,
        mention_count: int,
        unique_authors: int,
        total_likes: int,
        top_snippets: list[dict[str, Any]],
        last_seen_utc: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO social_signals (mint, mention_count, unique_authors, total_likes, top_snippets_json, last_seen_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (mint) DO UPDATE SET
                    mention_count = excluded.mention_count,
                    unique_authors = excluded.unique_authors,
                    total_likes = excluded.total_likes,
                    top_snippets_json = excluded.top_snippets_json,
                    last_seen_utc = excluded.last_seen_utc
                """,
                [mint, mention_count, unique_authors, total_likes, json.dumps(top_snippets[:5]), last_seen_utc],
            )

    def get_active_social_signals(
        self,
        *,
        ttl_minutes: float = 60.0,
        now: Optional[datetime] = None,
    ) -> dict[str, dict[str, Any]]:
        cutoff = (_now_dt(now) - timedelta(minutes=ttl_minutes)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mint, mention_count, unique_authors, total_likes, top_snippets_json, last_seen_utc
                FROM social_signals
                WHERE last_seen_utc >= ?
                """,
                [cutoff],
            ).fetchall()
            return {
                r[0]: {
                    "mint": r[0],
                    "mention_count": int(r[1]),
                    "unique_authors": int(r[2]),
                    "total_likes": int(r[3]),
                    "top_snippets": json.loads(r[4]) if r[4] else [],
                    "last_seen_utc": r[5],
                }
                for r in rows
            }

    def set_x_last_poll_utc(self, ts_iso: Optional[str] = None) -> None:
        val = ts_iso or _now_dt().isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO x_worker_state (id, last_poll_utc) VALUES (1, ?)
                ON CONFLICT (id) DO UPDATE SET last_poll_utc = excluded.last_poll_utc
                """,
                [val],
            )

    def get_x_last_poll_utc(self) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT last_poll_utc FROM x_worker_state WHERE id = 1").fetchone()
            return row[0] if row else None

    # --- Candidate Outcomes ---
    def upsert_candidate_outcome(self, row: dict[str, Any]) -> None:
        cols = OUTCOME_COLUMNS
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "id")
        values = [row.get(c) for c in cols]
        with self._lock:
            self._conn.execute(
                f"INSERT INTO candidate_outcomes ({', '.join(cols)}) VALUES ({placeholders}) "
                f"ON CONFLICT (id) DO UPDATE SET {updates}",
                values,
            )

    def get_recent_outcomes(self, limit: int = 2000) -> list[dict[str, Any]]:
        cols_sql = ", ".join(OUTCOME_COLUMNS)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {cols_sql} FROM candidate_outcomes ORDER BY discovered_at DESC LIMIT ?",
                [limit],
            ).fetchall()
            return [dict(zip(OUTCOME_COLUMNS, r)) for r in rows]
