"""Focused unit tests for the idempotent cumulative telemetry archival service."""

from __future__ import annotations

import csv
import fcntl
import io
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from chibi.storage.telemetry_archive import (
    ArchiveLockError,
    _atomic_write_text,
    export_parquet_to_csv,
    migrate_legacy_to_parquet,
    read_parquet_partition,
    run_archive_cycle,
)


def _csv_bytes(headers: list[str], rows: list[list[str]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    w.writerows(rows)
    return buf.getvalue()


def _make_mock_transport(state: dict) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if state.get("require_auth") and req.headers.get("Authorization") != f"Bearer {state['require_auth']}":
            return httpx.Response(401, json={"detail": "Unauthorized"})
        url = str(req.url)
        if "/api/export/discovery.csv" in url:
            if state.get("fail_discovery"):
                return httpx.Response(500, text="internal error")
            if state.get("malformed_discovery"):
                return httpx.Response(200, text="not,enough\nonlyone")
            return httpx.Response(200, text=state["discovery_csv"])
        if "/api/export/decisions.csv" in url:
            return httpx.Response(200, text=state["decisions_csv"])
        if "/api/export/actions.csv" in url:
            return httpx.Response(200, text=state["actions_csv"])
        if "/api/telemetry" in url:
            return httpx.Response(200, json=state["telemetry_json"])
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _base_state() -> dict:
    return {
        "discovery_csv": _csv_bytes(
            ["id", "timestamp_utc", "mint", "symbol", "stage", "disposition", "reason"],
            [
                ["101", "2026-12-01T20:00:00+00:00", "MintA", "AAA", "DISCOVERY", "OBSERVED", "NEW_MINT"],
                ["102", "2026-12-01T20:05:00+00:00", "MintB", "BBB", "SAFETY_GATE", "PASSED", "OK"],
            ],
        ),
        "decisions_csv": _csv_bytes(
            ["timestamp", "mint", "symbol", "phase", "action", "confidence", "assessment_id", "execution_attempted", "execution_outcome", "rationale"],
            [
                ["2026-12-01T20:01:00+00:00", "MintA", "AAA", "ENTRY", "BUY", "0.80", "dec-001", "False", "APPROVED_PENDING_SELECTION", "Local summary"],
            ],
        ),
        "actions_csv": _csv_bytes(
            ["timestamp_utc", "bot", "mode", "action", "symbol", "asset_id", "qty", "notional", "price_or_value", "pnl_amount", "strategy", "reason", "pair_address"],
            [
                ["2026-12-01T20:01:05+00:00", "chibi", "paper", "DECISION_1", "AAA", "MintA", "0", "0", "0", "", "AI_DIRECTED_ENTRY", "APPROVED", "PoolA"],
            ],
        ),
        "telemetry_json": {
            "execution_mode": "paper",
            "hunting_lane": "momentum_runners",
            "operating_mode": "AUTO",
            "ai_directed_entry_enabled": True,
            "ai_directed_min_confidence": 0.65,
            "GEMINI_API_KEY": "MUST_NOT_APPEAR",
            "recent_trades": [
                {
                    "id": 10,
                    "timestamp": "2026-12-01T20:10:00+00:00",
                    "opened_at": "2026-12-01T20:02:00+00:00",
                    "mode": "paper",
                    "side": "SELL",
                    "mint": "MintA",
                    "symbol": "AAA",
                    "strategy": "AI_DIRECTED_ENTRY",
                    "entry_sol": 0.5,
                    "exit_sol": 0.55,
                    "pnl_sol": 0.049,
                    "pnl_pct": 9.8,
                    "reason": "AI_POSITION_EXIT",
                }
            ],
        },
    }


def test_idempotent_incremental_schema_evolution_and_lifecycle_updates(tmp_path: Path) -> None:
    archive_dir = tmp_path / "telemetry_archive"
    state = _base_state()
    state["require_auth"] = "secret-bearer-token"

    with httpx.Client(transport=_make_mock_transport(state)) as client:
        # 1. Initial export
        m1 = run_archive_cycle(
            archive_dir=archive_dir,
            api_key="secret-bearer-token",
            http_client=client,
        )
        assert m1["experimental_baseline_commit"] == "b6da116"
        assert m1["datasets"]["discovery_telemetry"]["total_archived_records"] == 2
        assert m1["datasets"]["decisions"]["total_archived_records"] == 1
        assert m1["datasets"]["actions"]["total_archived_records"] == 1
        assert m1["datasets"]["closed_trades"]["total_archived_records"] == 1
        assert "GEMINI_API_KEY" not in json.dumps(m1)

        # 2. Repeated identical export -> 0 added, 0 updated, all skipped as duplicates
        m2 = run_archive_cycle(
            archive_dir=archive_dir,
            api_key="secret-bearer-token",
            http_client=client,
        )
        assert m2["datasets"]["discovery_telemetry"]["last_run_added"] == 0
        assert m2["datasets"]["discovery_telemetry"]["last_run_duplicates_skipped"] == 2
        assert m2["datasets"]["decisions"]["last_run_added"] == 0
        assert m2["datasets"]["decisions"]["last_run_updated"] == 0
        assert m2["datasets"]["decisions"]["last_run_duplicates_skipped"] == 1
        assert m2["datasets"]["actions"]["last_run_duplicates_skipped"] == 1
        assert m2["datasets"]["closed_trades"]["last_run_duplicates_skipped"] == 1

        # 3. Incremental export where old discovery row 101 was pruned, plus schema evolution,
        #    decision execution_outcome update, and closed trade lifecycle update
        state["discovery_csv"] = _csv_bytes(
            ["id", "timestamp_utc", "mint", "symbol", "stage", "disposition", "reason", "new_schema_col"],
            [
                ["102", "2026-12-01T20:05:00+00:00", "MintB", "BBB", "SAFETY_GATE", "PASSED", "OK", "v2"],
                ["103", "2026-12-01T20:15:00+00:00", "MintC", "CCC", "DISCOVERY", "OBSERVED", "NEW_MINT", "v2"],
            ],
        )
        state["decisions_csv"] = _csv_bytes(
            ["timestamp", "mint", "symbol", "phase", "action", "confidence", "assessment_id", "execution_attempted", "execution_outcome", "rationale"],
            [
                ["2026-12-01T20:01:00+00:00", "MintA", "AAA", "ENTRY", "BUY", "0.80", "dec-001", "True", "EXECUTED", "Local summary"],
            ],
        )
        state["telemetry_json"]["recent_trades"][0]["reason"] = "AI_POSITION_EXIT [UPDATED]"

        m3 = run_archive_cycle(
            archive_dir=archive_dir,
            api_key="secret-bearer-token",
            http_client=client,
        )
        # Old row 101 preserved -> total 3!
        assert m3["datasets"]["discovery_telemetry"]["total_archived_records"] == 3
        assert m3["datasets"]["discovery_telemetry"]["last_run_added"] == 1
        assert "new_schema_col" in m3["datasets"]["discovery_telemetry"]["columns"]
        assert m3["datasets"]["decisions"]["total_archived_records"] == 1
        assert m3["datasets"]["decisions"]["last_run_updated"] == 1
        assert m3["datasets"]["closed_trades"]["total_archived_records"] == 1
        assert m3["datasets"]["closed_trades"]["last_run_updated"] == 1

        # Verify preserved old row 101 still exists in Parquet partition with empty new_schema_col
        part_path = archive_dir / "parquet" / "discovery_telemetry" / "date=2026-12-01" / "part-000.parquet"
        assert part_path.exists()
        _, rows = read_parquet_partition(part_path)
        assert [r["id"] for r in rows] == ["101", "102", "103"]
        assert rows[0]["new_schema_col"] == ""
        assert rows[2]["new_schema_col"] == "v2"


def test_failed_export_and_retention_gap_detection(tmp_path: Path) -> None:
    archive_dir = tmp_path / "telemetry_archive"
    state = _base_state()

    with httpx.Client(transport=_make_mock_transport(state)) as client:
        run_archive_cycle(archive_dir=archive_dir, http_client=client)
        part_path = archive_dir / "parquet" / "discovery_telemetry" / "date=2026-12-01" / "part-000.parquet"
        orig_bytes = part_path.read_bytes()

        # Malformed CSV fails safely without touching existing archive
        state["malformed_discovery"] = True
        m_fail = run_archive_cycle(archive_dir=archive_dir, http_client=client)
        assert part_path.read_bytes() == orig_bytes
        assert m_fail["datasets"]["discovery_telemetry"]["last_error"] is not None
        assert len(m_fail["export_failures"]) == 1

        # Recover with a non-overlapping future window -> triggers DISCONTINUITY_GAP
        state["malformed_discovery"] = False
        state["discovery_csv"] = _csv_bytes(
            ["id", "timestamp_utc", "mint", "symbol", "stage", "disposition", "reason"],
            [
                ["900", "2026-12-01T21:00:00+00:00", "MintZ", "ZZZ", "DISCOVERY", "OBSERVED", "NEW_MINT"],
            ],
        )
        m_gap = run_archive_cycle(archive_dir=archive_dir, http_client=client)
        assert any(g["type"] == "DISCONTINUITY_GAP" and g["dataset"] == "discovery_telemetry" for g in m_gap["coverage_gaps"])


def test_interrupted_write_and_overlapping_lock(tmp_path: Path) -> None:
    archive_dir = tmp_path / "telemetry_archive"
    archive_dir.mkdir(parents=True)
    target = archive_dir / "chibi_decisions.csv"
    target.write_text("col1\nval1\n", encoding="utf-8")

    # Simulate interrupted write during validation -> original file preserved, no temp files left
    with pytest.raises(RuntimeError, match="boom"):
        _atomic_write_text(target, "col1\nval2\n", validator=lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
    assert target.read_text(encoding="utf-8") == "col1\nval1\n"
    assert not list(archive_dir.glob("*.tmp"))

    # Simulate another process holding .archive.lock
    lock_path = archive_dir / ".archive.lock"
    with lock_path.open("w", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(ArchiveLockError):
                run_archive_cycle(archive_dir=archive_dir)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_legacy_migration_spool_draining_and_partition_isolation(tmp_path: Path) -> None:
    archive_dir = tmp_path / "telemetry_archive"
    archive_dir.mkdir(parents=True)
    spool_dir = tmp_path / "spool"

    # Seed legacy CSV + legacy decisions_archive.jsonl across two days
    (archive_dir / "chibi_discovery_telemetry.csv").write_text(
        _csv_bytes(
            ["id", "timestamp_utc", "mint", "symbol", "stage", "disposition", "reason"],
            [
                ["1", "2026-12-01T10:00:00+00:00", "Mint1", "M1", "DISCOVERY", "OBSERVED", "NEW_MINT"],
                ["2", "2026-12-02T01:00:00+00:00", "Mint2", "M2", "DISCOVERY", "OBSERVED", "NEW_MINT"],
            ],
        ),
        encoding="utf-8",
    )
    (archive_dir / "chibi_decisions.csv").write_text(
        _csv_bytes(
            ["timestamp", "mint", "symbol", "phase", "action", "confidence", "assessment_id", "rationale"],
            [
                ["2026-12-01T10:05:00+00:00", "Mint1", "M1", "ENTRY", "BUY", "0.80", "aid-1", "csv row"],
            ],
        ),
        encoding="utf-8",
    )
    legacy_jsonl = tmp_path / "decisions_archive.jsonl"
    legacy_jsonl.write_text(
        json.dumps(
            {
                "record_key": "aid-2",
                "timestamp": "2026-12-01T11:00:00+00:00",
                "mint": "Mint1",
                "symbol": "M1",
                "phase": "EXIT",
                "action": "SELL",
                "confidence": 0.9,
                "scores": {"assessment_id": "aid-2", "approved": True},
                "rationale": "jsonl row",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    report = migrate_legacy_to_parquet(
        archive_dir=archive_dir,
        legacy_decisions_jsonl=legacy_jsonl,
    )
    assert report["discovery_telemetry"]["parquet_rows"] == 2
    assert report["decisions"]["parquet_rows"] == 2

    day1_disc = archive_dir / "parquet" / "discovery_telemetry" / "date=2026-12-01" / "part-000.parquet"
    day2_disc = archive_dir / "parquet" / "discovery_telemetry" / "date=2026-12-02" / "part-000.parquet"
    assert day1_disc.exists() and day2_disc.exists()
    day1_mtime = day1_disc.stat().st_mtime_ns

    # Spool an extra pruned discovery row for 2026-12-02 and run an API cycle
    (spool_dir / "discovery_telemetry").mkdir(parents=True)
    (spool_dir / "discovery_telemetry" / "pending.jsonl").write_text(
        json.dumps(
            {
                "id": "3",
                "timestamp_utc": "2026-12-02T02:00:00+00:00",
                "mint": "Mint3",
                "symbol": "M3",
                "stage": "DISCOVERY",
                "disposition": "OBSERVED",
                "reason": "SPOOLED",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    state = _base_state()
    state["discovery_csv"] = _csv_bytes(
        ["id", "timestamp_utc", "mint", "symbol", "stage", "disposition", "reason"],
        [["4", "2026-12-02T03:00:00+00:00", "Mint4", "M4", "DISCOVERY", "OBSERVED", "API"]],
    )
    with httpx.Client(transport=_make_mock_transport(state)) as client:
        m = run_archive_cycle(archive_dir=archive_dir, spool_dir=spool_dir, http_client=client)

    assert m["datasets"]["discovery_telemetry"]["total_archived_records"] == 4
    # Closed historical partition 2026-12-01 was NOT rewritten!
    assert day1_disc.stat().st_mtime_ns == day1_mtime
    # Spool file was drained and removed
    assert not (spool_dir / "discovery_telemetry" / "pending.jsonl").exists()

    # On-demand CSV export works from Parquet
    exported_csv = tmp_path / "exported_disc.csv"
    assert export_parquet_to_csv(archive_dir / "parquet" / "discovery_telemetry", exported_csv, ts_col="timestamp_utc") == 4
    assert exported_csv.exists()
