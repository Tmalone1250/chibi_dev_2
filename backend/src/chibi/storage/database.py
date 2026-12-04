"""Isolated DuckDB connection and foundation schema manager for CHIBI Terminal.

Uses a dedicated database path (default: data/chibi_terminal.duckdb) so legacy
autonomous trading databases (e.g. chibi_agent.duckdb) are never opened, altered,
migrated, or overwritten.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import duckdb

from chibi.storage.memory_guard import configure_duckdb_connection

logger = logging.getLogger("chibi.storage.database")

SCHEMA_VERSION = 1


class TerminalDatabase:
    """Thread-safe DuckDB wrapper with bounded memory/thread configuration."""

    def __init__(
        self,
        db_path: str | Path = "data/chibi_terminal.duckdb",
        *,
        memory_limit: str = "256MB",
        threads: int = 2,
    ) -> None:
        self._raw_path = str(db_path)
        self._memory_limit = memory_limit
        self._threads = int(threads)
        self._lock = threading.RLock()
        self._closed = False

        if self._raw_path != ":memory:":
            path = Path(self._raw_path)
            path.parent.mkdir(parents=True, exist_ok=True)

        self._conn = duckdb.connect(self._raw_path)
        configure_duckdb_connection(
            self._conn,
            memory_limit=self._memory_limit,
            threads=self._threads,
        )
        self._init_schema()

    @property
    def db_path(self) -> str:
        return self._raw_path

    @property
    def memory_limit(self) -> str:
        return self._memory_limit

    @property
    def threads(self) -> int:
        return self._threads

    def _init_schema(self) -> None:
        """Create minimal Step 1 foundation metadata tables."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    description VARCHAR NOT NULL,
                    applied_at VARCHAR NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS terminal_metadata (
                    key VARCHAR PRIMARY KEY,
                    value VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            existing = self._conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?",
                [SCHEMA_VERSION],
            ).fetchone()
            if not existing:
                self._conn.execute(
                    "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                    [SCHEMA_VERSION, "Step 1 clean terminal foundation", now_iso],
                )
            self._conn.execute(
                """
                INSERT INTO terminal_metadata (key, value, updated_at)
                VALUES ('foundation_phase', 'step-1-foundation', ?)
                ON CONFLICT (key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                [now_iso],
            )

    def get_schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
            return int(row[0]) if row else 0

    def get_metadata(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM terminal_metadata WHERE key = ?",
                [key],
            ).fetchone()
            return str(row[0]) if row else None

    def set_metadata(self, key: str, value: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO terminal_metadata (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                [key, value, now_iso],
            )

    def health_check(self) -> dict[str, Any]:
        """Verify DuckDB connectivity and schema readiness."""
        if self._closed:
            return {
                "status": "error",
                "path": self._raw_path,
                "schema_version": 0,
                "memory_limit": self._memory_limit,
                "threads": self._threads,
                "detail": "Database connection is closed",
            }
        try:
            with self._lock:
                probe = self._conn.execute("SELECT 1").fetchone()
                version = self.get_schema_version()
            if not probe or int(probe[0]) != 1:
                raise RuntimeError("Unexpected probe result")
            return {
                "status": "ok",
                "path": self._raw_path,
                "schema_version": version,
                "memory_limit": self._memory_limit,
                "threads": self._threads,
                "detail": None,
            }
        except Exception as exc:
            logger.warning("DuckDB health check failed: %s", exc)
            return {
                "status": "error",
                "path": self._raw_path,
                "schema_version": 0,
                "memory_limit": self._memory_limit,
                "threads": self._threads,
                "detail": str(exc),
            }

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True
