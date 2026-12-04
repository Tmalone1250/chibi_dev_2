"""Typed DuckDB repositories and CSV exporters mixed into AgentDatabase."""

from __future__ import annotations

import csv
import io
import json
import uuid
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
    "quote_requested_at",
    "quote_responded_at",
    "breach_observed_at",
    "decision_at",
    "queued_at",
    "execution_completed_at",
    "quote_age_s",
    "trigger_to_quote_ms",
    "execution_delay_ms",
    "quote_deterioration_sol",
    "monitor_tick_id",
]

MONITOR_TICK_COLUMNS: list[str] = [
    "tick_id",
    "scheduled_at",
    "started_at",
    "completed_at",
    "inter_tick_interval_s",
    "scheduling_drift_s",
    "mint",
    "symbol",
    "opened_at",
    "valuation_source",
    "valuation_age_s",
    "observed_sol_value",
    "gross_pnl_pct",
    "est_net_pnl_pct",
    "mfe_pct",
    "mae_pct",
    "effective_sl_pct",
    "trail_armed",
    "trail_pullback_pct",
    "breakeven_armed",
    "exit_triggered",
    "exit_reason",
    "threshold_breached",
    "breach_observed_at",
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
    "vamp_mode",
    "vamp_classification",
    "vamp_evidence_status",
    "from_narrative_cache",
    "assessment_id",
    "assessed_at",
    "model_id",
    "assessment_source",
    "cache_age_seconds",
    "approved",
    "entry_eligible",
    "entry_reason",
    "blocking_reasons",
    "advisory_flags",
    "execution_attempted",
    "execution_outcome",
    "setup_type",
    "leg2_score",
    "rationale",
    "local_rationale_summary",
    "returned_scores_json",
    "eligibility_gates_json",
    "submitted_questions_json",
    "supplied_context_json",
    "local_opportunity_signal_json",
    "reassessment_reason",
]

DISCOVERY_TELEMETRY_COLUMNS: list[str] = [
    "id",
    "timestamp_utc",
    "mint",
    "symbol",
    "discovery_source",
    "stage",
    "disposition",
    "reason",
    "mc_usd",
    "liq_usd",
    "vol_1h_usd",
    "pool_age_seconds",
    "rank_score",
    "provenance",
    "thresholds_json",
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
        blocking = scores.get("blocking_reasons") or []
        advisories = scores.get("advisory_flags") or []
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
            "vamp_mode": scores.get("vamp_mode"),
            "vamp_classification": scores.get("vamp_classification"),
            "vamp_evidence_status": scores.get("vamp_evidence_status"),
            "from_narrative_cache": scores.get("from_narrative_cache"),
            "assessment_id": scores.get("assessment_id"),
            "assessed_at": scores.get("assessed_at"),
            "model_id": scores.get("model_id"),
            "assessment_source": scores.get("assessment_source"),
            "cache_age_seconds": scores.get("cache_age_seconds"),
            "approved": scores.get("approved"),
            "entry_eligible": scores.get("entry_eligible"),
            "entry_reason": scores.get("entry_reason"),
            "blocking_reasons": " | ".join(str(x) for x in blocking) if isinstance(blocking, list) else blocking,
            "advisory_flags": " | ".join(str(x) for x in advisories) if isinstance(advisories, list) else advisories,
            "execution_attempted": scores.get("execution_attempted"),
            "execution_outcome": scores.get("execution_outcome"),
            "setup_type": scores.get("setup_type"),
            "leg2_score": scores.get("leg2_score"),
            "rationale": row.get("rationale"),
            "local_rationale_summary": scores.get("local_rationale_summary"),
            "returned_scores_json": json.dumps(scores.get("returned_scores"), separators=(",", ":"))
            if scores.get("returned_scores") is not None
            else "",
            "eligibility_gates_json": json.dumps(scores.get("eligibility_gates"), separators=(",", ":"))
            if scores.get("eligibility_gates") is not None
            else "",
            "submitted_questions_json": json.dumps(scores.get("submitted_questions"), separators=(",", ":"))
            if scores.get("submitted_questions") is not None
            else "",
            "supplied_context_json": json.dumps(scores.get("supplied_context"), separators=(",", ":"))
            if scores.get("supplied_context") is not None
            else "",
            "local_opportunity_signal_json": json.dumps(
                scores.get("local_opportunity_signal"), separators=(",", ":")
            )
            if scores.get("local_opportunity_signal") is not None
            else "",
            "reassessment_reason": scores.get("reassessment_reason"),
        }
        writer.writerow(["" if flat.get(col) is None else flat.get(col) for col in DECISION_LOG_COLUMNS])
    return buf.getvalue()


def render_discovery_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(DISCOVERY_TELEMETRY_COLUMNS)
    for row in rows:
        writer.writerow(["" if row.get(col) is None else row.get(col) for col in DISCOVERY_TELEMETRY_COLUMNS])
    return buf.getvalue()


def classify_confidence_band(confidence: Optional[float]) -> Optional[str]:
    """Bucket entry recommendation confidence into standard analysis bands."""
    if confidence is None:
        return None
    pct = float(confidence) * 100.0
    if pct >= 90.0:
        return "90-100%"
    if pct >= 80.0:
        return "80-89%"
    if pct >= 70.0:
        return "70-79%"
    if pct >= 65.0:
        return "65-69%"
    return "<65%"


def _now_dt(now: Optional[datetime] = None) -> datetime:
    return now or datetime.now(timezone.utc)


class RepositoriesMixin:
    """Repository methods mixed into AgentDatabase (expects self._lock and self._conn)."""

    _lock: Any
    _conn: Any

    # --- Trades & Lifecycle Reconstruction ---
    def _insert_trade_locked(self, row: dict[str, Any]) -> None:
        e_conf = row.get("entry_confidence")
        band = row.get("confidence_band") or classify_confidence_band(e_conf)
        self._conn.execute(
            """
            INSERT INTO trades (
                timestamp, mode, side, mint, symbol, in_amount, out_amount,
                sol_value, pnl_sol, pnl_pct, reason, tx_signature, rationale,
                strategy, triggering_wallets_json, opened_at,
                jupiter_price_impact_raw, pair_address, dex_id, tx_fee_sol, fee_status,
                entry_origin, exit_origin,
                entry_confidence, entry_assessment_source, entry_assessed_at, confidence_band
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                str(row.get("entry_origin") or "AI").upper(),
                str(row.get("exit_origin") or "AI").upper(),
                float(e_conf) if e_conf is not None else None,
                row.get("entry_assessment_source"),
                row.get("entry_assessed_at"),
                band,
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
                       jupiter_price_impact_raw, pair_address, dex_id, tx_fee_sol, fee_status,
                       entry_origin, exit_origin,
                       entry_confidence, entry_assessment_source, entry_assessed_at, confidence_band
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
                "entry_origin": (r[22] or "AI").upper(),
                "exit_origin": (r[23] or "AI").upper(),
                "entry_confidence": float(r[24]) if r[24] is not None else None,
                "entry_assessment_source": r[25],
                "entry_assessed_at": r[26],
                "confidence_band": r[27],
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

                entry_origin = (buy_row.get("entry_origin") if buy_row else None) or item.get("entry_origin") or "AI"
                raw_exit_origin = item.get("exit_origin") or "AI"
                reason_up = str(item["reason"] or "").upper()
                if raw_exit_origin == "MANUAL" or reason_up.startswith("MANUAL_") or reason_up.startswith("OPERATOR_"):
                    exit_origin = "MANUAL"
                    exit_category = "MANUAL"
                elif raw_exit_origin == "PROTECTIVE" or any(
                    k in reason_up for k in ("HARD_STOP", "EXODUS", "STOP_LOSS", "BREAKEVEN", "TRAILING")
                ):
                    exit_origin = "AI"
                    exit_category = "PROTECTIVE"
                else:
                    exit_origin = "AI"
                    exit_category = "AI_DISCRETIONARY"

                attribution = f"{entry_origin}_ENTRY / {exit_origin}_EXIT"
                mixed_management = any(p.get("exit_origin") != raw_exit_origin for p in partials)
                buy_reason_str = str((buy_row or {}).get("reason") or "")
                cooldown_overridden = "COOLDOWN_OVERRIDE:" in buy_reason_str
                low_volume_advisory = "LOW_VOLUME_1H_ADVISORY" in buy_reason_str
                cooldown_override_reason = None
                if cooldown_overridden:
                    idx_co = buy_reason_str.find("COOLDOWN_OVERRIDE:")
                    seg = buy_reason_str[idx_co + len("COOLDOWN_OVERRIDE:") :]
                    cooldown_override_reason = seg.split("]")[0].strip()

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
                        "entry_origin": entry_origin,
                        "exit_origin": exit_origin,
                        "exit_category": exit_category,
                        "attribution": attribution,
                        "mixed_management": mixed_management,
                        "cooldown_overridden": cooldown_overridden,
                        "cooldown_override_reason": cooldown_override_reason,
                        "low_volume_advisory": low_volume_advisory,
                        "entry_confidence": (buy_row or {}).get("entry_confidence"),
                        "entry_assessment_source": (buy_row or {}).get("entry_assessment_source"),
                        "entry_assessed_at": (buy_row or {}).get("entry_assessed_at"),
                        "confidence_band": (buy_row or {}).get("confidence_band")
                        or classify_confidence_band((buy_row or {}).get("entry_confidence")),
                        "partial_exit_legs": [
                            {
                                "timestamp": p["timestamp"],
                                "sol_value": p["sol_value"],
                                "pnl_sol": p["pnl_sol"],
                                "reason": p["reason"],
                                "exit_origin": p.get("exit_origin", "AI"),
                            }
                            for p in partials
                        ],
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

    def get_closed_trades_page(self, *, limit: int = 500, offset: int = 0) -> dict[str, Any]:
        """Return paginated closed-trade lifecycles for lossless incremental archival."""
        all_closed = self._build_closed_lifecycles(limit=100_000)
        total = len(all_closed)
        safe_offset = max(0, int(offset))
        safe_limit = max(1, int(limit))
        page = all_closed[safe_offset : safe_offset + safe_limit]
        return {
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
            "has_more": (safe_offset + len(page)) < total,
            "trades": page,
        }

    def get_closed_trades_summary(self, *, ai_only: bool = False) -> dict[str, Any]:
        all_closed = self._build_closed_lifecycles(limit=10000)
        if ai_only:
            all_closed = [
                t
                for t in all_closed
                if t.get("entry_origin") == "AI"
                and t.get("exit_origin") == "AI"
                and not t.get("mixed_management")
            ]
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
            "scope": "ai_only" if ai_only else "combined",
        }

    # --- Cooldowns ---
    @staticmethod
    def is_vampire_strategy_cooldown(reason: str) -> bool:
        """Return True for discretionary vampire strategy cooldowns (VAMP_2_STRIKES, HIGH_VAMP)."""
        up = str(reason or "").strip().upper()
        return up in ("VAMP_2_STRIKES", "HIGH_VAMP") or up.startswith("VAMP_")

    @staticmethod
    def is_strategy_cooldown_override_eligible(reason: str) -> bool:
        """Return True for discretionary strategy cooldowns; False for mandatory safety vetoes."""
        up = str(reason or "").strip().upper()
        if not up:
            return False
        veto_prefixes = (
            "SAFETY:",
            "SAFETY_REJECT",
            "E4E_SAFETY",
            "E4E_JUPITER_IS_SUS",
            "JUPITER_IS_SUS",
            "RUG",
            "HONEYPOT",
            "FREEZE_AUTH",
            "MINT_AUTH",
            "SCAM",
            "MALICIOUS",
        )
        return not any(up.startswith(p) or p in up for p in veto_prefixes)

    def set_cooldown(self, mint: str, *, minutes: float, reason: str, now: Optional[datetime] = None) -> None:
        now_dt = _now_dt(now)
        created = now_dt.isoformat()
        expires = (now_dt + timedelta(minutes=minutes)).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cooldowns (mint, expires_at, reason, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (mint) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    reason = excluded.reason,
                    created_at = excluded.created_at
                """,
                [mint, expires, reason, created],
            )

    def get_cooldown_detail(
        self,
        mint: str,
        *,
        now: Optional[datetime] = None,
        vampire_mode: str = "ENFORCED",
    ) -> Optional[dict[str, Any]]:
        now_dt = _now_dt(now)
        now_iso = now_dt.isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT mint, expires_at, reason, created_at FROM cooldowns WHERE mint = ? AND expires_at > ?",
                [mint, now_iso],
            ).fetchone()
        if row is None:
            return None
        expires_at = str(row[1])
        reason = str(row[2] or "")
        created_at = row[3]
        try:
            exp_dt = datetime.fromisoformat(expires_at)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            rem_sec = max(0.0, (exp_dt - now_dt).total_seconds())
        except Exception:
            rem_sec = 0.0
        eligible = self.is_strategy_cooldown_override_eligible(reason)
        is_vamp_cd = self.is_vampire_strategy_cooldown(reason)
        advisory_non_blocking = is_vamp_cd and str(vampire_mode or "ADVISORY").upper() != "ENFORCED"
        return {
            "mint": str(row[0]),
            "created_at": created_at,
            "expires_at": expires_at,
            "reason": reason,
            "remaining_seconds": round(rem_sec, 1),
            "override_eligible": eligible,
            "advisory_non_blocking": advisory_non_blocking,
            "category": "ADVISORY_VAMP" if advisory_non_blocking else ("STRATEGY" if eligible else "SAFETY_VETO"),
        }

    def is_on_cooldown(
        self,
        mint: str,
        *,
        now: Optional[datetime] = None,
        ignore_vampire_cooldowns: bool = False,
    ) -> bool:
        now_iso = _now_dt(now).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT reason FROM cooldowns WHERE mint = ? AND expires_at > ?",
                [mint, now_iso],
            ).fetchone()
            if row is None:
                return False
            if ignore_vampire_cooldowns and self.is_vampire_strategy_cooldown(str(row[0] or "")):
                return False
            return True

    def get_active_cooldowns(
        self,
        *,
        now: Optional[datetime] = None,
        vampire_mode: str = "ENFORCED",
    ) -> list[dict[str, Any]]:
        now_dt = _now_dt(now)
        now_iso = now_dt.isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT mint, expires_at, reason, created_at FROM cooldowns WHERE expires_at > ? ORDER BY expires_at ASC",
                [now_iso],
            ).fetchall()
        out: list[dict[str, Any]] = []
        vmode = str(vampire_mode or "ADVISORY").upper()
        for r in rows:
            expires_at = str(r[1])
            reason = str(r[2] or "")
            created_at = r[3]
            try:
                exp_dt = datetime.fromisoformat(expires_at)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                rem_sec = max(0.0, (exp_dt - now_dt).total_seconds())
            except Exception:
                rem_sec = 0.0
            eligible = self.is_strategy_cooldown_override_eligible(reason)
            is_vamp_cd = self.is_vampire_strategy_cooldown(reason)
            advisory_non_blocking = is_vamp_cd and vmode != "ENFORCED"
            out.append(
                {
                    "mint": str(r[0]),
                    "created_at": created_at,
                    "expires_at": expires_at,
                    "reason": reason,
                    "remaining_seconds": round(rem_sec, 1),
                    "override_eligible": eligible,
                    "advisory_non_blocking": advisory_non_blocking,
                    "category": "ADVISORY_VAMP" if advisory_non_blocking else ("STRATEGY" if eligible else "SAFETY_VETO"),
                }
            )
        return out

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

    def update_decision_execution_outcome(
        self,
        assessment_id: str,
        *,
        mint: Optional[str] = None,
        execution_attempted: bool,
        execution_outcome: str,
    ) -> None:
        """Update execution_attempted and execution_outcome on the matching decisions_log & watchlist rows."""
        if not assessment_id:
            return
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, scores_json FROM decisions_log
                WHERE scores_json LIKE ?
                ORDER BY id DESC
                LIMIT 5
                """,
                [f'%"assessment_id": "{assessment_id}"%'],
            ).fetchall()
            for row_id, scores_raw in rows:
                try:
                    sc = json.loads(scores_raw) if scores_raw else {}
                except Exception:
                    continue
                if sc.get("assessment_id") != assessment_id:
                    continue
                sc["execution_attempted"] = bool(execution_attempted)
                sc["execution_outcome"] = str(execution_outcome)
                self._conn.execute(
                    "UPDATE decisions_log SET scores_json = ? WHERE id = ?",
                    [json.dumps(sc), row_id],
                )
            if mint:
                wl_row = self._conn.execute(
                    "SELECT latest_scores_json FROM active_watchlist WHERE mint = ?",
                    [mint],
                ).fetchone()
                if wl_row and wl_row[0]:
                    try:
                        wsc = json.loads(wl_row[0])
                        if isinstance(wsc, dict) and wsc.get("assessment_id") == assessment_id:
                            wsc["execution_attempted"] = bool(execution_attempted)
                            wsc["execution_outcome"] = str(execution_outcome)
                            self._conn.execute(
                                "UPDATE active_watchlist SET latest_scores_json = ? WHERE mint = ?",
                                [json.dumps(wsc), mint],
                            )
                    except Exception:
                        pass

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
    def _upsert_watchlist_entry_locked(self, entry: dict[str, Any]) -> None:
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

    def upsert_watchlist_entry(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._upsert_watchlist_entry_locked(entry)

    def upsert_watchlist_entries_batch(self, entries: list[dict[str, Any]]) -> None:
        """Upsert multiple watchlist rows in a single DuckDB transaction."""
        if not entries:
            return
        with self._lock:
            self._conn.execute("BEGIN TRANSACTION")
            try:
                for entry in entries:
                    self._upsert_watchlist_entry_locked(entry)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def flush_alpha_batch(
        self,
        *,
        decisions: list[dict[str, Any]],
        discovery_events: list[dict[str, Any]],
        actions: list[dict[str, Any]],
        watchlist_entries: list[dict[str, Any]],
        max_discovery_rows: int = 5000,
    ) -> None:
        """Persist alpha decisions, actions, and watchlist updates in one DuckDB transaction."""
        with self._lock:
            st_row = self._conn.execute(
                "SELECT sol_balance, daily_pnl_sol, daily_start_sol FROM agent_state WHERE id = 1"
            ).fetchone()
            self._conn.execute("BEGIN TRANSACTION")
            try:
                for d in decisions:
                    self._conn.execute(
                        "INSERT INTO decisions_log (timestamp, mint, symbol, phase, action, confidence, scores_json, rationale) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            d["timestamp"],
                            d["mint"],
                            d["symbol"],
                            d["phase"],
                            d["action"],
                            d["confidence"],
                            json.dumps(d["scores"]),
                            d["rationale"],
                        ],
                    )
                cols = ACTION_LOG_COLUMNS
                placeholders = ", ".join("?" for _ in cols)
                cols_sql = ", ".join(cols)
                for a in actions:
                    row = dict(a)
                    row.setdefault("timestamp_utc", _now_dt().isoformat())
                    row.setdefault("bot", "solana_meme")
                    row.setdefault("mode", "paper")
                    row.setdefault("unit", "SOL")
                    if st_row and (row.get("sol_equity") is None or row.get("daily_realized_sol") is None):
                        row.setdefault("sol_equity", round(float(st_row[0]), 6))
                        row.setdefault("daily_realized_sol", round(float(st_row[1]), 6))
                        if row.get("circuit_breaker") is None:
                            start = float(st_row[2] or 0.0)
                            row["circuit_breaker"] = bool(start > 0 and (-float(st_row[1]) / start) >= 0.20)
                    self._conn.execute(
                        f"INSERT INTO action_log ({cols_sql}) VALUES ({placeholders})",
                        [row.get(c) for c in cols],
                    )
                for entry in watchlist_entries:
                    self._upsert_watchlist_entry_locked(entry)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if discovery_events:
            self.log_discovery_events_batch(discovery_events, max_rows=max_discovery_rows)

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

    def log_monitor_ticks_batch(
        self,
        rows: list[dict[str, Any]],
        *,
        max_rows: int = 5000,
    ) -> None:
        if not rows:
            return
        cols = MONITOR_TICK_COLUMNS
        placeholders = ", ".join("?" for _ in cols)
        cols_sql = ", ".join(cols)
        with self._lock:
            self._conn.execute("BEGIN TRANSACTION")
            try:
                for r in rows:
                    self._conn.execute(
                        f"INSERT INTO monitor_ticks ({cols_sql}) VALUES ({placeholders})",
                        [r.get(c) for c in cols],
                    )
                if max_rows > 0:
                    self._conn.execute(
                        f"""
                        DELETE FROM monitor_ticks
                        WHERE id NOT IN (
                            SELECT id FROM monitor_ticks
                            ORDER BY id DESC
                            LIMIT {int(max_rows)}
                        )
                        """
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_monitor_ticks(self, *, limit: int = 1000) -> list[dict[str, Any]]:
        cols_sql = ", ".join(MONITOR_TICK_COLUMNS)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {cols_sql} FROM monitor_ticks ORDER BY id DESC LIMIT ?",
                [int(limit)],
            ).fetchall()
        return [dict(zip(MONITOR_TICK_COLUMNS, r)) for r in rows]

    def export_monitor_ticks_csv(self, *, limit: int = 5000) -> str:
        rows = self.get_monitor_ticks(limit=limit)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(MONITOR_TICK_COLUMNS)
        for row in rows:
            writer.writerow(["" if row.get(col) is None else row.get(col) for col in MONITOR_TICK_COLUMNS])
        return buf.getvalue()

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

    def get_trades_for_mint(self, mint: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp, side, mint, symbol, in_amount, out_amount,
                       sol_value, pnl_sol, pnl_pct, reason, strategy,
                       entry_origin, exit_origin
                FROM trades
                WHERE mint = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                [mint, limit],
            ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            result.append(
                {
                    "id": r[0],
                    "timestamp": r[1],
                    "side": r[2],
                    "mint": r[3],
                    "symbol": r[4],
                    "in_amount": int(r[5] or 0),
                    "out_amount": int(r[6] or 0),
                    "sol_value": float(r[7] or 0.0),
                    "pnl_sol": float(r[8]) if r[8] is not None else None,
                    "pnl_pct": float(r[9]) if r[9] is not None else None,
                    "reason": r[10] or "",
                    "strategy": r[11] or "",
                    "entry_origin": (r[12] or "AI").upper(),
                    "exit_origin": (r[13] or "AI").upper(),
                }
            )
        result.reverse()
        return result

    # --- Conditional / Limit Orders ---
    _CONDITIONAL_ORDER_COLS: tuple[str, ...] = (
        "order_id",
        "idempotency_key",
        "mint",
        "symbol",
        "pair_address",
        "dex_id",
        "side",
        "order_type",
        "amount_sol",
        "token_amount",
        "sell_pct",
        "trigger_price_usd",
        "limit_price_usd",
        "trailing_pct",
        "peak_price_usd",
        "reserved_sol",
        "reserved_tokens",
        "status",
        "position_opened_at",
        "protection_json",
        "error_detail",
        "created_at",
        "updated_at",
    )

    def _row_to_conditional_order(self, row: tuple[Any, ...]) -> dict[str, Any]:
        d = dict(zip(self._CONDITIONAL_ORDER_COLS, row))
        prot = d.pop("protection_json", None)
        d["protection"] = json.loads(prot) if prot else {}
        return d

    def create_conditional_order(self, order: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Insert a conditional/limit order. Returns (order_dict, created_new)."""
        now_iso = _now_dt().isoformat()
        idem_key = order.get("idempotency_key")
        with self._lock:
            if idem_key:
                existing = self._conn.execute(
                    f"SELECT {', '.join(self._CONDITIONAL_ORDER_COLS)} FROM conditional_orders WHERE idempotency_key = ?",
                    [idem_key],
                ).fetchone()
                if existing is not None:
                    return self._row_to_conditional_order(existing), False

            prot_json = json.dumps(order.get("protection") or {})
            values = [
                order["order_id"],
                idem_key,
                order["mint"],
                order.get("symbol") or order["mint"][:6],
                order.get("pair_address"),
                order.get("dex_id"),
                str(order["side"]).upper(),
                str(order["order_type"]).upper(),
                float(order["amount_sol"]) if order.get("amount_sol") is not None else None,
                int(order["token_amount"]) if order.get("token_amount") is not None else None,
                float(order["sell_pct"]) if order.get("sell_pct") is not None else None,
                float(order["trigger_price_usd"]) if order.get("trigger_price_usd") is not None else None,
                float(order["limit_price_usd"]) if order.get("limit_price_usd") is not None else None,
                float(order["trailing_pct"]) if order.get("trailing_pct") is not None else None,
                float(order["peak_price_usd"]) if order.get("peak_price_usd") is not None else None,
                float(order.get("reserved_sol") or 0.0),
                int(order.get("reserved_tokens") or 0),
                str(order.get("status") or "PENDING").upper(),
                order.get("position_opened_at"),
                prot_json,
                order.get("error_detail"),
                order.get("created_at") or now_iso,
                now_iso,
            ]
            placeholders = ", ".join("?" for _ in self._CONDITIONAL_ORDER_COLS)
            self._conn.execute(
                f"INSERT INTO conditional_orders ({', '.join(self._CONDITIONAL_ORDER_COLS)}) VALUES ({placeholders})",
                values,
            )
            row = self._conn.execute(
                f"SELECT {', '.join(self._CONDITIONAL_ORDER_COLS)} FROM conditional_orders WHERE order_id = ?",
                [order["order_id"]],
            ).fetchone()
            assert row is not None
            return self._row_to_conditional_order(row), True

    def get_conditional_order(self, order_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {', '.join(self._CONDITIONAL_ORDER_COLS)} FROM conditional_orders WHERE order_id = ?",
                [order_id],
            ).fetchone()
            return self._row_to_conditional_order(row) if row is not None else None

    def list_conditional_orders(
        self,
        *,
        active_only: bool = False,
        mint: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if active_only:
            clauses.append("status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE', 'EXECUTING')")
        if mint:
            clauses.append("mint = ?")
            params.append(mint)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(self._CONDITIONAL_ORDER_COLS)} FROM conditional_orders {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_conditional_order(r) for r in rows]

    def update_conditional_order(self, order_id: str, **updates: Any) -> Optional[dict[str, Any]]:
        allowed = {
            "status",
            "trigger_price_usd",
            "limit_price_usd",
            "trailing_pct",
            "peak_price_usd",
            "amount_sol",
            "token_amount",
            "sell_pct",
            "reserved_sol",
            "reserved_tokens",
            "error_detail",
            "pair_address",
            "dex_id",
        }
        set_parts: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k == "protection":
                set_parts.append("protection_json = ?")
                params.append(json.dumps(v or {}))
            elif k in allowed:
                set_parts.append(f"{k} = ?")
                params.append(v)
        if not set_parts:
            return self.get_conditional_order(order_id)
        set_parts.append("updated_at = ?")
        params.append(_now_dt().isoformat())
        params.append(order_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE conditional_orders SET {', '.join(set_parts)} WHERE order_id = ?",
                params,
            )
            row = self._conn.execute(
                f"SELECT {', '.join(self._CONDITIONAL_ORDER_COLS)} FROM conditional_orders WHERE order_id = ?",
                [order_id],
            ).fetchone()
            return self._row_to_conditional_order(row) if row is not None else None

    def cancel_conditional_order(self, order_id: str, *, reason: str = "CANCELLED_BY_OPERATOR") -> Optional[dict[str, Any]]:
        with self._lock:
            self._conn.execute(
                """
                UPDATE conditional_orders
                SET status = 'CANCELLED', reserved_sol = 0.0, reserved_tokens = 0,
                    error_detail = ?, updated_at = ?
                WHERE order_id = ? AND status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE')
                """,
                [reason, _now_dt().isoformat(), order_id],
            )
            row = self._conn.execute(
                f"SELECT {', '.join(self._CONDITIONAL_ORDER_COLS)} FROM conditional_orders WHERE order_id = ?",
                [order_id],
            ).fetchone()
            return self._row_to_conditional_order(row) if row is not None else None

    def cancel_conditional_orders_for_position(
        self,
        mint: str,
        *,
        position_opened_at: Optional[str] = None,
        reason: str = "POSITION_CLOSED",
    ) -> int:
        now_iso = _now_dt().isoformat()
        with self._lock:
            if position_opened_at:
                rows = self._conn.execute(
                    """
                    SELECT order_id FROM conditional_orders
                    WHERE mint = ? AND side = 'SELL'
                      AND (position_opened_at = ? OR position_opened_at IS NULL)
                      AND status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE')
                    """,
                    [mint, position_opened_at],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT order_id FROM conditional_orders
                    WHERE mint = ? AND side = 'SELL'
                      AND status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE')
                    """,
                    [mint],
                ).fetchall()
            for (oid,) in rows:
                self._conn.execute(
                    """
                    UPDATE conditional_orders
                    SET status = 'CANCELLED', reserved_sol = 0.0, reserved_tokens = 0,
                        error_detail = ?, updated_at = ?
                    WHERE order_id = ?
                    """,
                    [reason, now_iso, oid],
                )
            return len(rows)

    def get_reserved_sol_conditional(self) -> float:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(reserved_sol), 0.0)
                FROM conditional_orders
                WHERE status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE', 'EXECUTING')
                """
            ).fetchone()
            return float(row[0] or 0.0) if row else 0.0

    def get_reserved_tokens_for_mint(self, mint: str) -> int:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(reserved_tokens), 0)
                FROM conditional_orders
                WHERE mint = ? AND side = 'SELL'
                  AND status IN ('PENDING', 'TRIGGERED', 'AWAITING_QUOTE', 'EXECUTING')
                """,
                [mint],
            ).fetchone()
            return int(row[0] or 0) if row else 0

    # --- Assisted Mode Proposals ---
    def create_assisted_proposal(self, proposal: dict[str, Any]) -> dict[str, Any]:
        now_iso = _now_dt().isoformat()
        mint = proposal["mint"]
        with self._lock:
            existing = self._conn.execute(
                "SELECT proposal_id FROM assisted_proposals WHERE mint = ? AND status = 'PENDING'",
                [mint],
            ).fetchone()
            if existing is not None:
                pid = existing[0]
                self._conn.execute(
                    """
                    UPDATE assisted_proposals
                    SET symbol = ?, pair_address = ?, dex_id = ?, amount_sol = ?,
                        strategy = ?, confidence = ?, rationale = ?, order_json = ?, updated_at = ?
                    WHERE proposal_id = ?
                    """,
                    [
                        proposal.get("symbol") or mint[:6],
                        proposal.get("pair_address"),
                        proposal.get("dex_id"),
                        float(proposal["amount_sol"]),
                        proposal.get("strategy") or "AI_DIRECTED_ENTRY",
                        proposal.get("confidence"),
                        proposal.get("rationale") or "",
                        json.dumps(proposal["order"]),
                        now_iso,
                        pid,
                    ],
                )
                return self.get_assisted_proposal(pid) or proposal

            pid = proposal["proposal_id"]
            self._conn.execute(
                """
                INSERT INTO assisted_proposals (
                    proposal_id, mint, symbol, pair_address, dex_id, amount_sol,
                    strategy, confidence, rationale, status, order_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                [
                    pid,
                    mint,
                    proposal.get("symbol") or mint[:6],
                    proposal.get("pair_address"),
                    proposal.get("dex_id"),
                    float(proposal["amount_sol"]),
                    proposal.get("strategy") or "AI_DIRECTED_ENTRY",
                    proposal.get("confidence"),
                    proposal.get("rationale") or "",
                    json.dumps(proposal["order"]),
                    now_iso,
                    now_iso,
                ],
            )
            return self.get_assisted_proposal(pid) or proposal

    def _row_to_proposal(self, r: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "proposal_id": r[0],
            "mint": r[1],
            "symbol": r[2],
            "pair_address": r[3],
            "dex_id": r[4],
            "amount_sol": float(r[5]),
            "strategy": r[6],
            "confidence": float(r[7]) if r[7] is not None else None,
            "rationale": r[8] or "",
            "status": r[9],
            "order": json.loads(r[10]) if r[10] else {},
            "created_at": r[11],
            "updated_at": r[12],
        }

    def get_assisted_proposal(self, proposal_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            r = self._conn.execute(
                """
                SELECT proposal_id, mint, symbol, pair_address, dex_id, amount_sol,
                       strategy, confidence, rationale, status, order_json, created_at, updated_at
                FROM assisted_proposals WHERE proposal_id = ?
                """,
                [proposal_id],
            ).fetchone()
            return self._row_to_proposal(r) if r is not None else None

    def list_assisted_proposals(self, *, status: Optional[str] = "PENDING", limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    """
                    SELECT proposal_id, mint, symbol, pair_address, dex_id, amount_sol,
                           strategy, confidence, rationale, status, order_json, created_at, updated_at
                    FROM assisted_proposals
                    WHERE status = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    [status.upper(), limit],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT proposal_id, mint, symbol, pair_address, dex_id, amount_sol,
                           strategy, confidence, rationale, status, order_json, created_at, updated_at
                    FROM assisted_proposals
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    [limit],
                ).fetchall()
            return [self._row_to_proposal(r) for r in rows]

    def update_assisted_proposal_status(self, proposal_id: str, status: str) -> Optional[dict[str, Any]]:
        with self._lock:
            self._conn.execute(
                "UPDATE assisted_proposals SET status = ?, updated_at = ? WHERE proposal_id = ?",
                [status.upper(), _now_dt().isoformat(), proposal_id],
            )
            return self.get_assisted_proposal(proposal_id)

    # --- Operator Audit Log & Idempotency ---
    def log_operator_action(
        self,
        action: str,
        *,
        mint: Optional[str] = None,
        order_id: Optional[str] = None,
        detail: str = "",
        idempotency_key: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO operator_audit_log (timestamp_utc, action, mint, order_id, detail, idempotency_key)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [_now_dt().isoformat(), action.upper(), mint, order_id, detail, idempotency_key],
            )

    def get_operator_audit_log(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp_utc, action, mint, order_id, detail, idempotency_key
                FROM operator_audit_log
                ORDER BY id DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()
            return [
                {
                    "id": r[0],
                    "timestamp_utc": r[1],
                    "action": r[2],
                    "mint": r[3],
                    "order_id": r[4],
                    "detail": r[5] or "",
                    "idempotency_key": r[6],
                }
                for r in rows
            ]

    def get_operator_idempotency_record(self, idempotency_key: str) -> Optional[dict[str, Any]]:
        if not idempotency_key:
            return None
        with self._lock:
            r = self._conn.execute(
                """
                SELECT id, timestamp_utc, action, mint, order_id, detail, idempotency_key
                FROM operator_audit_log
                WHERE idempotency_key = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                [idempotency_key],
            ).fetchone()
            if r is None:
                return None
            return {
                "id": r[0],
                "timestamp_utc": r[1],
                "action": r[2],
                "mint": r[3],
                "order_id": r[4],
                "detail": r[5] or "",
                "idempotency_key": r[6],
            }

    # --- Bounded Discovery & Screening Telemetry ---
    def log_discovery_events_batch(
        self,
        events: list[dict[str, Any]],
        *,
        max_rows: int = 5000,
    ) -> None:
        if not events:
            return
        now_iso = _now_dt().isoformat()
        with self._lock:
            to_archive: list[dict[str, Any]] = []
            self._conn.execute("BEGIN TRANSACTION")
            try:
                for ev in events:
                    self._conn.execute(
                        """
                        INSERT INTO discovery_telemetry (
                            timestamp_utc, mint, symbol, discovery_source, stage, disposition,
                            reason, mc_usd, liq_usd, vol_1h_usd, pool_age_seconds, rank_score,
                            provenance, thresholds_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            ev.get("timestamp_utc") or now_iso,
                            ev["mint"],
                            ev.get("symbol") or "",
                            ev.get("discovery_source") or "UNKNOWN",
                            ev["stage"],
                            ev["disposition"],
                            ev["reason"],
                            ev.get("mc_usd"),
                            ev.get("liq_usd"),
                            ev.get("vol_1h_usd"),
                            ev.get("pool_age_seconds"),
                            ev.get("rank_score"),
                            ev.get("provenance") or "",
                            json.dumps(ev.get("thresholds") or {}),
                        ],
                    )
                # Bounded retention: archive & prune oldest rows beyond max_rows
                cnt_row = self._conn.execute("SELECT COUNT(*) FROM discovery_telemetry").fetchone()
                total = int(cnt_row[0] or 0) if cnt_row else 0
                if total > max_rows:
                    cutoff_row = self._conn.execute(
                        "SELECT id FROM discovery_telemetry ORDER BY id DESC OFFSET ? LIMIT 1",
                        [max_rows - 1],
                    ).fetchone()
                    if cutoff_row is not None:
                        cutoff_id = int(cutoff_row[0])
                        archive_dir = getattr(self, "archive_dir", None)
                        if archive_dir:
                            cols_sql = ", ".join(DISCOVERY_TELEMETRY_COLUMNS)
                            old_rows = self._conn.execute(
                                f"SELECT {cols_sql} FROM discovery_telemetry WHERE id < ? ORDER BY id ASC",
                                [cutoff_id],
                            ).fetchall()
                            to_archive = [dict(zip(DISCOVERY_TELEMETRY_COLUMNS, r)) for r in old_rows]
                        self._conn.execute("DELETE FROM discovery_telemetry WHERE id < ?", [cutoff_id])
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if to_archive:
            archive_dir = getattr(self, "archive_dir", None)
            if archive_dir:
                try:
                    from chibi.storage.archiver import archive_discovery_rows

                    archive_discovery_rows(to_archive, archive_dir=archive_dir)
                except Exception as exc:
                    logger.warning("Failed archiving pruned discovery_telemetry: %s", exc)

    def get_discovery_telemetry(self, *, limit: int = 2000) -> list[dict[str, Any]]:
        cols_sql = ", ".join(DISCOVERY_TELEMETRY_COLUMNS)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {cols_sql} FROM discovery_telemetry ORDER BY id DESC LIMIT ?",
                [limit],
            ).fetchall()
            return [dict(zip(DISCOVERY_TELEMETRY_COLUMNS, r)) for r in rows]

    def get_discovery_funnel_stats(self) -> dict[str, Any]:
        with self._lock:
            u_disc = self._conn.execute("SELECT COUNT(DISTINCT mint) FROM discovery_telemetry").fetchone()
            u_obs_elig = self._conn.execute(
                "SELECT COUNT(DISTINCT mint) FROM discovery_telemetry WHERE stage = 'OBSERVATION_FILTER' AND disposition = 'ADMITTED'"
            ).fetchone()
            u_wl = self._conn.execute("SELECT COUNT(*) FROM active_watchlist").fetchone()
            u_ai = self._conn.execute(
                "SELECT COUNT(DISTINCT mint) FROM decisions_log WHERE phase = 'ENTRY'"
            ).fetchone()
            u_app = self._conn.execute(
                "SELECT COUNT(DISTINCT mint) FROM decisions_log WHERE phase = 'ENTRY' AND json_extract_string(scores_json, '$.approved') = 'true'"
            ).fetchone()
            u_traded = self._conn.execute(
                "SELECT COUNT(DISTINCT mint) FROM trades WHERE side = 'BUY'"
            ).fetchone()
            rej_rows = self._conn.execute(
                """
                SELECT stage, disposition, reason, COUNT(DISTINCT mint) AS unique_mints, COUNT(*) AS total_events
                FROM discovery_telemetry
                WHERE disposition IN ('REJECTED', 'DEFERRED')
                GROUP BY stage, disposition, reason
                ORDER BY unique_mints DESC, total_events DESC
                LIMIT 15
                """
            ).fetchall()
        return {
            "unique_mints_encountered": int(u_disc[0] or 0) if u_disc else 0,
            "observation_eligible": int(u_obs_elig[0] or 0) if u_obs_elig else 0,
            "tracked_candidates": int(u_wl[0] or 0) if u_wl else 0,
            "ai_assessed_candidates": int(u_ai[0] or 0) if u_ai else 0,
            "approved_entries": int(u_app[0] or 0) if u_app else 0,
            "executed_trades": int(u_traded[0] or 0) if u_traded else 0,
            "top_attrition_reasons": [
                {
                    "stage": r[0],
                    "disposition": r[1],
                    "reason": r[2],
                    "unique_mints": int(r[3]),
                    "total_events": int(r[4]),
                }
                for r in rej_rows
            ],
        }

    # --- Telegram Caller Lane (telegram_callers & telegram_calls) ---
    @staticmethod
    def normalize_chat_identifier(raw: str) -> str:
        val = str(raw or "").strip()
        if not val:
            return ""
        # Strip t.me/ links if pasted
        for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
            if val.lower().startswith(prefix):
                val = val[len(prefix) :].split("?", 1)[0].strip("/")
                break
        if val.lstrip("-").isdigit():
            return val
        val = val.lstrip("@").strip().lower()
        return f"@{val}" if val else ""

    @staticmethod
    def _ts_to_iso(val: Any) -> Optional[str]:
        if val is None:
            return None
        if isinstance(val, datetime):
            dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
            return dt.isoformat()
        return str(val)

    def create_telegram_caller(
        self,
        *,
        chat_identifier: str,
        display_name: str,
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        norm_chat = self.normalize_chat_identifier(chat_identifier)
        if not norm_chat:
            raise ValueError("chat_identifier is required")
        label = str(display_name or "").strip() or norm_chat
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        caller_id = str(uuid.uuid4())
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM telegram_callers WHERE LOWER(chat_identifier) = LOWER(?)",
                [norm_chat],
            ).fetchone()
            if existing is not None:
                raise ValueError(f"Caller with chat_identifier '{norm_chat}' already exists")
            self._conn.execute(
                """
                INSERT INTO telegram_callers (
                    id, chat_identifier, display_name, mode, notes, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, 'SHADOW', ?, ?, ?)
                """,
                [caller_id, norm_chat, label, notes, now_dt, now_dt],
            )
        return {
            "id": caller_id,
            "chat_identifier": norm_chat,
            "display_name": label,
            "mode": "SHADOW",
            "notes": notes,
            "created_at_utc": now_dt.isoformat(),
            "updated_at_utc": now_dt.isoformat(),
        }

    def get_telegram_caller(self, caller_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, chat_identifier, display_name, mode, notes, created_at_utc, updated_at_utc
                FROM telegram_callers WHERE id = ?
                """,
                [caller_id],
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "chat_identifier": row[1],
            "display_name": row[2],
            "mode": row[3],
            "notes": row[4],
            "created_at_utc": self._ts_to_iso(row[5]),
            "updated_at_utc": self._ts_to_iso(row[6]),
        }

    def list_telegram_callers(self, *, active_or_shadow_only: bool = False) -> list[dict[str, Any]]:
        sql = """
            SELECT id, chat_identifier, display_name, mode, notes, created_at_utc, updated_at_utc
            FROM telegram_callers
        """
        if active_or_shadow_only:
            sql += " WHERE mode IN ('SHADOW', 'ACTIVE')"
        sql += " ORDER BY created_at_utc DESC"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [
            {
                "id": r[0],
                "chat_identifier": r[1],
                "display_name": r[2],
                "mode": r[3],
                "notes": r[4],
                "created_at_utc": self._ts_to_iso(r[5]),
                "updated_at_utc": self._ts_to_iso(r[6]),
            }
            for r in rows
        ]

    def update_telegram_caller(
        self,
        caller_id: str,
        *,
        mode: Optional[str] = None,
        display_name: Optional[str] = None,
        notes: Any = ...,
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT id, chat_identifier, display_name, mode, notes, created_at_utc
                FROM telegram_callers WHERE id = ?
                """,
                [caller_id],
            ).fetchone()
            if existing is None:
                return None
            new_mode = existing[3]
            if mode is not None:
                m_up = str(mode).strip().upper()
                if m_up not in ("SHADOW", "ACTIVE", "DISABLED"):
                    raise ValueError(f"Invalid caller mode: {mode}")
                new_mode = m_up
            new_name = str(display_name).strip() if display_name is not None and str(display_name).strip() else existing[2]
            new_notes = existing[4] if notes is ... else notes
            self._conn.execute(
                """
                UPDATE telegram_callers
                SET display_name = ?, mode = ?, notes = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                [new_name, new_mode, new_notes, now_dt, caller_id],
            )
            return {
                "id": existing[0],
                "chat_identifier": existing[1],
                "display_name": new_name,
                "mode": new_mode,
                "notes": new_notes,
                "created_at_utc": self._ts_to_iso(existing[5]),
                "updated_at_utc": now_dt.isoformat(),
            }

    def delete_telegram_caller(
        self,
        caller_id: str,
        *,
        now: Optional[datetime] = None,
    ) -> tuple[bool, str]:
        """Delete a caller if no historical calls exist; otherwise archive (mode=DISABLED)."""
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM telegram_callers WHERE id = ?",
                [caller_id],
            ).fetchone()
            if existing is None:
                return False, "not_found"
            cnt_row = self._conn.execute(
                "SELECT COUNT(*) FROM telegram_calls WHERE caller_id = ?",
                [caller_id],
            ).fetchone()
            call_count = int(cnt_row[0] or 0) if cnt_row else 0
            if call_count > 0:
                self._conn.execute(
                    "UPDATE telegram_callers SET mode = 'DISABLED', updated_at_utc = ? WHERE id = ?",
                    [now_dt, caller_id],
                )
                return True, "archived"
            self._conn.execute("DELETE FROM telegram_callers WHERE id = ?", [caller_id])
            return True, "deleted"

    def has_recent_telegram_call(
        self,
        caller_id: str,
        mint: str,
        cooldown_seconds: int,
        *,
        now: Optional[datetime] = None,
    ) -> bool:
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff = now_dt - timedelta(seconds=max(0, int(cooldown_seconds)))
        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1 FROM telegram_calls
                WHERE caller_id = ?
                  AND mint = ?
                  AND status NOT IN ('SKIPPED_STALE', 'SKIPPED_DEDUPE')
                  AND received_at_utc >= ?
                LIMIT 1
                """,
                [caller_id, mint, cutoff],
            ).fetchone()
        return row is not None

    def record_telegram_call(
        self,
        *,
        caller_id: str,
        chat_identifier: str,
        message_id: int,
        mint: str,
        symbol: Optional[str] = None,
        called_at_utc: datetime,
        received_at_utc: datetime,
        call_age_seconds: float,
        caller_mode_at_call: str,
        status: str,
        birdeye_snapshot: Optional[dict[str, Any]] = None,
        safety_verdict: Optional[dict[str, Any]] = None,
        decision_verdict: Optional[str] = None,
        decision_confidence: Optional[float] = None,
        decision_reason: Optional[str] = None,
        trade_id: Optional[str] = None,
        raw_message_snippet: str = "",
    ) -> dict[str, Any]:
        call_id = str(uuid.uuid4())
        called_dt = called_at_utc.astimezone(timezone.utc) if called_at_utc.tzinfo else called_at_utc.replace(tzinfo=timezone.utc)
        recv_dt = received_at_utc.astimezone(timezone.utc) if received_at_utc.tzinfo else received_at_utc.replace(tzinfo=timezone.utc)
        snippet = str(raw_message_snippet or "")[:280]
        be_json = json.dumps(birdeye_snapshot) if birdeye_snapshot is not None else None
        sf_json = json.dumps(safety_verdict) if safety_verdict is not None else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO telegram_calls (
                    id, caller_id, chat_identifier, message_id, mint, symbol,
                    called_at_utc, received_at_utc, call_age_seconds, caller_mode_at_call,
                    status, birdeye_snapshot_json, safety_verdict_json,
                    decision_verdict, decision_confidence, decision_reason,
                    trade_id, raw_message_snippet
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    call_id,
                    caller_id,
                    chat_identifier,
                    int(message_id),
                    mint,
                    symbol,
                    called_dt,
                    recv_dt,
                    float(call_age_seconds),
                    caller_mode_at_call,
                    status,
                    be_json,
                    sf_json,
                    decision_verdict,
                    float(decision_confidence) if decision_confidence is not None else None,
                    decision_reason,
                    str(trade_id) if trade_id is not None else None,
                    snippet,
                ],
            )
        return {
            "id": call_id,
            "caller_id": caller_id,
            "chat_identifier": chat_identifier,
            "message_id": int(message_id),
            "mint": mint,
            "symbol": symbol,
            "called_at_utc": called_dt.isoformat(),
            "received_at_utc": recv_dt.isoformat(),
            "call_age_seconds": round(float(call_age_seconds), 3),
            "caller_mode_at_call": caller_mode_at_call,
            "status": status,
            "birdeye_snapshot": birdeye_snapshot,
            "safety_verdict": safety_verdict,
            "decision_verdict": decision_verdict,
            "decision_confidence": decision_confidence,
            "decision_reason": decision_reason,
            "trade_id": str(trade_id) if trade_id is not None else None,
            "raw_message_snippet": snippet,
        }

    def list_telegram_calls(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        caller_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses: list[str] = []
        params: list[Any] = []
        if caller_id:
            where_clauses.append("tc.caller_id = ?")
            params.append(caller_id)
        if status:
            where_clauses.append("tc.status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        with self._lock:
            total_row = self._conn.execute(
                f"SELECT COUNT(*) FROM telegram_calls tc {where_sql}",
                params,
            ).fetchone()
            total = int(total_row[0] or 0) if total_row else 0
            rows = self._conn.execute(
                f"""
                SELECT tc.id, tc.caller_id, c.display_name, tc.chat_identifier, tc.message_id,
                       tc.mint, tc.symbol, tc.called_at_utc, tc.received_at_utc, tc.call_age_seconds,
                       tc.caller_mode_at_call, tc.status, tc.birdeye_snapshot_json, tc.safety_verdict_json,
                       tc.decision_verdict, tc.decision_confidence, tc.decision_reason, tc.trade_id,
                       tc.raw_message_snippet
                FROM telegram_calls tc
                LEFT JOIN telegram_callers c ON c.id = tc.caller_id
                {where_sql}
                ORDER BY tc.received_at_utc DESC
                LIMIT ? OFFSET ?
                """,
                [*params, max(1, min(200, int(limit))), max(0, int(offset))],
            ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            be_obj = None
            sf_obj = None
            try:
                if r[12]:
                    be_obj = json.loads(r[12])
            except Exception:
                be_obj = None
            try:
                if r[13]:
                    sf_obj = json.loads(r[13])
            except Exception:
                sf_obj = None
            items.append(
                {
                    "id": r[0],
                    "caller_id": r[1],
                    "caller_name": r[2] or r[3],
                    "chat_identifier": r[3],
                    "message_id": int(r[4]),
                    "mint": r[5],
                    "symbol": r[6],
                    "called_at_utc": self._ts_to_iso(r[7]),
                    "received_at_utc": self._ts_to_iso(r[8]),
                    "call_age_seconds": round(float(r[9]), 2) if r[9] is not None else None,
                    "caller_mode_at_call": r[10],
                    "status": r[11],
                    "birdeye_snapshot": be_obj,
                    "safety_verdict": sf_obj,
                    "decision_verdict": r[14],
                    "decision_confidence": round(float(r[15]), 4) if r[15] is not None else None,
                    "decision_reason": r[16],
                    "trade_id": r[17],
                    "raw_message_snippet": r[18],
                }
            )
        return items, total

    def list_telegram_callers_with_stats(self) -> list[dict[str, Any]]:
        callers = self.list_telegram_callers()
        if not callers:
            return []
        with self._lock:
            call_rows = self._conn.execute(
                """
                SELECT caller_id,
                       COUNT(*) AS total_calls,
                       SUM(CASE WHEN status IN ('EXECUTED', 'SHADOW_ENTER') THEN 1 ELSE 0 END) AS entered_calls,
                       SUM(CASE WHEN status = 'EXECUTED' THEN 1 ELSE 0 END) AS executed_calls,
                       SUM(CASE WHEN status = 'SHADOW_ENTER' THEN 1 ELSE 0 END) AS shadow_enter_calls
                FROM telegram_calls
                GROUP BY caller_id
                """
            ).fetchall()
            # Map buy trade_id -> caller_id from telegram_calls
            exec_links = self._conn.execute(
                """
                SELECT tc.caller_id, tc.mint, tc.trade_id
                FROM telegram_calls tc
                WHERE tc.trade_id IS NOT NULL
                """
            ).fetchall()
            sell_rows = self._conn.execute(
                """
                SELECT t.mint, t.opened_at, t.pnl_sol, t.pnl_pct,
                       al.position_mfe_pct, al.position_mae_pct
                FROM trades t
                LEFT JOIN action_log al
                  ON al.asset_id = t.mint
                 AND al.strategy = 'TELEGRAM_CALLER'
                 AND al.action IN ('SELL', 'PARTIAL_SELL')
                 AND al.timestamp_utc = t.timestamp
                WHERE t.strategy = 'TELEGRAM_CALLER'
                  AND t.side = 'SELL'
                """
            ).fetchall()
            buy_rows = self._conn.execute(
                """
                SELECT CAST(id AS VARCHAR), mint, opened_at
                FROM trades
                WHERE strategy = 'TELEGRAM_CALLER' AND side = 'BUY'
                """
            ).fetchall()

        call_stats = {
            r[0]: {
                "calls": int(r[1] or 0),
                "entered": int(r[2] or 0),
                "executed": int(r[3] or 0),
                "shadow_entered": int(r[4] or 0),
            }
            for r in call_rows
        }
        trade_id_to_caller = {str(r[2]): r[0] for r in exec_links if r[2]}
        mint_opened_to_caller: dict[tuple[str, str], str] = {}
        for tid, mint, opened_at in buy_rows:
            cid = trade_id_to_caller.get(str(tid))
            if cid and opened_at:
                mint_opened_to_caller[(str(mint), str(opened_at))] = cid

        perf_by_caller: dict[str, dict[str, Any]] = {}
        for mint, opened_at, pnl_sol, pnl_pct, mfe_pct, mae_pct in sell_rows:
            cid = mint_opened_to_caller.get((str(mint), str(opened_at or "")))
            if not cid:
                continue
            bucket = perf_by_caller.setdefault(
                cid,
                {"closed": 0, "wins": 0, "net_sol": 0.0, "mfes": [], "maes": []},
            )
            bucket["closed"] += 1
            sol_v = float(pnl_sol or 0.0)
            bucket["net_sol"] += sol_v
            if sol_v > 0:
                bucket["wins"] += 1
            if mfe_pct is not None:
                bucket["mfes"].append(float(mfe_pct))
            if mae_pct is not None:
                bucket["maes"].append(float(mae_pct))

        out: list[dict[str, Any]] = []
        for c in callers:
            cid = c["id"]
            cs = call_stats.get(cid, {"calls": 0, "entered": 0, "executed": 0, "shadow_entered": 0})
            ps = perf_by_caller.get(cid, {"closed": 0, "wins": 0, "net_sol": 0.0, "mfes": [], "maes": []})
            closed = ps["closed"]
            win_rate = round((ps["wins"] / closed) * 100.0, 1) if closed > 0 else None
            avg_mfe = round(sum(ps["mfes"]) / len(ps["mfes"]), 2) if ps["mfes"] else None
            avg_mae = round(sum(ps["maes"]) / len(ps["maes"]), 2) if ps["maes"] else None
            out.append(
                {
                    **c,
                    "stats": {
                        "calls": cs["calls"],
                        "entered": cs["entered"],
                        "executed": cs["executed"],
                        "shadow_entered": cs["shadow_entered"],
                        "closed_trades": closed,
                        "wins": ps["wins"],
                        "win_rate_pct": win_rate,
                        "net_pnl_sol": round(ps["net_sol"], 6),
                        "avg_mfe_pct": avg_mfe,
                        "avg_mae_pct": avg_mae,
                    },
                }
            )
        return out

    def get_telegram_caller_lane_trades(self, *, limit: int = 100) -> dict[str, Any]:
        """Return open positions and closed/recent trades strictly scoped to strategy='TELEGRAM_CALLER'."""
        state = self.get_state()
        callers = {c["id"]: c for c in self.list_telegram_callers()}
        open_positions = [
            {
                **p,
                "caller_name": p.get("caller_name")
                or (callers.get(str(p.get("caller_id") or ""), {}).get("display_name")),
            }
            for p in list(state.get("chart_positions") or []) + list(state.get("whale_positions") or [])
            if isinstance(p, dict) and str(p.get("strategy") or "").upper() == "TELEGRAM_CALLER"
        ]
        with self._lock:
            exec_links = self._conn.execute(
                """
                SELECT tc.trade_id, tc.caller_id, c.display_name
                FROM telegram_calls tc
                LEFT JOIN telegram_callers c ON c.id = tc.caller_id
                WHERE tc.trade_id IS NOT NULL
                """
            ).fetchall()
            rows = self._conn.execute(
                """
                SELECT id, timestamp, mode, side, mint, symbol, sol_value,
                       pnl_sol, pnl_pct, reason, rationale, strategy, opened_at,
                       tx_fee_sol, entry_confidence
                FROM trades
                WHERE strategy = 'TELEGRAM_CALLER'
                ORDER BY id DESC
                LIMIT ?
                """,
                [max(1, min(500, int(limit)))],
            ).fetchall()
        tid_map = {str(r[0]): (r[1], r[2]) for r in exec_links if r[0]}
        opened_map: dict[tuple[str, str], tuple[Optional[str], Optional[str]]] = {}
        for r in rows:
            if r[3] == "BUY" and str(r[0]) in tid_map:
                opened_map[(str(r[4]), str(r[12] or ""))] = tid_map[str(r[0])]

        trades_out: list[dict[str, Any]] = []
        closed_trades: list[dict[str, Any]] = []
        for r in rows:
            cid, cname = tid_map.get(str(r[0]), (None, None))
            if cid is None:
                cid, cname = opened_map.get((str(r[4]), str(r[12] or "")), (None, None))
            item = {
                "id": int(r[0]),
                "timestamp": r[1],
                "mode": r[2],
                "side": r[3],
                "mint": r[4],
                "symbol": r[5],
                "sol_value": float(r[6] or 0.0),
                "pnl_sol": float(r[7]) if r[7] is not None else None,
                "pnl_pct": float(r[8]) if r[8] is not None else None,
                "reason": r[9],
                "rationale": r[10],
                "strategy": r[11],
                "opened_at": r[12],
                "tx_fee_sol": float(r[13]) if r[13] is not None else None,
                "entry_confidence": float(r[14]) if r[14] is not None else None,
                "caller_id": cid,
                "caller_name": cname,
            }
            trades_out.append(item)
            if r[3] == "SELL":
                closed_trades.append(item)

        return {
            "open_positions": open_positions,
            "closed_trades": closed_trades,
            "recent_trades": trades_out,
        }

    def get_telegram_caller_lane_summary(self) -> dict[str, Any]:
        callers = self.list_telegram_callers()
        active_count = sum(1 for c in callers if c["mode"] == "ACTIVE")
        shadow_count = sum(1 for c in callers if c["mode"] == "SHADOW")
        disabled_count = sum(1 for c in callers if c["mode"] == "DISABLED")
        with self._lock:
            call_tot = self._conn.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN status = 'SHADOW_ENTER' THEN 1 ELSE 0 END),
                       SUM(CASE WHEN status = 'EXECUTED' THEN 1 ELSE 0 END)
                FROM telegram_calls
                """
            ).fetchone()
            sell_agg = self._conn.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN COALESCE(pnl_sol, 0.0) > 0 THEN 1 ELSE 0 END),
                       COALESCE(SUM(pnl_sol), 0.0)
                FROM trades
                WHERE strategy = 'TELEGRAM_CALLER' AND side = 'SELL'
                """
            ).fetchone()
        closed_n = int(sell_agg[0] or 0) if sell_agg else 0
        wins_n = int(sell_agg[1] or 0) if sell_agg else 0
        net_sol = float(sell_agg[2] or 0.0) if sell_agg else 0.0
        return {
            "callers_total": len(callers),
            "callers_active": active_count,
            "callers_shadow": shadow_count,
            "callers_disabled": disabled_count,
            "calls_total": int(call_tot[0] or 0) if call_tot else 0,
            "shadow_enters": int(call_tot[1] or 0) if call_tot else 0,
            "executed_calls": int(call_tot[2] or 0) if call_tot else 0,
            "closed_trades": closed_n,
            "wins": wins_n,
            "win_rate_pct": round((wins_n / closed_n) * 100.0, 1) if closed_n > 0 else None,
            "net_pnl_sol": round(net_sol, 6),
        }
