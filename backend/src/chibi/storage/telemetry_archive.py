"""Idempotent cumulative telemetry archival service for CHIBI.

Fetches CSV/JSON exports from the running local backend API (never opening DuckDB
directly), merges records idempotently into persistent CSV archives under
reports/telemetry_archive/, detects retention coverage gaps, and atomically
updates archive_manifest.json.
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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

logger = logging.getLogger("chibi.telemetry_archive")

ARCHIVE_SCHEMA_VERSION = "1.0.0"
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


def run_archive_cycle(
    *,
    base_url: str = "http://127.0.0.1:8002",
    archive_dir: Path,
    api_key: str = "",
    repo_root: Optional[Path] = None,
    archival_interval_seconds: int = DEFAULT_ARCHIVAL_INTERVAL_SECONDS,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """Execute one locked, idempotent archival cycle across all 4 CHIBI telemetry datasets."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    lock_path = archive_dir / ".archive.lock"

    with lock_path.open("w", encoding="utf-8") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArchiveLockError("Another telemetry archive process is currently running") from exc

        now_iso = _utc_now_iso()
        manifest_path = archive_dir / "archive_manifest.json"
        manifest = _read_manifest(manifest_path)
        ds_manifest: dict[str, Any] = dict(manifest.get("datasets") or {})
        failures: list[dict[str, Any]] = list(manifest.get("export_failures") or [])
        coverage_gaps: list[dict[str, Any]] = []

        headers: dict[str, str] = {}
        if api_key.strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"

        own_client = http_client is None
        client = http_client or httpx.Client(trust_env=False, timeout=20.0)
        telemetry_payload: Optional[dict[str, Any]] = None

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

            specs: list[dict[str, Any]] = [
                {
                    "name": "discovery_telemetry",
                    "file": "chibi_discovery_telemetry.csv",
                    "fetch": lambda: _fetch_csv("/api/export/discovery.csv?limit=20000", ("timestamp_utc", "mint")),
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
                    "fetch": lambda: _fetch_csv("/api/export/decisions.csv?limit=20000", ("timestamp", "mint", "action")),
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
                    "fetch": lambda: _fetch_csv("/api/export/actions.csv?limit=50000", ("timestamp_utc", "action", "asset_id")),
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
                    "fetch": lambda: _serialize_closed_trades(
                        list(_fetch_telemetry().get("recent_trades") or [])
                    ),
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
            ]

            for spec in specs:
                name = spec["name"]
                prev_entry = dict(ds_manifest.get(name) or {})
                prev_latest_ts = prev_entry.get("latest_timestamp")
                try:
                    cols, rows = spec["fetch"]()
                    stats = merge_and_write_dataset(
                        archive_path=archive_dir / spec["file"],
                        incoming_columns=cols,
                        incoming_rows=rows,
                        key_fn=spec["key_fn"],
                        ts_col=spec["ts_col"],
                        sort_key_fn=spec["sort_key_fn"],
                        allow_update=spec["allow_update"],
                    )
                    gap = _detect_retention_gap(
                        dataset_name=name,
                        prev_latest_ts=prev_latest_ts,
                        stats=stats,
                        near_cap_count=spec["near_cap_count"],
                        archival_interval_seconds=archival_interval_seconds,
                    )
                    if gap is not None:
                        coverage_gaps.append(gap)
                    ds_manifest[name] = {
                        "file": stats.file,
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
                        "dataset=%s total=%d added=%d updated=%d dupes=%d",
                        name,
                        stats.total_archived_records,
                        stats.added,
                        stats.updated,
                        stats.duplicates_skipped,
                    )
                except Exception as exc:
                    err_msg = str(exc)
                    logger.warning("dataset=%s export_failed=%s", name, err_msg)
                    failures.append({"timestamp": now_iso, "dataset": name, "error": err_msg})
                    ds_manifest[name] = {
                        **prev_entry,
                        "file": spec["file"],
                        "last_attempted_at": now_iso,
                        "last_error": err_msg,
                    }

            # Best-effort active configuration capture (never fails the archive run)
            active_cfg = manifest.get("active_configuration") or {}
            try:
                active_cfg = _extract_safe_config(_fetch_telemetry())
            except Exception:
                pass

            updated_manifest = {
                "archive_schema_version": ARCHIVE_SCHEMA_VERSION,
                "experimental_baseline_commit": EXPERIMENTAL_BASELINE_COMMIT,
                "current_deployment_revision": _resolve_git_revision(repo_root) if repo_root else manifest.get("current_deployment_revision"),
                "last_attempted_export_at": now_iso,
                "archival_interval_seconds": archival_interval_seconds,
                "active_configuration": active_cfg,
                "datasets": ds_manifest,
                "export_failures": failures[-MAX_RECORDED_FAILURES:],
                "coverage_gaps": coverage_gaps,
            }
            _atomic_write_text(
                manifest_path,
                json.dumps(updated_manifest, indent=2, sort_keys=False) + "\n",
                validator=_validate_json_file,
            )
            return updated_manifest
        finally:
            if own_client:
                client.close()


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="CHIBI idempotent cumulative telemetry archiver")
    parser.add_argument("--base-url", default=os.environ.get("BACKEND_API_URL", "http://127.0.0.1:8002"))
    parser.add_argument("--archive-dir", default="")
    parser.add_argument("--env-file", default="")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[4]
    archive_dir = Path(args.archive_dir) if args.archive_dir else (repo_root / "reports" / "telemetry_archive")
    env_file = Path(args.env_file) if args.env_file else (repo_root / "backend" / ".env")
    api_key = _resolve_telemetry_api_key(env_file=env_file)

    try:
        manifest = run_archive_cycle(
            base_url=args.base_url,
            archive_dir=archive_dir,
            api_key=api_key,
            repo_root=repo_root,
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
