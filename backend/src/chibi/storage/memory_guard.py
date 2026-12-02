"""Raspberry Pi-friendly memory guards, cache eviction, and DuckDB retention."""

from __future__ import annotations

import json
import logging
import resource
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from chibi.storage.archiver import archive_actions_rows, archive_decisions_rows
from chibi.storage.repositories import ACTION_LOG_COLUMNS

logger = logging.getLogger("chibi.memory_guard")

MEMORY_LOG_INTERVAL_SECONDS = 600.0
_last_memory_log_ts: float = 0.0


def configure_duckdb_connection(
    conn: Any,
    *,
    memory_limit: str = "256MB",
    threads: int = 2,
) -> None:
    """Apply Raspberry Pi 4/5 safe DuckDB memory & thread limits."""
    conn.execute(f"SET memory_limit = '{memory_limit}'")
    conn.execute(f"SET threads = {int(threads)}")
    conn.execute("SET preserve_insertion_order = false")


def prune_timestamped_cache(
    cache: dict[str, dict[str, Any]],
    *,
    max_entries: int,
    ttl_seconds: float,
    now: Optional[float] = None,
    ts_key: str = "fetched_at",
) -> int:
    """Evict expired entries (respecting backoff_until) then oldest down to max_entries."""
    now_ts = time.time() if now is None else now
    removed = 0

    expired_keys = []
    for k, entry in list(cache.items()):
        backoff_until = float(entry.get("backoff_until") or 0.0)
        if now_ts < backoff_until:
            continue
        ts = float(entry.get(ts_key) or 0.0)
        if (now_ts - ts) > ttl_seconds:
            expired_keys.append(k)
    for k in expired_keys:
        cache.pop(k, None)
        removed += 1

    if len(cache) > max_entries:
        ordered = sorted(
            cache.items(),
            key=lambda kv: float(kv[1].get(ts_key) or 0.0),
        )
        excess = len(cache) - max_entries
        for k, _ in ordered[:excess]:
            cache.pop(k, None)
            removed += 1

    return removed


def prune_duckdb_tables(
    db: Any,
    *,
    now: Optional[datetime] = None,
    archive_dir: Optional[str] = None,
) -> dict[str, int]:
    """Prune bounded history tables under db._lock to keep DuckDB footprint small."""
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    cutoff_48h = (now_dt - timedelta(hours=48)).isoformat()
    stats: dict[str, int] = {}
    to_archive_decisions: list[dict[str, Any]] = []
    to_archive_actions: list[dict[str, Any]] = []

    with db._lock:
        conn = db._conn
        conn.execute("DELETE FROM cooldowns WHERE expires_at <= ?", [now_iso])
        conn.execute("DELETE FROM whale_events WHERE timestamp_utc < ?", [cutoff_48h])
        conn.execute(
            """
            DELETE FROM whale_events
            WHERE signature NOT IN (
                SELECT signature FROM whale_events
                ORDER BY timestamp_utc DESC
                LIMIT 2000
            )
            """
        )
        conn.execute("DELETE FROM whale_signals WHERE last_seen_utc < ?", [cutoff_48h])
        conn.execute("DELETE FROM whale_decisions WHERE updated_at < ?", [cutoff_48h])
        conn.execute("DELETE FROM social_signals WHERE last_seen_utc < ?", [cutoff_48h])
        conn.execute(
            """
            DELETE FROM x_seen_tweets
            WHERE tweet_id NOT IN (
                SELECT tweet_id FROM x_seen_tweets
                ORDER BY fetched_at_utc DESC
                LIMIT 2000
            )
            """
        )
        if archive_dir:
            old_dec_rows = conn.execute(
                """
                SELECT id, timestamp, mint, symbol, phase, action, confidence, scores_json, rationale
                FROM decisions_log
                WHERE id NOT IN (
                    SELECT id FROM decisions_log
                    ORDER BY id DESC
                    LIMIT 1000
                )
                ORDER BY id ASC
                """
            ).fetchall()
            for r in old_dec_rows:
                try:
                    sc = json.loads(r[7]) if r[7] else {}
                except Exception:
                    sc = {}
                to_archive_decisions.append(
                    {
                        "id": r[0],
                        "timestamp": r[1],
                        "mint": r[2],
                        "symbol": r[3],
                        "phase": r[4],
                        "action": r[5],
                        "confidence": r[6],
                        "scores": sc,
                        "rationale": r[8],
                    }
                )
        conn.execute(
            """
            DELETE FROM decisions_log
            WHERE id NOT IN (
                SELECT id FROM decisions_log
                ORDER BY id DESC
                LIMIT 1000
            )
            """
        )
        if archive_dir:
            action_cols_sql = ", ".join(ACTION_LOG_COLUMNS)
            old_action_rows = conn.execute(
                f"""
                SELECT {action_cols_sql}
                FROM action_log
                WHERE id NOT IN (
                    SELECT id FROM action_log
                    ORDER BY id DESC
                    LIMIT 20000
                )
                ORDER BY id ASC
                """
            ).fetchall()
            for r in old_action_rows:
                to_archive_actions.append(dict(zip(ACTION_LOG_COLUMNS, r)))
        conn.execute(
            """
            DELETE FROM action_log
            WHERE id NOT IN (
                SELECT id FROM action_log
                ORDER BY id DESC
                LIMIT 20000
            )
            """
        )
        conn.execute(
            """
            DELETE FROM monitor_ticks
            WHERE id NOT IN (
                SELECT id FROM monitor_ticks
                ORDER BY id DESC
                LIMIT 5000
            )
            """
        )
        stats["pruned"] = 1
    if archive_dir and to_archive_decisions:
        try:
            stats["archived_decisions"] = archive_decisions_rows(
                to_archive_decisions, archive_dir=archive_dir
            )
        except Exception as exc:
            logger.warning("Failed archiving pruned decisions: %s", exc)
    if archive_dir and to_archive_actions:
        try:
            stats["archived_actions"] = archive_actions_rows(
                to_archive_actions, archive_dir=archive_dir
            )
        except Exception as exc:
            logger.warning("Failed archiving pruned actions: %s", exc)
    return stats


def get_process_rss_mb() -> float:
    """Return current process resident set size (MB) from /proc/self/status or rusage."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    kb = float(line.split()[1])
                    return round(kb / 1024.0, 2)
    except OSError:
        pass
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(usage / (1024.0 * 1024.0), 2)
    return round(usage / 1024.0, 2)


def maybe_log_rss_memory(
    db: Optional[Any] = None,
    *,
    force: bool = False,
    archive_dir: Optional[str] = None,
) -> Optional[float]:
    """Every 10 minutes (or when forced), prune DuckDB tables and log RSS memory."""
    global _last_memory_log_ts
    now_ts = time.time()
    if not force and (now_ts - _last_memory_log_ts) < MEMORY_LOG_INTERVAL_SECONDS:
        return None
    _last_memory_log_ts = now_ts
    if db is not None:
        try:
            prune_duckdb_tables(db, archive_dir=archive_dir)
        except Exception as exc:
            logger.warning("Failed pruning DuckDB tables: %s", exc)
    rss_mb = get_process_rss_mb()
    logger.info("[MemoryGuard] Process RSS: %.2f MB", rss_mb)
    return rss_mb
