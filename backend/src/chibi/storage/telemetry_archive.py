"""Idempotent cumulative telemetry archival service for CHIBI.

Fetches CSV/JSON exports from the running local backend API (never opening
the live DuckDB file directly), drains any pre-prune in-process spool files,
merges records idempotently into daily-partitioned ZSTD Parquet files under
reports/telemetry_archive/parquet/, detects retention coverage gaps, and
atomically updates archive_manifest.json.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import duckdb
import httpx

from chibi.storage.research_db import ResearchDatabase
from chibi.storage.research_reports import generate_research_reports

logger = logging.getLogger("chibi.telemetry_archive")

ARCHIVE_SCHEMA_VERSION = "2.0.0"
EXPERIMENTAL_BASELINE_COMMIT = "b6da116"
DEFAULT_ARCHIVAL_INTERVAL_SECONDS = 900
MAX_RECORDED_FAILURES = 50

CLOSED_TRADES_COLUMNS: list[str] = [
    "id",
    "timestamp",
    "opened_at",
    "mode",
    "side",
    "mint",
    "symbol",
    "strategy",
    "triggering_wallets",
    "entry_origin",
    "exit_origin",
    "exit_category",
    "attribution",
    "mixed_management",
    "cooldown_overridden",
    "cooldown_override_reason",
    "low_volume_advisory",
    "entry_confidence",
    "entry_assessment_source",
    "entry_assessed_at",
    "confidence_band",
    "partial_exit_legs",
    "entry_sol",
    "exit_sol",
    "pnl_sol",
    "pnl_pct",
    "net_pnl_known",
    "fee_accounting_status",
    "partial_tp_taken",
    "hold_seconds",
    "reason",
]


@dataclass
class DatasetMergeStats:
    file: str
    total_archived_records: int
    added: int
    updated: int
    duplicates_skipped: int
    earliest_timestamp: Optional[str]
    latest_timestamp: Optional[str]
    columns: list[str]
    incoming_count: int
    incoming_earliest: Optional[str]
    incoming_latest: Optional[str]
    partitions: dict[str, dict[str, Any]] = field(default_factory=dict)
    total_bytes: int = 0


class ArchiveLockError(RuntimeError):
    """Raised when another archive execution already holds the lock."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_ts(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _atomic_write_text(target: Path, content: str, *, validator: Optional[Callable[[Path], None]] = None) -> None:
    """Write content to a temp file in target's directory, validate, fsync, and atomically replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if validator is not None:
            validator(tmp_path)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_csv_file(path: Path, expected_rows: int) -> None:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header:
            raise ValueError(f"Written CSV {path.name} is missing header")
        count = sum(1 for _ in reader)
        if count != expected_rows:
            raise ValueError(f"Written CSV {path.name} row count {count} != expected {expected_rows}")


def _validate_json_file(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Written JSON {path.name} is not an object")


def parse_csv_payload(text: str, *, required_columns: tuple[str, ...]) -> tuple[list[str], list[dict[str, str]]]:
    """Parse and validate a CSV export response."""
    if not text or not text.strip():
        raise ValueError("Empty CSV response")
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header or any(col == "" for col in header):
        raise ValueError("Malformed CSV header")
    missing = [c for c in required_columns if c not in header]
    if missing:
        raise ValueError(f"CSV missing required column(s): {', '.join(missing)}")
    rows: list[dict[str, str]] = []
    width = len(header)
    for line_no, raw in enumerate(reader, start=2):
        if not raw:
            continue
        if len(raw) != width:
            raise ValueError(f"Malformed CSV row at line {line_no}: expected {width} cols, got {len(raw)}")
        rows.append(dict(zip(header, raw)))
    return header, rows


def read_existing_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if not path.exists():
        return [], []
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return [], []
    reader = csv.DictReader(io.StringIO(text))
    header = list(reader.fieldnames or [])
    rows = [dict(r) for r in reader]
    return header, rows


def _render_csv(columns: list[str], rows: list[dict[str, str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(["" if row.get(col) is None else str(row.get(col, "")) for col in columns])
    return buf.getvalue()


def _discovery_key(row: dict[str, str]) -> str:
    rid = (row.get("id") or "").strip()
    if rid:
        return f"id:{rid}"
    return "|".join(
        [
            row.get("timestamp_utc", ""),
            row.get("mint", ""),
            row.get("stage", ""),
            row.get("disposition", ""),
            row.get("reason", ""),
            row.get("discovery_source", ""),
        ]
    )


def _decision_key(row: dict[str, str]) -> str:
    ts = (row.get("timestamp") or "").strip()
    aid = (row.get("assessment_id") or "").strip()
    if aid:
        return f"aid:{aid}|ts:{ts}"
    rat_hash = hashlib.sha1((row.get("rationale") or "").encode("utf-8")).hexdigest()[:12]
    return "|".join(
        [
            ts,
            row.get("mint", ""),
            row.get("phase", ""),
            row.get("action", ""),
            rat_hash,
        ]
    )


def _action_key(row: dict[str, str]) -> str:
    return "|".join(
        [
            row.get("timestamp_utc", ""),
            row.get("action", ""),
            row.get("asset_id", ""),
            row.get("symbol", ""),
            row.get("strategy", ""),
            row.get("reason", ""),
            row.get("qty", ""),
            row.get("notional", ""),
            row.get("price_or_value", ""),
            row.get("pnl_amount", ""),
            row.get("pair_address", ""),
        ]
    )


def _monitor_tick_key(row: dict[str, str]) -> str:
    tick_id = (row.get("tick_id") or "").strip()
    mint = (row.get("mint") or "").strip()
    opened = (row.get("opened_at") or "").strip()
    return f"mon:{tick_id}:{mint}:{opened}"


def _closed_trade_key(row: dict[str, str]) -> str:
    tid = (row.get("id") or "").strip()
    mint = (row.get("mint") or "").strip()
    opened = (row.get("opened_at") or "").strip()
    if tid and mint:
        return f"lifecycle:{tid}:{mint}:{opened}"
    return f"lifecycle:{mint}:{opened}:{row.get('timestamp', '')}"


def _serialize_closed_trades(trades: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, str]]]:
    rows: list[dict[str, str]] = []
    for t in trades:
        if not isinstance(t, dict):
            continue
        row: dict[str, str] = {}
        for col in CLOSED_TRADES_COLUMNS:
            val = t.get(col)
            if val is None:
                row[col] = ""
            elif isinstance(val, (list, dict)):
                row[col] = json.dumps(val, separators=(",", ":"), sort_keys=True)
            elif isinstance(val, bool):
                row[col] = "True" if val else "False"
            else:
                row[col] = str(val)
        rows.append(row)
    return list(CLOSED_TRADES_COLUMNS), rows


def merge_and_write_dataset(
    *,
    archive_path: Path,
    incoming_columns: list[str],
    incoming_rows: list[dict[str, str]],
    key_fn: Callable[[dict[str, str]], str],
    ts_col: str,
    sort_key_fn: Callable[[dict[str, str]], Any],
    allow_update: bool,
) -> DatasetMergeStats:
    """Idempotently merge incoming rows into archive_path with schema evolution and atomic write."""
    existing_cols, existing_rows = read_existing_csv(archive_path)

    # Additive schema evolution: keep existing column order, append any new columns
    merged_cols = list(existing_cols) if existing_cols else list(incoming_columns)
    for col in incoming_columns:
        if col not in merged_cols:
            merged_cols.append(col)

    records_by_key: dict[str, dict[str, str]] = {}
    for raw in existing_rows:
        norm = {col: str(raw.get(col, "") or "") for col in merged_cols}
        records_by_key[key_fn(norm)] = norm

    added = 0
    updated = 0
    duplicates_skipped = 0

    incoming_timestamps: list[str] = []
    for raw in incoming_rows:
        ts_val = (raw.get(ts_col) or "").strip()
        if ts_val:
            incoming_timestamps.append(ts_val)
        norm = {col: str(raw.get(col, "") or "") for col in merged_cols}
        k = key_fn(norm)
        prev = records_by_key.get(k)
        if prev is None:
            records_by_key[k] = norm
            added += 1
        elif allow_update:
            # Preserve previously populated non-empty fields if incoming omits an older column
            merged_row = {
                col: (norm[col] if (col in incoming_columns and norm[col] != "") else (prev.get(col, "") if col not in incoming_columns else norm[col]))
                for col in merged_cols
            }
            if merged_row != prev:
                records_by_key[k] = merged_row
                updated += 1
            else:
                duplicates_skipped += 1
        else:
            duplicates_skipped += 1

    merged_rows = sorted(records_by_key.values(), key=sort_key_fn)
    if added > 0 or updated > 0 or not archive_path.exists() or merged_cols != existing_cols:
        csv_text = _render_csv(merged_cols, merged_rows)
        _atomic_write_text(
            archive_path,
            csv_text,
            validator=lambda p: _validate_csv_file(p, len(merged_rows)),
        )

    all_ts = [str(r.get(ts_col) or "").strip() for r in merged_rows if str(r.get(ts_col) or "").strip()]
    return DatasetMergeStats(
        file=archive_path.name,
        total_archived_records=len(merged_rows),
        added=added,
        updated=updated,
        duplicates_skipped=duplicates_skipped,
        earliest_timestamp=min(all_ts) if all_ts else None,
        latest_timestamp=max(all_ts) if all_ts else None,
        columns=merged_cols,
        incoming_count=len(incoming_rows),
        incoming_earliest=min(incoming_timestamps) if incoming_timestamps else None,
        incoming_latest=max(incoming_timestamps) if incoming_timestamps else None,
    )


def _duckdb_mem_conn() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    conn.execute("SET memory_limit = '256MB'")
    conn.execute("SET threads = 2")
    conn.execute("SET preserve_insertion_order = false")
    return conn


def _partition_date_for_row(row: dict[str, str], ts_col: str) -> str:
    dt = _parse_iso_ts(row.get(ts_col))
    if dt is not None:
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
    return "unknown"


def read_parquet_partition(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Read a single Parquet partition file into (columns, rows) with string normalization."""
    if not path.exists():
        return [], []
    conn = _duckdb_mem_conn()
    try:
        rel = conn.execute("SELECT * FROM read_parquet(?)", [str(path)])
        cols = [desc[0] for desc in (rel.description or [])]
        raw_rows = rel.fetchall()
    finally:
        conn.close()
    rows = [
        {col: ("" if val is None else str(val)) for col, val in zip(cols, r)}
        for r in raw_rows
    ]
    return cols, rows


def _atomic_write_parquet(
    target: Path,
    columns: list[str],
    rows: list[dict[str, str]],
) -> int:
    """Write rows to a ZSTD Parquet file via DuckDB, validate row count, and atomically replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd_csv, tmp_csv_name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".csv.tmp", dir=str(target.parent))
    fd_pq, tmp_pq_name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".parquet.tmp", dir=str(target.parent))
    os.close(fd_pq)
    tmp_csv = Path(tmp_csv_name)
    tmp_pq = Path(tmp_pq_name)
    try:
        with os.fdopen(fd_csv, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, lineterminator="\n")
            writer.writerow(columns)
            for row in rows:
                writer.writerow(["" if row.get(col) is None else str(row.get(col, "")) for col in columns])
            fh.flush()
            os.fsync(fh.fileno())

        conn = _duckdb_mem_conn()
        try:
            conn.execute(
                """
                COPY (
                    SELECT * FROM read_csv(
                        ?,
                        header=true,
                        all_varchar=true,
                        strict_mode=false,
                        quote='"',
                        escape='"',
                        null_padding=true
                    )
                ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 50000)
                """,
                [str(tmp_csv), str(tmp_pq)],
            )
            cnt_row = conn.execute("SELECT COUNT(*) FROM read_parquet(?)", [str(tmp_pq)]).fetchone()
            actual_rows = int(cnt_row[0] or 0) if cnt_row else 0
            if actual_rows != len(rows):
                raise ValueError(
                    f"Written Parquet {target.name} row count {actual_rows} != expected {len(rows)}"
                )
        finally:
            conn.close()

        os.replace(tmp_pq, target)
        return int(target.stat().st_size)
    except Exception:
        tmp_pq.unlink(missing_ok=True)
        raise
    finally:
        tmp_csv.unlink(missing_ok=True)


def _scan_parquet_partitions(dataset_dir: Path, ts_col: str) -> dict[str, dict[str, Any]]:
    """Rebuild per-date partition metadata by inspecting existing date=* Parquet files."""
    if not dataset_dir.exists():
        return {}
    partitions: dict[str, dict[str, Any]] = {}
    conn = _duckdb_mem_conn()
    try:
        for pdir in sorted(dataset_dir.glob("date=*")):
            part_file = pdir / "part-000.parquet"
            if not part_file.exists():
                continue
            date_key = pdir.name.removeprefix("date=")
            rel = conn.execute("SELECT * FROM read_parquet(?) LIMIT 0", [str(part_file)])
            cols = [desc[0] for desc in (rel.description or [])]
            if ts_col in cols:
                agg = conn.execute(
                    f'SELECT COUNT(*), MIN(NULLIF(TRIM("{ts_col}"), \'\')), MAX(NULLIF(TRIM("{ts_col}"), \'\')) FROM read_parquet(?)',
                    [str(part_file)],
                ).fetchone()
            else:
                agg = conn.execute("SELECT COUNT(*), NULL, NULL FROM read_parquet(?)", [str(part_file)]).fetchone()
            partitions[date_key] = {
                "rows": int(agg[0] or 0) if agg else 0,
                "bytes": int(part_file.stat().st_size),
                "earliest": agg[1] if agg else None,
                "latest": agg[2] if agg else None,
                "columns": cols,
            }
    finally:
        conn.close()
    return partitions


def merge_and_write_parquet_dataset(
    *,
    dataset_dir: Path,
    legacy_file_name: str,
    incoming_columns: list[str],
    incoming_rows: list[dict[str, str]],
    key_fn: Callable[[dict[str, str]], str],
    ts_col: str,
    sort_key_fn: Callable[[dict[str, str]], Any],
    allow_update: bool,
    existing_partitions: Optional[dict[str, dict[str, Any]]] = None,
) -> DatasetMergeStats:
    """Idempotently merge incoming rows into daily-partitioned ZSTD Parquet files.

    Only UTC date partitions touched by incoming_rows are read, merged, and atomically
    rewritten; closed historical partitions remain untouched (O(active_day) scaling).
    """
    dataset_dir.mkdir(parents=True, exist_ok=True)
    partition_meta: dict[str, dict[str, Any]] = (
        {k: dict(v) for k, v in existing_partitions.items()}
        if existing_partitions
        else _scan_parquet_partitions(dataset_dir, ts_col)
    )

    incoming_by_date: dict[str, list[dict[str, str]]] = {}
    incoming_timestamps: list[str] = []
    for raw in incoming_rows:
        ts_val = (raw.get(ts_col) or "").strip()
        if ts_val:
            incoming_timestamps.append(ts_val)
        dkey = _partition_date_for_row(raw, ts_col)
        incoming_by_date.setdefault(dkey, []).append(raw)

    added = 0
    updated = 0
    duplicates_skipped = 0

    for dkey, day_incoming in incoming_by_date.items():
        part_path = dataset_dir / f"date={dkey}" / "part-000.parquet"
        existing_cols, existing_rows = read_parquet_partition(part_path)

        merged_cols = list(existing_cols) if existing_cols else list(incoming_columns)
        for col in incoming_columns:
            if col not in merged_cols:
                merged_cols.append(col)

        records_by_key: dict[str, dict[str, str]] = {}
        for raw in existing_rows:
            norm = {col: str(raw.get(col, "") or "") for col in merged_cols}
            records_by_key[key_fn(norm)] = norm

        day_added = 0
        day_updated = 0
        for raw in day_incoming:
            norm = {col: str(raw.get(col, "") or "") for col in merged_cols}
            k = key_fn(norm)
            prev = records_by_key.get(k)
            if prev is None:
                records_by_key[k] = norm
                day_added += 1
            elif allow_update:
                merged_row = {
                    col: (
                        norm[col]
                        if (col in incoming_columns and norm[col] != "")
                        else (prev.get(col, "") if col not in incoming_columns else norm[col])
                    )
                    for col in merged_cols
                }
                if merged_row != prev:
                    records_by_key[k] = merged_row
                    day_updated += 1
                else:
                    duplicates_skipped += 1
            else:
                duplicates_skipped += 1

        added += day_added
        updated += day_updated

        merged_rows = sorted(records_by_key.values(), key=sort_key_fn)
        if day_added > 0 or day_updated > 0 or not part_path.exists() or merged_cols != existing_cols:
            part_bytes = _atomic_write_parquet(part_path, merged_cols, merged_rows)
        else:
            part_bytes = int(part_path.stat().st_size)

        day_ts = [str(r.get(ts_col) or "").strip() for r in merged_rows if str(r.get(ts_col) or "").strip()]
        partition_meta[dkey] = {
            "rows": len(merged_rows),
            "bytes": part_bytes,
            "earliest": min(day_ts) if day_ts else None,
            "latest": max(day_ts) if day_ts else None,
            "columns": merged_cols,
        }

    total_records = sum(int(p.get("rows") or 0) for p in partition_meta.values())
    total_bytes = sum(int(p.get("bytes") or 0) for p in partition_meta.values())
    all_earliest = [str(p["earliest"]) for p in partition_meta.values() if p.get("earliest")]
    all_latest = [str(p["latest"]) for p in partition_meta.values() if p.get("latest")]

    # Union of columns across partitions preserving order
    union_cols: list[str] = []
    for dkey in sorted(partition_meta.keys()):
        for col in partition_meta[dkey].get("columns") or []:
            if col not in union_cols:
                union_cols.append(col)
    if not union_cols:
        union_cols = list(incoming_columns)

    return DatasetMergeStats(
        file=legacy_file_name,
        total_archived_records=total_records,
        added=added,
        updated=updated,
        duplicates_skipped=duplicates_skipped,
        earliest_timestamp=min(all_earliest) if all_earliest else None,
        latest_timestamp=max(all_latest) if all_latest else None,
        columns=union_cols,
        incoming_count=len(incoming_rows),
        incoming_earliest=min(incoming_timestamps) if incoming_timestamps else None,
        incoming_latest=max(incoming_timestamps) if incoming_timestamps else None,
        partitions=partition_meta,
        total_bytes=total_bytes,
    )


def _normalize_json_record(obj: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, val in obj.items():
        if val is None:
            out[k] = ""
        elif isinstance(val, (list, dict)):
            out[k] = json.dumps(val, separators=(",", ":"), sort_keys=True)
        elif isinstance(val, bool):
            out[k] = "True" if val else "False"
        else:
            out[k] = str(val)
    return out


def _drain_spool_rows(spool_dir: Optional[Path], dataset_name: str) -> tuple[list[str], list[dict[str, str]], list[Path]]:
    """Read pending pre-prune JSONL spool files for dataset_name."""
    if spool_dir is None:
        return [], [], []
    ds_spool = spool_dir / dataset_name
    if not ds_spool.exists():
        return [], [], []
    cols: list[str] = []
    rows: list[dict[str, str]] = []
    consumed: list[Path] = []
    for jf in sorted(ds_spool.glob("*.jsonl")):
        try:
            text = jf.read_text(encoding="utf-8")
        except OSError:
            continue
        consumed.append(jf)
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            norm = _normalize_json_record(obj)
            for k in norm:
                if k not in cols:
                    cols.append(k)
            rows.append(norm)
    return cols, rows, consumed


def export_parquet_to_csv(parquet_dataset_dir: Path, out_csv: Path, *, ts_col: Optional[str] = None) -> int:
    """Materialize a partitioned Parquet dataset to a single CSV file on demand."""
    part_files = sorted(parquet_dataset_dir.glob("date=*/part-000.parquet"))
    if not part_files:
        return 0
    glob_pattern = str(parquet_dataset_dir / "date=*" / "part-000.parquet")
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_csv.name}.", suffix=".tmp", dir=str(out_csv.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    conn = _duckdb_mem_conn()
    try:
        order_clause = f' ORDER BY "{ts_col}" ASC' if ts_col else ""
        conn.execute(
            f"COPY (SELECT * FROM read_parquet(?, union_by_name=true){order_clause}) TO ? (HEADER, DELIMITER ',')",
            [glob_pattern, str(tmp_path)],
        )
        cnt_row = conn.execute("SELECT COUNT(*) FROM read_parquet(?, union_by_name=true)", [glob_pattern]).fetchone()
        total = int(cnt_row[0] or 0) if cnt_row else 0
        os.replace(tmp_path, out_csv)
        return total
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()


def _detect_retention_gap(
    *,
    dataset_name: str,
    prev_latest_ts: Optional[str],
    stats: DatasetMergeStats,
    near_cap_count: int,
    archival_interval_seconds: int,
) -> Optional[dict[str, Any]]:
    prev_dt = _parse_iso_ts(prev_latest_ts)
    inc_earliest_dt = _parse_iso_ts(stats.incoming_earliest)
    inc_latest_dt = _parse_iso_ts(stats.incoming_latest)

    if prev_dt and inc_earliest_dt and inc_earliest_dt > prev_dt:
        gap_sec = round((inc_earliest_dt - prev_dt).total_seconds(), 1)
        return {
            "dataset": dataset_name,
            "type": "DISCONTINUITY_GAP",
            "detail": (
                f"Runtime {dataset_name} pruned records between {prev_latest_ts} and "
                f"{stats.incoming_earliest} ({gap_sec}s gap)."
            ),
            "previous_latest_ts": prev_latest_ts,
            "incoming_earliest_ts": stats.incoming_earliest,
            "gap_seconds": gap_sec,
            "archival_interval_seconds": archival_interval_seconds,
        }

    if inc_earliest_dt and inc_latest_dt and stats.incoming_count >= near_cap_count:
        observed_span = round((inc_latest_dt - inc_earliest_dt).total_seconds(), 1)
        if observed_span < archival_interval_seconds:
            return {
                "dataset": dataset_name,
                "type": "RETENTION_WINDOW_SHORTER_THAN_INTERVAL",
                "detail": (
                    f"{dataset_name} retention span ({observed_span}s across {stats.incoming_count} rows) "
                    f"is shorter than the {archival_interval_seconds}s archival interval."
                ),
                "observed_window_seconds": observed_span,
                "archival_interval_seconds": archival_interval_seconds,
                "incoming_count": stats.incoming_count,
            }
    return None


def _read_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.exists():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_safe_config(telemetry_payload: dict[str, Any]) -> dict[str, Any]:
    """Extract non-secret active configuration from /api/telemetry."""
    keys = (
        "execution_mode",
        "hunting_lane",
        "operating_mode",
        "enabled_chart_strategies",
        "entry_mode",
        "gemini_autonomous_entry_enabled",
        "gemini_autonomous_min_confidence",
        "gemini_autonomous_min_liquidity_usd",
        "gemini_autonomous_fresh_ttl_seconds",
        "ai_directed_entry_enabled",
        "ai_directed_min_confidence",
        "ai_directed_min_mc_usd",
        "ai_directed_max_mc_usd",
        "ai_directed_volume_mode",
        "ai_directed_narrative_mode",
        "ai_directed_momentum_mode",
        "vampire_assessment_mode",
        "max_chart_positions",
        "max_whale_positions",
    )
    cfg = {k: telemetry_payload.get(k) for k in keys if k in telemetry_payload}
    funnel = telemetry_payload.get("discovery_funnel")
    if isinstance(funnel, dict) and isinstance(funnel.get("observation_config"), dict):
        cfg["observation_config"] = funnel["observation_config"]
    return cfg


def _resolve_git_revision(repo_root: Path) -> Optional[str]:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        return out or None
    except Exception:
        return None


def _resolve_telemetry_api_key(env_file: Optional[Path] = None) -> str:
    direct = os.environ.get("TELEMETRY_API_KEY", "").strip()
    if direct:
        return direct
    if env_file and env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip() == "TELEMETRY_API_KEY":
                    return v.strip().strip('"').strip("'")
        except OSError:
            pass
    return ""


def _fetch_monitor_ticks_optional(
    fetch_csv: Callable[[str, tuple[str, ...]], tuple[list[str], list[dict[str, str]]]],
) -> tuple[list[str], list[dict[str, str]]]:
    try:
        return fetch_csv("/api/export/monitor-ticks.csv?limit=20000", ("tick_id", "started_at", "mint"))
    except RuntimeError as exc:
        if "HTTP 404" in str(exc):
            from chibi.storage.repositories import MONITOR_TICK_COLUMNS
            return list(MONITOR_TICK_COLUMNS), []
        raise


def _dataset_specs(
    fetch_csv: Optional[Callable[[str, tuple[str, ...]], tuple[list[str], list[dict[str, str]]]]] = None,
    fetch_telemetry: Optional[Callable[[], dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    return [
        {
            "name": "discovery_telemetry",
            "file": "chibi_discovery_telemetry.csv",
            "fetch": (lambda: fetch_csv("/api/export/discovery.csv?limit=20000", ("timestamp_utc", "mint")))
            if fetch_csv
            else None,
            "key_fn": _discovery_key,
            "ts_col": "timestamp_utc",
            "sort_key_fn": lambda r: (
                r.get("timestamp_utc", ""),
                int(r["id"]) if str(r.get("id") or "").isdigit() else 0,
            ),
            "allow_update": False,
            "near_cap_count": 4500,
        },
        {
            "name": "decisions",
            "file": "chibi_decisions.csv",
            "fetch": (lambda: fetch_csv("/api/export/decisions.csv?limit=20000", ("timestamp", "mint", "action")))
            if fetch_csv
            else None,
            "key_fn": _decision_key,
            "ts_col": "timestamp",
            "sort_key_fn": lambda r: (
                r.get("timestamp", ""),
                r.get("mint", ""),
                r.get("phase", ""),
                r.get("assessment_id", ""),
            ),
            "allow_update": True,
            "near_cap_count": 950,
        },
        {
            "name": "actions",
            "file": "chibi_actions.csv",
            "fetch": (lambda: fetch_csv("/api/export/actions.csv?limit=50000", ("timestamp_utc", "action", "asset_id")))
            if fetch_csv
            else None,
            "key_fn": _action_key,
            "ts_col": "timestamp_utc",
            "sort_key_fn": lambda r: (
                r.get("timestamp_utc", ""),
                r.get("action", ""),
                r.get("asset_id", ""),
                r.get("reason", ""),
            ),
            "allow_update": False,
            "near_cap_count": 19000,
        },
        {
            "name": "closed_trades",
            "file": "chibi_closed_trades.csv",
            "fetch": (lambda: _serialize_closed_trades(list(fetch_telemetry().get("recent_trades") or [])))
            if fetch_telemetry
            else None,
            "key_fn": _closed_trade_key,
            "ts_col": "timestamp",
            "sort_key_fn": lambda r: (
                r.get("timestamp", ""),
                r.get("opened_at", ""),
                r.get("mint", ""),
            ),
            "allow_update": True,
            "near_cap_count": 999999,
        },
        {
            "name": "monitor_ticks",
            "file": "chibi_monitor_ticks.csv",
            "fetch": (lambda: _fetch_monitor_ticks_optional(fetch_csv))
            if fetch_csv
            else None,
            "key_fn": _monitor_tick_key,
            "ts_col": "started_at",
            "sort_key_fn": lambda r: (
                r.get("started_at", ""),
                r.get("tick_id", ""),
                r.get("mint", ""),
            ),
            "allow_update": False,
            "near_cap_count": 4500,
        },
    ]


def _read_legacy_decisions_jsonl(jsonl_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Read legacy backend/data/archive/decisions_archive.jsonl into normalized decision rows."""
    if not jsonl_path.exists():
        return [], []
    from chibi.storage.archiver import _flatten_decision_row
    from chibi.storage.repositories import DECISION_LOG_COLUMNS

    rows: list[dict[str, str]] = []
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            flat = _flatten_decision_row(obj)
            rows.append(_normalize_json_record({col: flat.get(col) for col in DECISION_LOG_COLUMNS}))
    return list(DECISION_LOG_COLUMNS), rows


def migrate_legacy_to_parquet(
    *,
    archive_dir: Path,
    legacy_decisions_jsonl: Optional[Path] = None,
    research_db_path: Optional[Path] = None,
    reports_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Losslessly migrate existing CSV and JSONL telemetry archives into ResearchDatabase + daily ZSTD Parquet."""
    import shutil

    archive_dir.mkdir(parents=True, exist_ok=True)
    lock_path = archive_dir / ".archive.lock"
    eff_rdb_path = research_db_path or (
        (repo_root / "backend" / "data" / "research" / "telemetry.duckdb")
        if repo_root is not None
        else (archive_dir / "research" / "telemetry.duckdb")
    )

    with lock_path.open("w", encoding="utf-8") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArchiveLockError("Another telemetry archive process is currently running") from exc

        started_at = _utc_now_iso()
        now_iso = started_at
        manifest_path = archive_dir / "archive_manifest.json"
        manifest = _read_manifest(manifest_path)
        ds_manifest: dict[str, Any] = dict(manifest.get("datasets") or {})
        parquet_root = archive_dir / "parquet"
        backup_root = archive_dir / "legacy_backup"
        backup_root.mkdir(parents=True, exist_ok=True)
        verification: dict[str, Any] = {}
        source_inventory: dict[str, Any] = {}

        rdb = ResearchDatabase(eff_rdb_path)
        try:
            rdb.record_configuration(None, deployment_revision="UNKNOWN", observed_at=now_iso)

            for spec in _dataset_specs():
                name = spec["name"]
                ds_dir = parquet_root / name
                legacy_csv = archive_dir / spec["file"]

                # Preserve independent local backup + SHA-256 before migration
                if legacy_csv.exists():
                    backup_file = backup_root / legacy_csv.name
                    if not backup_file.exists():
                        shutil.copy2(legacy_csv, backup_file)
                    source_inventory[legacy_csv.name] = {
                        "sha256": hashlib.sha256(legacy_csv.read_bytes()).hexdigest(),
                        "bytes": legacy_csv.stat().st_size,
                    }

                incoming_cols, incoming_rows = read_existing_csv(legacy_csv)
                legacy_csv_count = len(incoming_rows)
                jsonl_count = 0

                if name == "decisions" and legacy_decisions_jsonl and legacy_decisions_jsonl.exists():
                    backup_jsonl = backup_root / legacy_decisions_jsonl.name
                    if not backup_jsonl.exists():
                        shutil.copy2(legacy_decisions_jsonl, backup_jsonl)
                    source_inventory[legacy_decisions_jsonl.name] = {
                        "sha256": hashlib.sha256(legacy_decisions_jsonl.read_bytes()).hexdigest(),
                        "bytes": legacy_decisions_jsonl.stat().st_size,
                    }
                    j_cols, j_rows = _read_legacy_decisions_jsonl(legacy_decisions_jsonl)
                    jsonl_count = len(j_rows)
                    for col in j_cols:
                        if col not in incoming_cols:
                            incoming_cols.append(col)
                    incoming_rows.extend(j_rows)

                if not incoming_rows:
                    continue

                expected_keys = {
                    spec["key_fn"]({col: str(r.get(col, "") or "") for col in incoming_cols})
                    for r in incoming_rows
                }

                rdb_stats = rdb.ingest_dataset(
                    dataset_name=name,
                    rows=incoming_rows,
                    key_fn=spec["key_fn"],
                    allow_update=spec["allow_update"],
                    config_id="UNKNOWN_HISTORICAL",
                    deployment_revision="UNKNOWN",
                    ingested_at=now_iso,
                )
                recon = rdb.verify_reconstruction(name, incoming_rows)
                if not recon["verified"]:
                    raise RuntimeError(f"Canonical reconstruction failed for {name}: {recon}")

                prev_entry = dict(ds_manifest.get(name) or {})
                stats = merge_and_write_parquet_dataset(
                    dataset_dir=ds_dir,
                    legacy_file_name=spec["file"],
                    incoming_columns=incoming_cols,
                    incoming_rows=incoming_rows,
                    key_fn=spec["key_fn"],
                    ts_col=spec["ts_col"],
                    sort_key_fn=spec["sort_key_fn"],
                    allow_update=spec["allow_update"],
                    existing_partitions=prev_entry.get("partitions"),
                )

                # Verify lossless row count in Parquet
                conn = _duckdb_mem_conn()
                try:
                    glob_pat = str(ds_dir / "date=*" / "part-000.parquet")
                    cnt_row = conn.execute(
                        "SELECT COUNT(*) FROM read_parquet(?, union_by_name=true)",
                        [glob_pat],
                    ).fetchone()
                    parquet_rows = int(cnt_row[0] or 0) if cnt_row else 0
                finally:
                    conn.close()

                if parquet_rows < len(expected_keys):
                    raise RuntimeError(
                        f"Lossless verification failed for {name}: parquet_rows={parquet_rows} < expected_unique={len(expected_keys)}"
                    )

                legacy_bytes = legacy_csv.stat().st_size if legacy_csv.exists() else 0
                if name == "decisions" and legacy_decisions_jsonl and legacy_decisions_jsonl.exists():
                    legacy_bytes += legacy_decisions_jsonl.stat().st_size

                verification[name] = {
                    "legacy_csv_rows": legacy_csv_count,
                    "legacy_jsonl_rows": jsonl_count,
                    "expected_unique_keys": len(expected_keys),
                    "research_db": rdb_stats,
                    "reconstruction": recon,
                    "parquet_rows": parquet_rows,
                    "legacy_bytes": legacy_bytes,
                    "parquet_bytes": stats.total_bytes,
                    "compression_ratio": round(legacy_bytes / stats.total_bytes, 2) if stats.total_bytes > 0 else 0.0,
                    "partitions": len(stats.partitions),
                }

                ds_manifest[name] = {
                    "file": stats.file,
                    "format": "parquet",
                    "partition_dir": f"parquet/{name}",
                    "partition_count": len(stats.partitions),
                    "total_bytes": stats.total_bytes,
                    "partitions": stats.partitions,
                    "last_attempted_at": now_iso,
                    "last_successful_at": now_iso,
                    "total_archived_records": stats.total_archived_records,
                    "last_run_added": stats.added,
                    "last_run_updated": stats.updated,
                    "last_run_duplicates_skipped": stats.duplicates_skipped,
                    "earliest_timestamp": stats.earliest_timestamp,
                    "latest_timestamp": stats.latest_timestamp,
                    "columns": stats.columns,
                    "last_error": None,
                }

            rdb.record_archival_run(
                started_at=started_at,
                finished_at=_utc_now_iso(),
                status="SUCCESS",
                source_type="legacy_migration",
                details=verification,
            )
            backup_manifest = rdb.backup_to_parquet(parquet_root / "_research_backup")
            if reports_dir is not None:
                generate_research_reports(rdb, out_dir=reports_dir)
        finally:
            rdb.close()

        updated_manifest = {
            **manifest,
            "archive_schema_version": ARCHIVE_SCHEMA_VERSION,
            "storage_format": "research_duckdb_plus_parquet_zstd",
            "research_db": str(eff_rdb_path),
            "experimental_baseline_commit": EXPERIMENTAL_BASELINE_COMMIT,
            "current_deployment_revision": _resolve_git_revision(repo_root) if repo_root else manifest.get("current_deployment_revision"),
            "legacy_source_checksums": source_inventory,
            "research_backup_checksums": backup_manifest,
            "datasets": ds_manifest,
        }
        _atomic_write_text(
            manifest_path,
            json.dumps(updated_manifest, indent=2, sort_keys=False) + "\n",
            validator=_validate_json_file,
        )
        return verification


def run_archive_cycle(
    *,
    base_url: str = "http://127.0.0.1:8002",
    archive_dir: Path,
    api_key: str = "",
    repo_root: Optional[Path] = None,
    spool_dir: Optional[Path] = None,
    research_db_path: Optional[Path] = None,
    reports_dir: Optional[Path] = None,
    archival_interval_seconds: int = DEFAULT_ARCHIVAL_INTERVAL_SECONDS,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """Execute one locked, idempotent archival cycle across all 4 CHIBI telemetry datasets."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    lock_path = archive_dir / ".archive.lock"
    effective_spool = spool_dir if spool_dir is not None else (
        (repo_root / "backend" / "data" / "archive" / "spool") if repo_root is not None else None
    )
    eff_rdb_path = research_db_path or (
        (repo_root / "backend" / "data" / "research" / "telemetry.duckdb")
        if repo_root is not None
        else (archive_dir / "research" / "telemetry.duckdb")
    )

    with lock_path.open("w", encoding="utf-8") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArchiveLockError("Another telemetry archive process is currently running") from exc

        started_at = _utc_now_iso()
        now_iso = started_at
        manifest_path = archive_dir / "archive_manifest.json"
        manifest = _read_manifest(manifest_path)
        ds_manifest: dict[str, Any] = dict(manifest.get("datasets") or {})
        failures: list[dict[str, Any]] = list(manifest.get("export_failures") or [])
        # Persist historical coverage gaps instead of wiping them on every cycle
        coverage_gaps: list[dict[str, Any]] = list(manifest.get("coverage_gaps") or [])

        headers: dict[str, str] = {}
        if api_key.strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"

        own_client = http_client is None
        client = http_client or httpx.Client(trust_env=False, timeout=20.0)
        telemetry_payload: Optional[dict[str, Any]] = None
        parquet_root = archive_dir / "parquet"
        rdb = ResearchDatabase(eff_rdb_path)

        try:
            base = base_url.rstrip("/")

            def _fetch_csv(endpoint: str, required_cols: tuple[str, ...]) -> tuple[list[str], list[dict[str, str]]]:
                resp = client.get(f"{base}{endpoint}", headers=headers)
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code} from {endpoint}")
                return parse_csv_payload(resp.text, required_columns=required_cols)

            def _fetch_telemetry() -> dict[str, Any]:
                nonlocal telemetry_payload
                if telemetry_payload is not None:
                    return telemetry_payload
                resp = client.get(f"{base}/api/telemetry", headers=headers)
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code} from /api/telemetry")
                data = resp.json()
                if not isinstance(data, dict):
                    raise ValueError("/api/telemetry returned non-object JSON")
                telemetry_payload = data
                return data

            def _fetch_closed_trades_paginated() -> tuple[list[str], list[dict[str, str]]]:
                all_trades: list[dict[str, Any]] = []
                offset = 0
                page_limit = 500
                while True:
                    resp = client.get(
                        f"{base}/api/export/closed-trades?limit={page_limit}&offset={offset}",
                        headers=headers,
                    )
                    if resp.status_code == 404:
                        # Graceful fallback to bounded /api/telemetry recent_trades for older running servers
                        all_trades = list(_fetch_telemetry().get("recent_trades") or [])
                        break
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code} from /api/export/closed-trades")
                    payload = resp.json()
                    batch = list(payload.get("trades") or [])
                    all_trades.extend(batch)
                    if not payload.get("has_more") or not batch:
                        break
                    offset += len(batch)
                return _serialize_closed_trades(all_trades)

            # Best-effort active configuration & provider health capture
            active_cfg = manifest.get("active_configuration") or {}
            rev = (_resolve_git_revision(repo_root) if repo_root else manifest.get("current_deployment_revision")) or "UNKNOWN"
            try:
                t_payload = _fetch_telemetry()
                active_cfg = _extract_safe_config(t_payload)
                rdb.record_provider_health(t_payload, observed_at=now_iso)
            except Exception:
                pass
            config_id = rdb.record_configuration(active_cfg if active_cfg else None, deployment_revision=rev, observed_at=now_iso)

            specs = _dataset_specs(_fetch_csv, _fetch_telemetry)
            for spec in specs:
                if spec["name"] == "closed_trades":
                    spec["fetch"] = _fetch_closed_trades_paginated

            run_details: dict[str, Any] = {}
            any_err = False

            for spec in specs:
                name = spec["name"]
                prev_entry = dict(ds_manifest.get(name) or {})
                prev_latest_ts = prev_entry.get("latest_timestamp")
                ds_dir = parquet_root / name
                try:
                    cols, rows = spec["fetch"]()

                    # Drain any pre-prune spool rows so high-volume bursts are never lost
                    sp_cols, sp_rows, sp_files = _drain_spool_rows(effective_spool, name)
                    if sp_rows:
                        for c in sp_cols:
                            if c not in cols:
                                cols.append(c)
                        rows = sp_rows + rows

                    rdb_stats = rdb.ingest_dataset(
                        dataset_name=name,
                        rows=rows,
                        key_fn=spec["key_fn"],
                        allow_update=spec["allow_update"],
                        config_id=config_id,
                        deployment_revision=rev,
                        ingested_at=now_iso,
                    )

                    stats = merge_and_write_parquet_dataset(
                        dataset_dir=ds_dir,
                        legacy_file_name=spec["file"],
                        incoming_columns=cols,
                        incoming_rows=rows,
                        key_fn=spec["key_fn"],
                        ts_col=spec["ts_col"],
                        sort_key_fn=spec["sort_key_fn"],
                        allow_update=spec["allow_update"],
                        existing_partitions=prev_entry.get("partitions"),
                    )
                    for sf in sp_files:
                        sf.unlink(missing_ok=True)

                    rdb.mark_failures_recovered(name, recovered_at=now_iso)

                    gap = _detect_retention_gap(
                        dataset_name=name,
                        prev_latest_ts=prev_latest_ts,
                        stats=stats,
                        near_cap_count=spec["near_cap_count"],
                        archival_interval_seconds=archival_interval_seconds,
                    )
                    if gap is not None:
                        gap["detected_at"] = now_iso
                        coverage_gaps.append(gap)
                        rdb.record_coverage_gap(gap, detected_at=now_iso)

                    run_details[name] = rdb_stats
                    ds_manifest[name] = {
                        "file": stats.file,
                        "format": "parquet",
                        "partition_dir": f"parquet/{name}",
                        "partition_count": len(stats.partitions),
                        "total_bytes": stats.total_bytes,
                        "partitions": stats.partitions,
                        "last_attempted_at": now_iso,
                        "last_successful_at": now_iso,
                        "total_archived_records": stats.total_archived_records,
                        "last_run_added": stats.added,
                        "last_run_updated": stats.updated,
                        "last_run_duplicates_skipped": stats.duplicates_skipped,
                        "earliest_timestamp": stats.earliest_timestamp,
                        "latest_timestamp": stats.latest_timestamp,
                        "columns": stats.columns,
                        "last_error": None,
                    }
                    logger.info(
                        "dataset=%s total=%d added=%d updated=%d dupes=%d partitions=%d bytes=%d",
                        name,
                        stats.total_archived_records,
                        stats.added,
                        stats.updated,
                        stats.duplicates_skipped,
                        len(stats.partitions),
                        stats.total_bytes,
                    )
                except Exception as exc:
                    any_err = True
                    err_msg = str(exc)
                    logger.warning("dataset=%s export_failed=%s", name, err_msg)
                    failures.append({"timestamp": now_iso, "dataset": name, "error": err_msg})
                    rdb.record_failure(name, err_msg, timestamp_utc=now_iso)
                    ds_manifest[name] = {
                        **prev_entry,
                        "file": spec["file"],
                        "last_attempted_at": now_iso,
                        "last_error": err_msg,
                    }

            rdb.record_archival_run(
                started_at=started_at,
                finished_at=_utc_now_iso(),
                status="PARTIAL_FAILURE" if any_err else "SUCCESS",
                source_type="api_cycle",
                details=run_details,
            )
            rdb.checkpoint()
            if reports_dir is not None:
                generate_research_reports(rdb, out_dir=reports_dir)

            updated_manifest = {
                "archive_schema_version": ARCHIVE_SCHEMA_VERSION,
                "storage_format": "research_duckdb_plus_parquet_zstd",
                "research_db": str(eff_rdb_path),
                "experimental_baseline_commit": EXPERIMENTAL_BASELINE_COMMIT,
                "current_deployment_revision": rev,
                "last_attempted_export_at": now_iso,
                "archival_interval_seconds": archival_interval_seconds,
                "active_configuration": active_cfg,
                "datasets": ds_manifest,
                "export_failures": failures[-MAX_RECORDED_FAILURES:],
                "coverage_gaps": coverage_gaps[-100:],
            }
            _atomic_write_text(
                manifest_path,
                json.dumps(updated_manifest, indent=2, sort_keys=False) + "\n",
                validator=_validate_json_file,
            )
            return updated_manifest
        finally:
            rdb.close()
            if own_client:
                client.close()


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="CHIBI idempotent cumulative telemetry archiver")
    parser.add_argument("--base-url", default=os.environ.get("BACKEND_API_URL", "http://127.0.0.1:8002"))
    parser.add_argument("--archive-dir", default="")
    parser.add_argument("--env-file", default="")
    parser.add_argument("--migrate-legacy", action="store_true", help="Losslessly migrate legacy CSV/JSONL archives to Parquet")
    parser.add_argument("--export-csv", default="", help="Optional directory to materialize CSV snapshots from Parquet")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[4]
    archive_dir = Path(args.archive_dir) if args.archive_dir else (repo_root / "reports" / "telemetry_archive")
    env_file = Path(args.env_file) if args.env_file else (repo_root / "backend" / ".env")
    api_key = _resolve_telemetry_api_key(env_file=env_file)

    reports_dir = repo_root / "reports" / "research"

    if args.migrate_legacy:
        legacy_jsonl = repo_root / "backend" / "data" / "archive" / "decisions_archive.jsonl"
        report = migrate_legacy_to_parquet(
            archive_dir=archive_dir,
            legacy_decisions_jsonl=legacy_jsonl,
            reports_dir=reports_dir,
            repo_root=repo_root,
        )
        print(json.dumps(report, indent=2))
        return 0

    if args.export_csv:
        out_dir = Path(args.export_csv)
        summary: dict[str, int] = {}
        for spec in _dataset_specs():
            summary[spec["name"]] = export_parquet_to_csv(
                archive_dir / "parquet" / spec["name"],
                out_dir / spec["file"],
                ts_col=spec["ts_col"],
            )
        print(json.dumps(summary, indent=2))
        return 0

    try:
        manifest = run_archive_cycle(
            base_url=args.base_url,
            archive_dir=archive_dir,
            api_key=api_key,
            repo_root=repo_root,
            reports_dir=reports_dir,
        )
    except ArchiveLockError as exc:
        logger.warning("Skipped archive run: %s", exc)
        return 0

    any_err = any(
        isinstance(ds, dict) and ds.get("last_error")
        for ds in (manifest.get("datasets") or {}).values()
    )
    return 1 if any_err else 0


if __name__ == "__main__":
    sys.exit(main())
