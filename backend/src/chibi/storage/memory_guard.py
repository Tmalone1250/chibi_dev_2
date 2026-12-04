"""Resource and memory protection utilities for DuckDB and bounded in-memory caches."""

from __future__ import annotations

import logging
import resource
import sys
import time
from typing import Any, Optional

logger = logging.getLogger("chibi.memory_guard")


def configure_duckdb_connection(
    conn: Any,
    *,
    memory_limit: str = "256MB",
    threads: int = 2,
) -> None:
    """Apply bounded DuckDB memory & thread limits suitable for edge/desktop hosts."""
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


def get_process_rss_mb() -> float:
    """Return current process resident set size (RSS) in MiB."""
    try:
        with open("/proc/self/statm", "r", encoding="utf-8") as fh:
            parts = fh.read().split()
            if len(parts) >= 2:
                pages = int(parts[1])
                page_size = resource.getpagesize()
                return round((pages * page_size) / (1024.0 * 1024.0), 2)
    except Exception:
        pass

    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if sys.platform == "darwin":
        return round(rss / (1024.0 * 1024.0), 2)
    return round(rss / 1024.0, 2)
