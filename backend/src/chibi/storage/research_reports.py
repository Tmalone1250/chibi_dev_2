"""Compact GitHub-accessible research summary report generator.

Reads from the independent ResearchDatabase (backend/data/research/telemetry.duckdb)
and writes bounded, analysis-ready summaries under reports/research/.
Never includes API keys, credentials, or raw unbounded telemetry blobs.
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from chibi.storage.research_db import ResearchDatabase

ALLOWLISTED_REPORT_FILES: tuple[str, ...] = (
    "latest_summary.json",
    "daily_performance.csv",
    "closed_trades.csv",
    "confidence_bands.csv",
    "entry_funnel.csv",
    "exit_statistics.csv",
    "provider_health.csv",
    "archive_health.json",
)


def _atomic_write(path: Path, content: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        return int(path.stat().st_size)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _to_csv(columns: list[str], rows: list[tuple[Any, ...]] | list[list[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for row in rows:
        w.writerow(["" if v is None else v for v in row])
    return buf.getvalue()


def generate_research_reports(
    rdb: ResearchDatabase,
    *,
    out_dir: Path,
    closed_trades_window: int = 200,
    daily_window_days: int = 30,
) -> dict[str, Any]:
    """Generate all 8 compact research reports under out_dir and return generation stats."""
    out_dir.mkdir(parents=True, exist_ok=True)
    c = rdb._conn
    generated_at = datetime.now(timezone.utc).isoformat()
    sizes: dict[str, int] = {}

    # 1. Decision & Assessment Denominators
    dec_agg = c.execute(
        """
        SELECT
            COUNT(*) AS total_evaluations,
            COUNT(DISTINCT mint) AS unique_mints_evaluated,
            SUM(CASE WHEN UPPER(COALESCE(action, '')) = 'BUY' THEN 1 ELSE 0 END) AS buy_recommendations,
            SUM(CASE WHEN UPPER(COALESCE(action, '')) = 'BUY' AND COALESCE(entry_eligible, FALSE) THEN 1 ELSE 0 END) AS qualifying_buys,
            SUM(CASE WHEN COALESCE(execution_attempted, FALSE) THEN 1 ELSE 0 END) AS execution_attempts,
            SUM(CASE WHEN UPPER(COALESCE(execution_outcome, '')) LIKE 'EXECUTED%' THEN 1 ELSE 0 END) AS executed_entries,
            SUM(CASE WHEN COALESCE(blocking_reasons, '') != '' THEN 1 ELSE 0 END) AS blocked_entries,
            MIN(NULLIF(TRIM(timestamp), '')) AS earliest_ts,
            MAX(NULLIF(TRIM(timestamp), '')) AS latest_ts
        FROM decision_events
        """
    ).fetchone()
    asmt_agg = c.execute(
        """
        SELECT
            COUNT(*) AS total_assessment_versions,
            COUNT(DISTINCT assessment_id) AS unique_assessment_ids,
            SUM(CASE WHEN COALESCE(from_narrative_cache, FALSE) = FALSE AND COALESCE(assessment_source, '') NOT LIKE '%LOCAL%' THEN 1 ELSE 0 END) AS independent_fresh_assessments,
            SUM(CASE WHEN COALESCE(conflict_flag, FALSE) THEN 1 ELSE 0 END) AS conflicted_assessments
        FROM ai_assessments
        """
    ).fetchone()

    total_evals = int(dec_agg[0] or 0)
    buy_recs = int(dec_agg[2] or 0)
    qual_buys = int(dec_agg[3] or 0)
    exec_attempts = int(dec_agg[4] or 0)
    exec_entries = int(dec_agg[5] or 0)
    blocked_entries = int(dec_agg[6] or 0)

    # 2. Closed Trades Metrics
    tr_agg = c.execute(
        """
        SELECT
            COUNT(*) AS total_closed_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN 1 ELSE 0 END) AS known_pnl_trades,
            SUM(CASE WHEN NOT COALESCE(net_pnl_known, FALSE) THEN 1 ELSE 0 END) AS unknown_pnl_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND COALESCE(pnl_sol, 0) > 0 THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND COALESCE(pnl_sol, 0) <= 0 THEN 1 ELSE 0 END) AS losses,
            ROUND(SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN COALESCE(pnl_sol, 0) ELSE 0 END), 6) AS net_pnl_sol,
            ROUND(SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND pnl_sol > 0 THEN pnl_sol ELSE 0 END), 6) AS gross_profit_sol,
            ROUND(ABS(SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND pnl_sol < 0 THEN pnl_sol ELSE 0 END)), 6) AS gross_loss_sol,
            ROUND(AVG(hold_seconds), 1) AS avg_hold_seconds,
            MIN(NULLIF(TRIM(timestamp), '')) AS earliest_trade_ts,
            MAX(NULLIF(TRIM(timestamp), '')) AS latest_trade_ts
        FROM closed_trades
        """
    ).fetchone()

    total_trades = int(tr_agg[0] or 0)
    known_pnl = int(tr_agg[1] or 0)
    unknown_pnl = int(tr_agg[2] or 0)
    wins = int(tr_agg[3] or 0)
    losses = int(tr_agg[4] or 0)
    net_pnl_sol = float(tr_agg[5] or 0.0)
    gross_profit = float(tr_agg[6] or 0.0)
    gross_loss = float(tr_agg[7] or 0.0)
    win_rate = round(wins / known_pnl, 4) if known_pnl > 0 else None
    profit_factor = round(gross_profit / gross_loss, 4) if gross_loss > 0 else None
    expectancy = round(net_pnl_sol / known_pnl, 6) if known_pnl > 0 else None

    cohorts = c.execute(
        """
        SELECT config_id, deployment_revision, execution_mode, entry_mode, model_id,
               trade_size_sol, min_confidence, min_liquidity_usd, first_seen_at, last_seen_at
        FROM config_history
        ORDER BY first_seen_at ASC
        """
    ).fetchall()

    mon_agg = c.execute(
        """
        SELECT
            COUNT(DISTINCT tick_id) AS total_monitor_ticks,
            COUNT(*) AS total_position_evaluations,
            ROUND(QUANTILE_CONT(inter_tick_interval_s, 0.50), 3) AS interval_p50_s,
            ROUND(QUANTILE_CONT(inter_tick_interval_s, 0.95), 3) AS interval_p95_s,
            ROUND(MAX(inter_tick_interval_s), 3) AS interval_max_s,
            SUM(CASE WHEN COALESCE(inter_tick_interval_s, 0) > 7.5 OR COALESCE(scheduling_drift_s, 0) > 2.5 THEN 1 ELSE 0 END) AS missed_deadlines,
            SUM(CASE WHEN COALESCE(valuation_age_s, 0) > 10.0 THEN 1 ELSE 0 END) AS stale_valuations,
            ROUND(AVG(CASE WHEN COALESCE(exit_triggered, FALSE) AND exit_reason LIKE 'HARD_STOP_LOSS%' AND effective_sl_pct IS NOT NULL AND gross_pnl_pct IS NOT NULL THEN ABS(gross_pnl_pct) - effective_sl_pct END), 2) AS sl_overshoot_avg_pct,
            ROUND(MAX(CASE WHEN COALESCE(exit_triggered, FALSE) AND exit_reason LIKE 'HARD_STOP_LOSS%' AND effective_sl_pct IS NOT NULL AND gross_pnl_pct IS NOT NULL THEN ABS(gross_pnl_pct) - effective_sl_pct END), 2) AS sl_overshoot_max_pct
        FROM monitor_ticks
        """
    ).fetchone()
    prot_agg = c.execute(
        """
        SELECT
            COUNT(*) AS exit_actions_with_telemetry,
            ROUND(QUANTILE_CONT(execution_delay_ms, 0.50), 1) AS exit_latency_p50_ms,
            ROUND(MAX(execution_delay_ms), 1) AS exit_latency_max_ms,
            ROUND(AVG(quote_deterioration_sol), 6) AS trigger_to_fill_deterioration_avg_sol,
            ROUND(MIN(quote_deterioration_sol), 6) AS trigger_to_fill_deterioration_worst_sol
        FROM agent_actions
        WHERE action IN ('SELL', 'PARTIAL_SELL')
          AND (execution_delay_ms IS NOT NULL OR quote_deterioration_sol IS NOT NULL)
        """
    ).fetchone()

    latest_summary = {
        "generated_at_utc": generated_at,
        "reporting_window": {
            "decisions_earliest": dec_agg[7],
            "decisions_latest": dec_agg[8],
            "trades_earliest": tr_agg[9],
            "trades_latest": tr_agg[10],
        },
        "decisions_and_assessments": {
            "total_evaluation_events": total_evals,
            "unique_mints_evaluated": int(dec_agg[1] or 0),
            "unique_assessment_ids": int(asmt_agg[1] or 0),
            "total_assessment_versions": int(asmt_agg[0] or 0),
            "independent_fresh_assessments": int(asmt_agg[2] or 0),
            "conflicted_assessments": int(asmt_agg[3] or 0),
            "buy_recommendations": buy_recs,
            "buy_recommendation_rate": round(buy_recs / total_evals, 4) if total_evals > 0 else None,
            "qualifying_buys": qual_buys,
            "qualifying_buy_rate": round(qual_buys / total_evals, 4) if total_evals > 0 else None,
            "execution_attempts": exec_attempts,
            "executed_entries": exec_entries,
            "execution_conversion_from_qualifying": round(exec_entries / qual_buys, 4) if qual_buys > 0 else None,
            "blocked_entries": blocked_entries,
        },
        "closed_trade_performance": {
            "total_closed_trades": total_trades,
            "known_net_pnl_trades": known_pnl,
            "unknown_net_pnl_trades": unknown_pnl,
            "wins": wins,
            "losses": losses,
            "win_rate": win_rate,
            "net_pnl_sol": net_pnl_sol,
            "gross_profit_sol": gross_profit,
            "gross_loss_sol": gross_loss,
            "profit_factor": profit_factor,
            "expectancy_sol": expectancy,
            "avg_hold_seconds": float(tr_agg[8]) if tr_agg[8] is not None else None,
        },
        "monitoring_health": {
            "total_monitor_ticks": int(mon_agg[0] or 0),
            "total_position_evaluations": int(mon_agg[1] or 0),
            "observed_interval_p50_s": float(mon_agg[2]) if mon_agg[2] is not None else None,
            "observed_interval_p95_s": float(mon_agg[3]) if mon_agg[3] is not None else None,
            "observed_interval_max_s": float(mon_agg[4]) if mon_agg[4] is not None else None,
            "missed_deadlines": int(mon_agg[5] or 0),
            "stale_valuations": int(mon_agg[6] or 0),
            "threshold_overshoot_avg_pct": float(mon_agg[7]) if mon_agg[7] is not None else None,
            "threshold_overshoot_max_pct": float(mon_agg[8]) if mon_agg[8] is not None else None,
            "protective_exit_actions_with_telemetry": int(prot_agg[0] or 0),
            "protective_exit_latency_p50_ms": float(prot_agg[1]) if prot_agg[1] is not None else None,
            "protective_exit_latency_max_ms": float(prot_agg[2]) if prot_agg[2] is not None else None,
            "trigger_to_fill_deterioration_avg_sol": float(prot_agg[3]) if prot_agg[3] is not None else None,
            "trigger_to_fill_deterioration_worst_sol": float(prot_agg[4]) if prot_agg[4] is not None else None,
        },
        "configuration_cohorts": [
            {
                "config_id": r[0],
                "deployment_revision": r[1],
                "execution_mode": r[2],
                "entry_mode": r[3],
                "model_id": r[4],
                "trade_size_sol": r[5],
                "min_confidence": r[6],
                "min_liquidity_usd": r[7],
                "first_seen_at": r[8],
                "last_seen_at": r[9],
            }
            for r in cohorts
        ],
    }
    sizes["latest_summary.json"] = _atomic_write(
        out_dir / "latest_summary.json",
        json.dumps(latest_summary, indent=2) + "\n",
    )

    # 3. daily_performance.csv (bounded rolling window)
    daily_rows = c.execute(
        f"""
        SELECT
            SUBSTR(timestamp, 1, 10) AS utc_date,
            COUNT(*) AS closed_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN 1 ELSE 0 END) AS known_pnl_trades,
            SUM(CASE WHEN NOT COALESCE(net_pnl_known, FALSE) THEN 1 ELSE 0 END) AS unknown_pnl_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND pnl_sol > 0 THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND pnl_sol <= 0 THEN 1 ELSE 0 END) AS losses,
            ROUND(SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN pnl_sol ELSE 0 END), 6) AS net_pnl_sol,
            ROUND(AVG(hold_seconds), 1) AS avg_hold_seconds
        FROM closed_trades
        WHERE timestamp IS NOT NULL AND TRIM(timestamp) != ''
        GROUP BY 1
        ORDER BY 1 DESC
        LIMIT {int(daily_window_days)}
        """
    ).fetchall()
    sizes["daily_performance.csv"] = _atomic_write(
        out_dir / "daily_performance.csv",
        _to_csv(
            ["utc_date", "closed_trades", "known_pnl_trades", "unknown_pnl_trades", "wins", "losses", "net_pnl_sol", "avg_hold_seconds"],
            daily_rows,
        ),
    )

    # 4. closed_trades.csv (bounded recent window)
    ct_cols = [
        "id", "timestamp", "opened_at", "mode", "mint", "symbol", "strategy",
        "entry_origin", "exit_origin", "exit_category", "entry_confidence",
        "confidence_band", "entry_sol", "exit_sol", "pnl_sol", "pnl_pct",
        "net_pnl_known", "fee_accounting_status", "hold_seconds", "reason",
        "config_id", "deployment_revision",
    ]
    ct_rows = c.execute(
        f"SELECT {', '.join(ct_cols)} FROM closed_trades ORDER BY timestamp DESC LIMIT {int(closed_trades_window)}"
    ).fetchall()
    sizes["closed_trades.csv"] = _atomic_write(
        out_dir / "closed_trades.csv",
        _to_csv(ct_cols, ct_rows),
    )

    # 5. confidence_bands.csv
    cb_rows = c.execute(
        """
        SELECT
            COALESCE(NULLIF(TRIM(confidence_band), ''), 'UNKNOWN') AS confidence_band,
            COUNT(*) AS closed_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN 1 ELSE 0 END) AS known_pnl_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND pnl_sol > 0 THEN 1 ELSE 0 END) AS wins,
            ROUND(SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN pnl_sol ELSE 0 END), 6) AS net_pnl_sol,
            ROUND(AVG(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN pnl_pct END), 2) AS avg_pnl_pct
        FROM closed_trades
        GROUP BY 1
        ORDER BY closed_trades DESC
        """
    ).fetchall()
    sizes["confidence_bands.csv"] = _atomic_write(
        out_dir / "confidence_bands.csv",
        _to_csv(["confidence_band", "closed_trades", "known_pnl_trades", "wins", "net_pnl_sol", "avg_pnl_pct"], cb_rows),
    )

    # 6. entry_funnel.csv
    ef_rows = c.execute(
        """
        SELECT
            stage,
            disposition,
            reason,
            COUNT(DISTINCT mint) AS unique_mints,
            COUNT(*) AS total_events
        FROM discovery_events
        GROUP BY 1, 2, 3
        ORDER BY total_events DESC
        LIMIT 50
        """
    ).fetchall()
    sizes["entry_funnel.csv"] = _atomic_write(
        out_dir / "entry_funnel.csv",
        _to_csv(["stage", "disposition", "reason", "unique_mints", "total_events"], ef_rows),
    )

    # 7. exit_statistics.csv
    ex_rows = c.execute(
        """
        SELECT
            COALESCE(NULLIF(TRIM(exit_category), ''), 'UNKNOWN') AS exit_category,
            COALESCE(NULLIF(TRIM(exit_origin), ''), 'UNKNOWN') AS exit_origin,
            COUNT(*) AS closed_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN 1 ELSE 0 END) AS known_pnl_trades,
            SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) AND pnl_sol > 0 THEN 1 ELSE 0 END) AS wins,
            ROUND(SUM(CASE WHEN COALESCE(net_pnl_known, FALSE) THEN pnl_sol ELSE 0 END), 6) AS net_pnl_sol,
            ROUND(AVG(hold_seconds), 1) AS avg_hold_seconds
        FROM closed_trades
        GROUP BY 1, 2
        ORDER BY closed_trades DESC
        """
    ).fetchall()
    sizes["exit_statistics.csv"] = _atomic_write(
        out_dir / "exit_statistics.csv",
        _to_csv(["exit_category", "exit_origin", "closed_trades", "known_pnl_trades", "wins", "net_pnl_sol", "avg_hold_seconds"], ex_rows),
    )

    # 8. provider_health.csv
    ph_rows = c.execute(
        """
        SELECT
            provider,
            COUNT(*) AS observations,
            SUM(CASE WHEN COALESCE(rate_limited, FALSE) THEN 1 ELSE 0 END) AS rate_limited_count,
            ROUND(AVG(latency_ms), 2) AS avg_latency_ms,
            MAX(timestamp_utc) AS last_observed_at
        FROM provider_health_observations
        GROUP BY 1
        ORDER BY provider ASC
        """
    ).fetchall()
    sizes["provider_health.csv"] = _atomic_write(
        out_dir / "provider_health.csv",
        _to_csv(["provider", "observations", "rate_limited_count", "avg_latency_ms", "last_observed_at"], ph_rows),
    )

    # 9. archive_health.json
    counts = {}
    for tbl in ("ai_assessments", "decision_events", "discovery_events", "agent_actions", "closed_trades", "monitor_ticks", "archival_runs", "archival_failures", "coverage_gaps", "record_conflicts"):
        counts[tbl] = int(c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
    recent_runs = c.execute(
        "SELECT run_id, started_at, finished_at, status, source_type FROM archival_runs ORDER BY finished_at DESC LIMIT 10"
    ).fetchall()
    open_gaps = c.execute(
        "SELECT gap_id, detected_at, dataset, gap_type, gap_seconds, detail FROM coverage_gaps ORDER BY detected_at DESC LIMIT 20"
    ).fetchall()
    recent_failures = c.execute(
        "SELECT failure_id, timestamp_utc, dataset, error, recovered_at FROM archival_failures ORDER BY timestamp_utc DESC LIMIT 20"
    ).fetchall()
    archive_health = {
        "generated_at_utc": generated_at,
        "table_counts": counts,
        "recent_runs": [
            {"run_id": r[0], "started_at": r[1], "finished_at": r[2], "status": r[3], "source_type": r[4]}
            for r in recent_runs
        ],
        "coverage_gaps": [
            {"gap_id": g[0], "detected_at": g[1], "dataset": g[2], "gap_type": g[3], "gap_seconds": g[4], "detail": g[5]}
            for g in open_gaps
        ],
        "recent_failures": [
            {"failure_id": f[0], "timestamp_utc": f[1], "dataset": f[2], "error": f[3], "recovered_at": f[4]}
            for f in recent_failures
        ],
    }
    sizes["archive_health.json"] = _atomic_write(
        out_dir / "archive_health.json",
        json.dumps(archive_health, indent=2) + "\n",
    )
    return sizes
