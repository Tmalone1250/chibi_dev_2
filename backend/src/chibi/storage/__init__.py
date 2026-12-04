"""Isolated DuckDB storage and resource/memory protections."""

from .database import SCHEMA_VERSION, TerminalDatabase
from .memory_guard import (
    configure_duckdb_connection,
    get_process_rss_mb,
    prune_timestamped_cache,
)

__all__ = [
    "SCHEMA_VERSION",
    "TerminalDatabase",
    "configure_duckdb_connection",
    "get_process_rss_mb",
    "prune_timestamped_cache",
]
