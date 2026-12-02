"""Independent DuckDB research archive for CHIBI telemetry.

Stores immutable AI assessments separately from repeated decision evaluation
events, preserves full lossless row reconstruction via canonical JSON + SHA-256
hashes, tracks configuration/deployment history, archival runs, failures,
coverage gaps, and record conflicts. Never opens the live runtime trading
DuckDB directly.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import duckdb

logger = logging.getLogger("chibi.research_db")

IMMUTABLE_ASSESSMENT_FIELDS: tuple[str, ...] = (
    "mint",
    "phase",
    "action",
    "confidence",
    "model_id",
    "assessment_source",
    "assessed_at",
    "rationale",
    "submitted_questions_json",
    "supplied_context_json",
    "returned_scores_json",
)

MUTABLE_DECISION_FIELDS: frozenset[str] = frozenset(
    {
        "execution_attempted",
        "execution_outcome",
        "approved",
        "entry_eligible",
        "entry_reason",
        "blocking_reasons",
        "advisory_flags",
    }
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_row_hash(row: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash over a row dictionary."""
    norm = {str(k): ("" if v is None else str(v)) for k, v in row.items()}
    payload = json.dumps(norm, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def assessment_payload_hash(row: dict[str, Any]) -> str:
    """Compute SHA-256 hash over immutable model assessment evidence fields."""
    subset = {k: ("" if row.get(k) is None else str(row.get(k))) for k in IMMUTABLE_ASSESSMENT_FIELDS}
    payload = json.dumps(subset, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def config_hash(cfg: dict[str, Any]) -> str:
    payload = json.dumps(cfg, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _to_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _to_bool(val: Any) -> Optional[bool]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return None


class ResearchDatabase:
    """Independent DuckDB research telemetry store."""

    def __init__(
        self,
        db_path: str | Path = "data/research/telemetry.duckdb",
        *,
        memory_limit: str = "256MB",
        threads: int = 2,
    ) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = duckdb.connect(self.db_path)
        self._conn.execute(f"SET memory_limit = '{memory_limit}'")
        self._conn.execute(f"SET threads = {int(threads)}")
        self._conn.execute("SET preserve_insertion_order = false")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def checkpoint(self) -> None:
        if self.db_path != ":memory:":
            self._conn.execute("CHECKPOINT")

    @contextmanager
    def transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        self._conn.execute("BEGIN TRANSACTION")
        try:
            yield self._conn
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def _init_schema(self) -> None:
        c = self._conn
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_assessments (
                assessment_key VARCHAR PRIMARY KEY,
                assessment_id VARCHAR NOT NULL,
                payload_hash VARCHAR NOT NULL,
                mint VARCHAR,
                symbol VARCHAR,
                phase VARCHAR,
                action VARCHAR,
                confidence DOUBLE,
                narrative_strength DOUBLE,
                momentum_quality DOUBLE,
                is_copycat_vamp BOOLEAN,
                vamp_mode VARCHAR,
                vamp_classification VARCHAR,
                vamp_evidence_status VARCHAR,
                model_id VARCHAR,
                assessment_source VARCHAR,
                assessed_at VARCHAR,
                from_narrative_cache BOOLEAN,
                cache_age_seconds DOUBLE,
                rationale VARCHAR,
                local_rationale_summary VARCHAR,
                submitted_questions_json VARCHAR,
                supplied_context_json VARCHAR,
                returned_scores_json VARCHAR,
                first_seen_at VARCHAR NOT NULL,
                last_seen_at VARCHAR NOT NULL,
                observation_count INTEGER NOT NULL DEFAULT 1,
                conflict_flag BOOLEAN NOT NULL DEFAULT FALSE
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS decision_events (
                record_key VARCHAR PRIMARY KEY,
                row_hash VARCHAR NOT NULL,
                assessment_key VARCHAR,
                assessment_id VARCHAR,
                timestamp VARCHAR,
                mint VARCHAR,
                symbol VARCHAR,
                phase VARCHAR,
                action VARCHAR,
                confidence DOUBLE,
                approved BOOLEAN,
                entry_eligible BOOLEAN,
                entry_reason VARCHAR,
                blocking_reasons VARCHAR,
                advisory_flags VARCHAR,
                execution_attempted BOOLEAN,
                execution_outcome VARCHAR,
                setup_type VARCHAR,
                leg2_score DOUBLE,
                reassessment_reason VARCHAR,
                from_narrative_cache BOOLEAN,
                cache_age_seconds DOUBLE,
                assessment_source VARCHAR,
                model_id VARCHAR,
                assessed_at VARCHAR,
                eligibility_gates_json VARCHAR,
                local_opportunity_signal_json VARCHAR,
                raw_row_json VARCHAR NOT NULL,
                config_id VARCHAR NOT NULL,
                deployment_revision VARCHAR NOT NULL,
                ingested_at VARCHAR NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS discovery_events (
                record_key VARCHAR PRIMARY KEY,
                row_hash VARCHAR NOT NULL,
                id VARCHAR,
                timestamp_utc VARCHAR,
                mint VARCHAR,
                symbol VARCHAR,
                discovery_source VARCHAR,
                stage VARCHAR,
                disposition VARCHAR,
                reason VARCHAR,
                mc_usd DOUBLE,
                liq_usd DOUBLE,
                vol_1h_usd DOUBLE,
                pool_age_seconds DOUBLE,
                rank_score DOUBLE,
                provenance VARCHAR,
                thresholds_json VARCHAR,
                raw_row_json VARCHAR NOT NULL,
                config_id VARCHAR NOT NULL,
                deployment_revision VARCHAR NOT NULL,
                ingested_at VARCHAR NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_actions (
                record_key VARCHAR PRIMARY KEY,
                row_hash VARCHAR NOT NULL,
                timestamp_utc VARCHAR,
                bot VARCHAR,
                mode VARCHAR,
                action VARCHAR,
                symbol VARCHAR,
                asset_id VARCHAR,
                qty DOUBLE,
                notional DOUBLE,
                unit VARCHAR,
                price_or_value DOUBLE,
                pnl_amount DOUBLE,
                pnl_pct DOUBLE,
                strategy VARCHAR,
                reason VARCHAR,
                sol_equity DOUBLE,
                daily_realized_sol DOUBLE,
                circuit_breaker BOOLEAN,
                mc_usd DOUBLE,
                liq_usd DOUBLE,
                soak_minutes DOUBLE,
                rsi DOUBLE,
                leg2_score DOUBLE,
                narrative_score DOUBLE,
                momentum_score DOUBLE,
                vamp_score DOUBLE,
                buy_confidence DOUBLE,
                peak_pnl_pct DOUBLE,
                hold_seconds DOUBLE,
                triggering_whales VARCHAR,
                whale_sol_flow DOUBLE,
                breakout_score INTEGER,
                breakout_state VARCHAR,
                breakout_timeframe VARCHAR,
                breakout_vol_ratio DOUBLE,
                breakout_ema_ext_pct DOUBLE,
                breakout_failed_gates VARCHAR,
                jupiter_price_impact_raw VARCHAR,
                monitor_sol_value DOUBLE,
                price_source VARCHAR,
                position_mfe_pct DOUBLE,
                position_mae_pct DOUBLE,
                pair_address VARCHAR,
                dex_id VARCHAR,
                router VARCHAR,
                route_pool_keys VARCHAR,
                pool_route_status VARCHAR,
                quote_requested_at VARCHAR,
                quote_responded_at VARCHAR,
                breach_observed_at VARCHAR,
                decision_at VARCHAR,
                queued_at VARCHAR,
                execution_completed_at VARCHAR,
                quote_age_s DOUBLE,
                trigger_to_quote_ms DOUBLE,
                execution_delay_ms DOUBLE,
                quote_deterioration_sol DOUBLE,
                monitor_tick_id VARCHAR,
                raw_row_json VARCHAR NOT NULL,
                config_id VARCHAR NOT NULL,
                deployment_revision VARCHAR NOT NULL,
                ingested_at VARCHAR NOT NULL
            )
            """
        )
        for col_def in (
            "quote_requested_at VARCHAR",
            "quote_responded_at VARCHAR",
            "breach_observed_at VARCHAR",
            "decision_at VARCHAR",
            "queued_at VARCHAR",
            "execution_completed_at VARCHAR",
            "quote_age_s DOUBLE",
            "trigger_to_quote_ms DOUBLE",
            "execution_delay_ms DOUBLE",
            "quote_deterioration_sol DOUBLE",
            "monitor_tick_id VARCHAR",
        ):
            c.execute(f"ALTER TABLE agent_actions ADD COLUMN IF NOT EXISTS {col_def}")
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS monitor_ticks (
                record_key VARCHAR PRIMARY KEY,
                row_hash VARCHAR NOT NULL,
                tick_id VARCHAR NOT NULL,
                scheduled_at VARCHAR,
                started_at VARCHAR NOT NULL,
                completed_at VARCHAR,
                inter_tick_interval_s DOUBLE,
                scheduling_drift_s DOUBLE,
                mint VARCHAR NOT NULL,
                symbol VARCHAR,
                opened_at VARCHAR,
                valuation_source VARCHAR,
                valuation_age_s DOUBLE,
                observed_sol_value DOUBLE,
                gross_pnl_pct DOUBLE,
                est_net_pnl_pct DOUBLE,
                mfe_pct DOUBLE,
                mae_pct DOUBLE,
                effective_sl_pct DOUBLE,
                trail_armed BOOLEAN,
                trail_pullback_pct DOUBLE,
                breakeven_armed BOOLEAN,
                exit_triggered BOOLEAN,
                exit_reason VARCHAR,
                threshold_breached BOOLEAN,
                breach_observed_at VARCHAR,
                raw_row_json VARCHAR NOT NULL,
                config_id VARCHAR NOT NULL,
                deployment_revision VARCHAR NOT NULL,
                ingested_at VARCHAR NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS closed_trades (
                record_key VARCHAR PRIMARY KEY,
                row_hash VARCHAR NOT NULL,
                id VARCHAR,
                timestamp VARCHAR,
                opened_at VARCHAR,
                mode VARCHAR,
                side VARCHAR,
                mint VARCHAR,
                symbol VARCHAR,
                strategy VARCHAR,
                triggering_wallets VARCHAR,
                entry_origin VARCHAR,
                exit_origin VARCHAR,
                exit_category VARCHAR,
                attribution VARCHAR,
                mixed_management BOOLEAN,
                cooldown_overridden BOOLEAN,
                cooldown_override_reason VARCHAR,
                low_volume_advisory BOOLEAN,
                entry_confidence DOUBLE,
                entry_assessment_source VARCHAR,
                entry_assessed_at VARCHAR,
                confidence_band VARCHAR,
                partial_exit_legs VARCHAR,
                entry_sol DOUBLE,
                exit_sol DOUBLE,
                pnl_sol DOUBLE,
                pnl_pct DOUBLE,
                net_pnl_known BOOLEAN,
                fee_accounting_status VARCHAR,
                partial_tp_taken BOOLEAN,
                hold_seconds DOUBLE,
                reason VARCHAR,
                raw_row_json VARCHAR NOT NULL,
                config_id VARCHAR NOT NULL,
                deployment_revision VARCHAR NOT NULL,
                ingested_at VARCHAR NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_health_observations (
                observation_id VARCHAR PRIMARY KEY,
                timestamp_utc VARCHAR NOT NULL,
                provider VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                latency_ms DOUBLE,
                rate_limited BOOLEAN,
                backoff_seconds DOUBLE,
                detail_json VARCHAR
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS config_history (
                config_id VARCHAR PRIMARY KEY,
                first_seen_at VARCHAR NOT NULL,
                last_seen_at VARCHAR NOT NULL,
                deployment_revision VARCHAR NOT NULL,
                execution_mode VARCHAR,
                entry_mode VARCHAR,
                model_id VARCHAR,
                trade_size_sol DOUBLE,
                min_confidence DOUBLE,
                min_liquidity_usd DOUBLE,
                max_chart_positions INTEGER,
                max_whale_positions INTEGER,
                config_json VARCHAR NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS archival_runs (
                run_id VARCHAR PRIMARY KEY,
                started_at VARCHAR NOT NULL,
                finished_at VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                source_type VARCHAR NOT NULL,
                details_json VARCHAR NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS archival_failures (
                failure_id VARCHAR PRIMARY KEY,
                timestamp_utc VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                error VARCHAR NOT NULL,
                recovered_at VARCHAR
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS coverage_gaps (
                gap_id VARCHAR PRIMARY KEY,
                detected_at VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                gap_type VARCHAR NOT NULL,
                previous_latest_ts VARCHAR,
                incoming_earliest_ts VARCHAR,
                gap_seconds DOUBLE,
                detail VARCHAR NOT NULL,
                resolved_at VARCHAR
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS record_conflicts (
                conflict_id VARCHAR PRIMARY KEY,
                detected_at VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                base_key VARCHAR NOT NULL,
                existing_row_hash VARCHAR NOT NULL,
                incoming_row_hash VARCHAR NOT NULL,
                conflict_reason VARCHAR NOT NULL
            )
            """
        )

    def record_configuration(
        self,
        cfg: Optional[dict[str, Any]],
        *,
        deployment_revision: str = "UNKNOWN",
        observed_at: Optional[str] = None,
    ) -> str:
        """Record an experimental configuration snapshot and return its config_id."""
        now_iso = observed_at or utc_now_iso()
        if not cfg:
            cid = "UNKNOWN_HISTORICAL"
            rev = deployment_revision or "UNKNOWN"
            cfg_json = "{}"
            existing = self._conn.execute("SELECT config_id FROM config_history WHERE config_id = ?", [cid]).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO config_history (
                        config_id, first_seen_at, last_seen_at, deployment_revision,
                        execution_mode, entry_mode, model_id, trade_size_sol,
                        min_confidence, min_liquidity_usd, max_chart_positions,
                        max_whale_positions, config_json
                    ) VALUES (?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, ?)
                    """,
                    [cid, now_iso, now_iso, rev, cfg_json],
                )
            return cid

        safe_cfg = {k: v for k, v in cfg.items() if not any(s in k.upper() for s in ("KEY", "SECRET", "TOKEN", "PASSWORD"))}
        rev = deployment_revision or "UNKNOWN"
        cid = config_hash({"deployment_revision": rev, **safe_cfg})
        existing = self._conn.execute("SELECT config_id FROM config_history WHERE config_id = ?", [cid]).fetchone()
        if existing is not None:
            self._conn.execute(
                "UPDATE config_history SET last_seen_at = ? WHERE config_id = ?",
                [now_iso, cid],
            )
            return cid

        entry_mode = safe_cfg.get("entry_mode") or (
            "GEMINI_AUTONOMOUS_ENTRY" if safe_cfg.get("gemini_autonomous_entry_enabled") else None
        )
        min_conf = safe_cfg.get("gemini_autonomous_min_confidence") or safe_cfg.get("ai_directed_min_confidence")
        min_liq = safe_cfg.get("gemini_autonomous_min_liquidity_usd")
        self._conn.execute(
            """
            INSERT INTO config_history (
                config_id, first_seen_at, last_seen_at, deployment_revision,
                execution_mode, entry_mode, model_id, trade_size_sol,
                min_confidence, min_liquidity_usd, max_chart_positions,
                max_whale_positions, config_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                cid,
                now_iso,
                now_iso,
                rev,
                safe_cfg.get("execution_mode"),
                entry_mode,
                safe_cfg.get("decision_model") or safe_cfg.get("model_id"),
                _to_float(safe_cfg.get("trade_size_sol")),
                _to_float(min_conf),
                _to_float(min_liq),
                _to_int(safe_cfg.get("max_chart_positions")),
                _to_int(safe_cfg.get("max_whale_positions")),
                json.dumps(safe_cfg, sort_keys=True, separators=(",", ":")),
            ],
        )
        return cid

    def record_provider_health(self, telemetry_payload: dict[str, Any], *, observed_at: Optional[str] = None) -> int:
        """Persist provider health and latency observations from /api/telemetry.

        Reconciles the live ``provider_telemetry`` structure (``geckoterminal``,
        ``gemini_decisions``, etc.) as well as legacy ``*_health`` keys,
        distinguishing cumulative counters from point-in-time / interval metrics
        and preserving missing fields as NULL rather than fabricating zero errors.
        """
        now_iso = observed_at or utc_now_iso()
        inserted = 0
        providers: list[tuple[str, dict[str, Any]]] = []
        seen_names: set[str] = set()

        pt = telemetry_payload.get("provider_telemetry")
        if isinstance(pt, dict):
            pt_map = {
                "birdeye": "birdeye",
                "geckoterminal": "geckoterminal",
                "gemini_decisions": "gemini",
                "gemini": "gemini",
                "jupiter": "jupiter",
                "helius": "helius",
            }
            for src_key, val in pt.items():
                if isinstance(val, dict):
                    pname = pt_map.get(str(src_key), str(src_key))
                    providers.append((pname, val))
                    seen_names.add(pname)

        for key, pname in (
            ("geckoterminal_health", "geckoterminal"),
            ("gemini_health", "gemini"),
            ("jupiter_health", "jupiter"),
            ("helius_health", "helius"),
        ):
            val = telemetry_payload.get(key)
            if isinstance(val, dict) and pname not in seen_names:
                providers.append((pname, val))
                seen_names.add(pname)
        if isinstance(telemetry_payload.get("provider_health"), dict):
            for pname, val in telemetry_payload["provider_health"].items():
                if isinstance(val, dict) and str(pname) not in seen_names:
                    providers.append((str(pname), val))
                    seen_names.add(str(pname))

        with self.transaction() as c:
            for pname, info in providers:
                obs_id = f"{pname}:{now_iso}:{uuid.uuid4().hex[:8]}"
                backoff_active = info.get("active_backoff")
                if backoff_active is None:
                    backoff_active = info.get("backoff_active")
                rate_lim_raw = info.get("rate_limited")
                if rate_lim_raw is None and backoff_active is not None:
                    rate_lim_raw = bool(backoff_active)
                rate_limited = _to_bool(rate_lim_raw) if rate_lim_raw is not None else None

                if info.get("status"):
                    status = str(info["status"])
                elif backoff_active:
                    status = "BACKOFF"
                elif pname == "gemini" and (info.get("total_autonomous_calls") or 0) == 0 and not info.get("last_assessed_at"):
                    status = "IDLE"
                else:
                    status = "OK"

                latency_raw = info.get("latency_ms")
                if latency_raw is None:
                    latency_raw = info.get("avg_latency_ms")
                if latency_raw is None:
                    latency_raw = info.get("last_latency_ms")

                backoff_sec_raw = info.get("backoff_remaining_seconds")
                if backoff_sec_raw is None:
                    backoff_sec_raw = info.get("backoff_seconds")

                structured_detail = {
                    "raw": info,
                    "cumulative_counters": {
                        k: info[k]
                        for k in (
                            "total_requests",
                            "successful_requests",
                            "http_429_count",
                            "cache_hits",
                            "total_autonomous_calls",
                        )
                        if k in info
                    },
                    "interval_observations": {
                        k: info[k]
                        for k in (
                            "requests_last_60s",
                            "rate_limit_budget_max",
                            "rate_limit_window_seconds",
                            "active_backoff",
                            "backoff_remaining_seconds",
                            "enrichment_queue_depth",
                            "latest_data_age_seconds",
                            "last_latency_ms",
                            "avg_latency_ms",
                            "last_assessed_at",
                        )
                        if k in info
                    },
                }
                c.execute(
                    """
                    INSERT INTO provider_health_observations (
                        observation_id, timestamp_utc, provider, status, latency_ms,
                        rate_limited, backoff_seconds, detail_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        obs_id,
                        now_iso,
                        pname,
                        status,
                        _to_float(latency_raw),
                        rate_limited,
                        _to_float(backoff_sec_raw),
                        json.dumps(structured_detail, sort_keys=True, separators=(",", ":")),
                    ],
                )
                inserted += 1
        return inserted

    def record_failure(self, dataset: str, error: str, *, timestamp_utc: Optional[str] = None) -> None:
        now_iso = timestamp_utc or utc_now_iso()
        fid = f"{dataset}:{now_iso}:{uuid.uuid4().hex[:8]}"
        self._conn.execute(
            "INSERT INTO archival_failures (failure_id, timestamp_utc, dataset, error, recovered_at) VALUES (?, ?, ?, ?, NULL)",
            [fid, now_iso, dataset, error],
        )

    def mark_failures_recovered(self, dataset: str, *, recovered_at: Optional[str] = None) -> None:
        now_iso = recovered_at or utc_now_iso()
        self._conn.execute(
            "UPDATE archival_failures SET recovered_at = ? WHERE dataset = ? AND recovered_at IS NULL",
            [now_iso, dataset],
        )

    def record_coverage_gap(self, gap: dict[str, Any], *, detected_at: Optional[str] = None) -> None:
        now_iso = detected_at or utc_now_iso()
        gid = f"{gap.get('dataset')}:{gap.get('type')}:{now_iso}:{uuid.uuid4().hex[:8]}"
        self._conn.execute(
            """
            INSERT INTO coverage_gaps (
                gap_id, detected_at, dataset, gap_type, previous_latest_ts,
                incoming_earliest_ts, gap_seconds, detail, resolved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            [
                gid,
                now_iso,
                str(gap.get("dataset") or ""),
                str(gap.get("type") or "SUSPECTED_DISCONTINUITY"),
                gap.get("previous_latest_ts"),
                gap.get("incoming_earliest_ts"),
                _to_float(gap.get("gap_seconds")),
                str(gap.get("detail") or ""),
            ],
        )

    def record_archival_run(
        self,
        *,
        started_at: str,
        finished_at: str,
        status: str,
        source_type: str,
        details: dict[str, Any],
    ) -> None:
        rid = f"run:{started_at}:{uuid.uuid4().hex[:8]}"
        self._conn.execute(
            "INSERT INTO archival_runs (run_id, started_at, finished_at, status, source_type, details_json) VALUES (?, ?, ?, ?, ?, ?)",
            [rid, started_at, finished_at, status, source_type, json.dumps(details, sort_keys=True, separators=(",", ":"))],
        )

    def _upsert_assessment(
        self,
        conn: duckdb.DuckDBPyConnection,
        row: dict[str, str],
        *,
        observed_at: str,
    ) -> Optional[str]:
        aid = (row.get("assessment_id") or "").strip()
        if not aid:
            return None
        phash = assessment_payload_hash(row)
        akey = f"{aid}:{phash[:16]}"
        existing = conn.execute(
            "SELECT assessment_key FROM ai_assessments WHERE assessment_key = ?",
            [akey],
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE ai_assessments SET last_seen_at = ?, observation_count = observation_count + 1 WHERE assessment_key = ?",
                [observed_at, akey],
            )
            return akey

        # Check if same assessment_id exists with a different payload hash
        other = conn.execute(
            "SELECT assessment_key, payload_hash FROM ai_assessments WHERE assessment_id = ? AND payload_hash != ?",
            [aid, phash],
        ).fetchall()
        conflict_flag = len(other) > 0
        if conflict_flag:
            conn.execute(
                "UPDATE ai_assessments SET conflict_flag = TRUE WHERE assessment_id = ?",
                [aid],
            )
            for _, other_hash in other:
                conn.execute(
                    """
                    INSERT INTO record_conflicts (
                        conflict_id, detected_at, dataset, base_key,
                        existing_row_hash, incoming_row_hash, conflict_reason
                    ) VALUES (?, ?, 'ai_assessments', ?, ?, ?, 'assessment_id_payload_mismatch')
                    """,
                    [f"asmt:{uuid.uuid4().hex[:12]}", observed_at, aid, other_hash, phash],
                )

        conn.execute(
            """
            INSERT INTO ai_assessments (
                assessment_key, assessment_id, payload_hash, mint, symbol, phase, action,
                confidence, narrative_strength, momentum_quality, is_copycat_vamp,
                vamp_mode, vamp_classification, vamp_evidence_status, model_id,
                assessment_source, assessed_at, from_narrative_cache, cache_age_seconds,
                rationale, local_rationale_summary, submitted_questions_json,
                supplied_context_json, returned_scores_json, first_seen_at, last_seen_at,
                observation_count, conflict_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            [
                akey,
                aid,
                phash,
                row.get("mint"),
                row.get("symbol"),
                row.get("phase"),
                row.get("action"),
                _to_float(row.get("confidence")),
                _to_float(row.get("narrative_strength")),
                _to_float(row.get("momentum_quality")),
                _to_bool(row.get("is_copycat_vamp")),
                row.get("vamp_mode"),
                row.get("vamp_classification"),
                row.get("vamp_evidence_status"),
                row.get("model_id"),
                row.get("assessment_source"),
                row.get("assessed_at"),
                _to_bool(row.get("from_narrative_cache")),
                _to_float(row.get("cache_age_seconds")),
                row.get("rationale"),
                row.get("local_rationale_summary"),
                row.get("submitted_questions_json"),
                row.get("supplied_context_json"),
                row.get("returned_scores_json"),
                observed_at,
                observed_at,
                conflict_flag,
            ],
        )
        return akey

    def ingest_dataset(
        self,
        *,
        dataset_name: str,
        rows: list[dict[str, str]],
        key_fn: Callable[[dict[str, str]], str],
        allow_update: bool,
        config_id: str = "UNKNOWN_HISTORICAL",
        deployment_revision: str = "UNKNOWN",
        ingested_at: Optional[str] = None,
    ) -> dict[str, int]:
        """Transactionally and idempotently ingest rows into the research database."""
        now_iso = ingested_at or utc_now_iso()
        table_map = {
            "discovery_telemetry": "discovery_events",
            "decisions": "decision_events",
            "actions": "agent_actions",
            "closed_trades": "closed_trades",
            "monitor_ticks": "monitor_ticks",
        }
        table = table_map[dataset_name]
        added = 0
        updated = 0
        duplicates = 0
        conflicts = 0

        with self.transaction() as c:
            existing_rows = c.execute(f"SELECT record_key, row_hash, raw_row_json FROM {table}").fetchall()
            existing_by_key: dict[str, tuple[str, str]] = {r[0]: (r[1], r[2]) for r in existing_rows}
            seen_hashes: set[str] = {r[1] for r in existing_rows}

            for raw in rows:
                norm = {str(k): ("" if v is None else str(v)) for k, v in raw.items()}
                base_key = key_fn(norm)
                rhash = canonical_row_hash(norm)
                raw_json = json.dumps(norm, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

                akey = self._upsert_assessment(c, norm, observed_at=now_iso) if dataset_name == "decisions" else None

                prev = existing_by_key.get(base_key)
                if prev is not None:
                    prev_hash, prev_raw_json = prev
                    if prev_hash == rhash:
                        duplicates += 1
                        continue
                    if allow_update:
                        # Update mutable row in place if same key; record conflict if immutable core changed
                        prev_dict = json.loads(prev_raw_json)
                        changed_keys = {
                            k for k in (set(prev_dict.keys()) | set(norm.keys()))
                            if prev_dict.get(k, "") != norm.get(k, "")
                        }
                        if dataset_name == "decisions" and not changed_keys.issubset(MUTABLE_DECISION_FIELDS):
                            # Preserve conflicting historical record under versioned key
                            conflict_key = f"{base_key}#conflict:{rhash[:12]}"
                            if conflict_key in existing_by_key:
                                duplicates += 1
                                continue
                            c.execute(
                                """
                                INSERT INTO record_conflicts (
                                    conflict_id, detected_at, dataset, base_key,
                                    existing_row_hash, incoming_row_hash, conflict_reason
                                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                                """,
                                [
                                    f"conf:{uuid.uuid4().hex[:12]}",
                                    now_iso,
                                    dataset_name,
                                    base_key,
                                    prev_hash,
                                    rhash,
                                    f"immutable_fields_changed:{','.join(sorted(changed_keys))}",
                                ],
                            )
                            conflicts += 1
                            target_key = conflict_key
                            self._insert_row(c, dataset_name, target_key, rhash, raw_json, norm, akey, config_id, deployment_revision, now_iso)
                            existing_by_key[target_key] = (rhash, raw_json)
                            seen_hashes.add(rhash)
                            added += 1
                            continue

                        c.execute(f"DELETE FROM {table} WHERE record_key = ?", [base_key])
                        self._insert_row(c, dataset_name, base_key, rhash, raw_json, norm, akey, config_id, deployment_revision, now_iso)
                        existing_by_key[base_key] = (rhash, raw_json)
                        seen_hashes.add(rhash)
                        updated += 1
                        continue
                    else:
                        if rhash in seen_hashes:
                            duplicates += 1
                            continue
                        conflict_key = f"{base_key}#conflict:{rhash[:12]}"
                        if conflict_key in existing_by_key:
                            duplicates += 1
                            continue
                        c.execute(
                            """
                            INSERT INTO record_conflicts (
                                conflict_id, detected_at, dataset, base_key,
                                existing_row_hash, incoming_row_hash, conflict_reason
                            ) VALUES (?, ?, ?, ?, ?, ?, 'duplicate_key_different_payload')
                            """,
                            [f"conf:{uuid.uuid4().hex[:12]}", now_iso, dataset_name, base_key, prev_hash, rhash],
                        )
                        conflicts += 1
                        self._insert_row(c, dataset_name, conflict_key, rhash, raw_json, norm, akey, config_id, deployment_revision, now_iso)
                        existing_by_key[conflict_key] = (rhash, raw_json)
                        seen_hashes.add(rhash)
                        added += 1
                        continue

                self._insert_row(c, dataset_name, base_key, rhash, raw_json, norm, akey, config_id, deployment_revision, now_iso)
                existing_by_key[base_key] = (rhash, raw_json)
                seen_hashes.add(rhash)
                added += 1

        return {
            "added": added,
            "updated": updated,
            "duplicates": duplicates,
            "conflicts": conflicts,
            "total": len(existing_by_key),
        }

    def _insert_row(
        self,
        c: duckdb.DuckDBPyConnection,
        dataset_name: str,
        record_key: str,
        row_hash: str,
        raw_json: str,
        r: dict[str, str],
        assessment_key: Optional[str],
        config_id: str,
        deployment_revision: str,
        ingested_at: str,
    ) -> None:
        if dataset_name == "decisions":
            c.execute(
                """
                INSERT INTO decision_events (
                    record_key, row_hash, assessment_key, assessment_id, timestamp, mint, symbol,
                    phase, action, confidence, approved, entry_eligible, entry_reason,
                    blocking_reasons, advisory_flags, execution_attempted, execution_outcome,
                    setup_type, leg2_score, reassessment_reason, from_narrative_cache,
                    cache_age_seconds, assessment_source, model_id, assessed_at,
                    eligibility_gates_json, local_opportunity_signal_json,
                    raw_row_json, config_id, deployment_revision, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    record_key, row_hash, assessment_key, r.get("assessment_id"), r.get("timestamp"),
                    r.get("mint"), r.get("symbol"), r.get("phase"), r.get("action"),
                    _to_float(r.get("confidence")), _to_bool(r.get("approved")), _to_bool(r.get("entry_eligible")),
                    r.get("entry_reason"), r.get("blocking_reasons"), r.get("advisory_flags"),
                    _to_bool(r.get("execution_attempted")), r.get("execution_outcome"),
                    r.get("setup_type"), _to_float(r.get("leg2_score")), r.get("reassessment_reason"),
                    _to_bool(r.get("from_narrative_cache")), _to_float(r.get("cache_age_seconds")),
                    r.get("assessment_source"), r.get("model_id"), r.get("assessed_at"),
                    r.get("eligibility_gates_json"), r.get("local_opportunity_signal_json"),
                    raw_json, config_id, deployment_revision, ingested_at,
                ],
            )
        elif dataset_name == "discovery_telemetry":
            c.execute(
                """
                INSERT INTO discovery_events (
                    record_key, row_hash, id, timestamp_utc, mint, symbol, discovery_source,
                    stage, disposition, reason, mc_usd, liq_usd, vol_1h_usd, pool_age_seconds,
                    rank_score, provenance, thresholds_json, raw_row_json,
                    config_id, deployment_revision, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    record_key, row_hash, r.get("id"), r.get("timestamp_utc"), r.get("mint"),
                    r.get("symbol"), r.get("discovery_source"), r.get("stage"), r.get("disposition"),
                    r.get("reason"), _to_float(r.get("mc_usd")), _to_float(r.get("liq_usd")),
                    _to_float(r.get("vol_1h_usd")), _to_float(r.get("pool_age_seconds")),
                    _to_float(r.get("rank_score")), r.get("provenance"), r.get("thresholds_json"),
                    raw_json, config_id, deployment_revision, ingested_at,
                ],
            )
        elif dataset_name == "actions":
            c.execute(
                """
                INSERT INTO agent_actions (
                    record_key, row_hash, timestamp_utc, bot, mode, action, symbol, asset_id,
                    qty, notional, unit, price_or_value, pnl_amount, pnl_pct, strategy, reason,
                    sol_equity, daily_realized_sol, circuit_breaker, mc_usd, liq_usd, soak_minutes,
                    rsi, leg2_score, narrative_score, momentum_score, vamp_score, buy_confidence,
                    peak_pnl_pct, hold_seconds, triggering_whales, whale_sol_flow, breakout_score,
                    breakout_state, breakout_timeframe, breakout_vol_ratio, breakout_ema_ext_pct,
                    breakout_failed_gates, jupiter_price_impact_raw, monitor_sol_value,
                    price_source, position_mfe_pct, position_mae_pct, pair_address, dex_id,
                    router, route_pool_keys, pool_route_status,
                    quote_requested_at, quote_responded_at, breach_observed_at, decision_at,
                    queued_at, execution_completed_at, quote_age_s, trigger_to_quote_ms,
                    execution_delay_ms, quote_deterioration_sol, monitor_tick_id,
                    raw_row_json, config_id, deployment_revision, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    record_key, row_hash, r.get("timestamp_utc"), r.get("bot"), r.get("mode"),
                    r.get("action"), r.get("symbol"), r.get("asset_id"), _to_float(r.get("qty")),
                    _to_float(r.get("notional")), r.get("unit"), _to_float(r.get("price_or_value")),
                    _to_float(r.get("pnl_amount")), _to_float(r.get("pnl_pct")), r.get("strategy"),
                    r.get("reason"), _to_float(r.get("sol_equity")), _to_float(r.get("daily_realized_sol")),
                    _to_bool(r.get("circuit_breaker")), _to_float(r.get("mc_usd")), _to_float(r.get("liq_usd")),
                    _to_float(r.get("soak_minutes")), _to_float(r.get("rsi")), _to_float(r.get("leg2_score")),
                    _to_float(r.get("narrative_score")), _to_float(r.get("momentum_score")),
                    _to_float(r.get("vamp_score")), _to_float(r.get("buy_confidence")),
                    _to_float(r.get("peak_pnl_pct")), _to_float(r.get("hold_seconds")),
                    r.get("triggering_whales"), _to_float(r.get("whale_sol_flow")),
                    _to_int(r.get("breakout_score")), r.get("breakout_state"), r.get("breakout_timeframe"),
                    _to_float(r.get("breakout_vol_ratio")), _to_float(r.get("breakout_ema_ext_pct")),
                    r.get("breakout_failed_gates"), r.get("jupiter_price_impact_raw"),
                    _to_float(r.get("monitor_sol_value")), r.get("price_source"),
                    _to_float(r.get("position_mfe_pct")), _to_float(r.get("position_mae_pct")),
                    r.get("pair_address"), r.get("dex_id"), r.get("router"),
                    r.get("route_pool_keys"), r.get("pool_route_status"),
                    r.get("quote_requested_at"), r.get("quote_responded_at"),
                    r.get("breach_observed_at"), r.get("decision_at"), r.get("queued_at"),
                    r.get("execution_completed_at"), _to_float(r.get("quote_age_s")),
                    _to_float(r.get("trigger_to_quote_ms")), _to_float(r.get("execution_delay_ms")),
                    _to_float(r.get("quote_deterioration_sol")), r.get("monitor_tick_id"),
                    raw_json, config_id, deployment_revision, ingested_at,
                ],
            )
        elif dataset_name == "monitor_ticks":
            c.execute(
                """
                INSERT INTO monitor_ticks (
                    record_key, row_hash, tick_id, scheduled_at, started_at, completed_at,
                    inter_tick_interval_s, scheduling_drift_s, mint, symbol, opened_at,
                    valuation_source, valuation_age_s, observed_sol_value, gross_pnl_pct,
                    est_net_pnl_pct, mfe_pct, mae_pct, effective_sl_pct, trail_armed,
                    trail_pullback_pct, breakeven_armed, exit_triggered, exit_reason,
                    threshold_breached, breach_observed_at,
                    raw_row_json, config_id, deployment_revision, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    record_key, row_hash, r.get("tick_id"), r.get("scheduled_at"),
                    r.get("started_at"), r.get("completed_at"),
                    _to_float(r.get("inter_tick_interval_s")), _to_float(r.get("scheduling_drift_s")),
                    r.get("mint"), r.get("symbol"), r.get("opened_at"),
                    r.get("valuation_source"), _to_float(r.get("valuation_age_s")),
                    _to_float(r.get("observed_sol_value")), _to_float(r.get("gross_pnl_pct")),
                    _to_float(r.get("est_net_pnl_pct")), _to_float(r.get("mfe_pct")),
                    _to_float(r.get("mae_pct")), _to_float(r.get("effective_sl_pct")),
                    _to_bool(r.get("trail_armed")), _to_float(r.get("trail_pullback_pct")),
                    _to_bool(r.get("breakeven_armed")), _to_bool(r.get("exit_triggered")),
                    r.get("exit_reason"), _to_bool(r.get("threshold_breached")),
                    r.get("breach_observed_at"),
                    raw_json, config_id, deployment_revision, ingested_at,
                ],
            )
        elif dataset_name == "closed_trades":
            c.execute(
                """
                INSERT INTO closed_trades (
                    record_key, row_hash, id, timestamp, opened_at, mode, side, mint, symbol,
                    strategy, triggering_wallets, entry_origin, exit_origin, exit_category,
                    attribution, mixed_management, cooldown_overridden, cooldown_override_reason,
                    low_volume_advisory, entry_confidence, entry_assessment_source, entry_assessed_at,
                    confidence_band, partial_exit_legs, entry_sol, exit_sol, pnl_sol, pnl_pct,
                    net_pnl_known, fee_accounting_status, partial_tp_taken, hold_seconds, reason,
                    raw_row_json, config_id, deployment_revision, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    record_key, row_hash, r.get("id"), r.get("timestamp"), r.get("opened_at"),
                    r.get("mode"), r.get("side"), r.get("mint"), r.get("symbol"), r.get("strategy"),
                    r.get("triggering_wallets"), r.get("entry_origin"), r.get("exit_origin"),
                    r.get("exit_category"), r.get("attribution"), _to_bool(r.get("mixed_management")),
                    _to_bool(r.get("cooldown_overridden")), r.get("cooldown_override_reason"),
                    _to_bool(r.get("low_volume_advisory")), _to_float(r.get("entry_confidence")),
                    r.get("entry_assessment_source"), r.get("entry_assessed_at"), r.get("confidence_band"),
                    r.get("partial_exit_legs"), _to_float(r.get("entry_sol")), _to_float(r.get("exit_sol")),
                    _to_float(r.get("pnl_sol")), _to_float(r.get("pnl_pct")),
                    _to_bool(r.get("net_pnl_known")), r.get("fee_accounting_status"),
                    _to_bool(r.get("partial_tp_taken")), _to_float(r.get("hold_seconds")),
                    r.get("reason"), raw_json, config_id, deployment_revision, ingested_at,
                ],
            )

    def verify_reconstruction(self, dataset_name: str, source_rows: list[dict[str, str]]) -> dict[str, Any]:
        """Verify that every source row's canonical SHA-256 hash is recoverable from raw_row_json."""
        table_map = {
            "discovery_telemetry": "discovery_events",
            "decisions": "decision_events",
            "actions": "agent_actions",
            "closed_trades": "closed_trades",
            "monitor_ticks": "monitor_ticks",
        }
        table = table_map[dataset_name]
        db_raws = [r[0] for r in self._conn.execute(f"SELECT raw_row_json FROM {table}").fetchall()]
        reconstructed_hashes = {canonical_row_hash(json.loads(raw)) for raw in db_raws}
        source_hashes = {canonical_row_hash({str(k): ("" if v is None else str(v)) for k, v in r.items()}) for r in source_rows}
        missing = source_hashes - reconstructed_hashes
        return {
            "source_unique_hashes": len(source_hashes),
            "db_rows": len(db_raws),
            "missing_hashes": len(missing),
            "verified": len(missing) == 0,
        }

    def backup_to_parquet(self, backup_dir: Path) -> dict[str, Any]:
        """Checkpoint DuckDB and export ZSTD-compressed Parquet backups with SHA-256 checksums."""
        self.checkpoint()
        backup_dir.mkdir(parents=True, exist_ok=True)
        tables = (
            "ai_assessments",
            "decision_events",
            "discovery_events",
            "agent_actions",
            "closed_trades",
            "monitor_ticks",
            "provider_health_observations",
            "config_history",
            "archival_runs",
            "archival_failures",
            "coverage_gaps",
            "record_conflicts",
        )
        manifest: dict[str, Any] = {}
        for tbl in tables:
            target = backup_dir / f"{tbl}.parquet"
            fd, tmp_name = tempfile.mkstemp(prefix=f".{tbl}.", suffix=".parquet.tmp", dir=str(backup_dir))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                self._conn.execute(
                    f"COPY (SELECT * FROM {tbl}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 50000)",
                    [str(tmp_path)],
                )
                cnt = int(self._conn.execute("SELECT COUNT(*) FROM read_parquet(?)", [str(tmp_path)]).fetchone()[0])
                expected = int(self._conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                if cnt != expected:
                    raise RuntimeError(f"Backup verification failed for {tbl}: {cnt} != {expected}")
                os.replace(tmp_path, target)
                sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
                manifest[tbl] = {"rows": cnt, "bytes": target.stat().st_size, "sha256": sha256}
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
        return manifest
