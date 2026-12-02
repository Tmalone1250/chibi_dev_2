"""Comprehensive regression tests for the independent DuckDB research archive,
Parquet backups, compact research summaries, CLI, and publication allowlisting.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from chibi.storage.database import AgentDatabase
from chibi.storage.research_cli import (
    query_research_db,
    validate_reports_for_publication,
)
from chibi.storage.research_db import (
    ResearchDatabase,
    canonical_row_hash,
)
from chibi.storage.research_reports import (
    ALLOWLISTED_REPORT_FILES,
    generate_research_reports,
)
from chibi.storage.telemetry_archive import (
    migrate_legacy_to_parquet,
    run_archive_cycle,
)


def test_assessment_dedup_conflict_preservation_and_rollback(tmp_path: Path) -> None:
    rdb = ResearchDatabase(tmp_path / "telemetry.duckdb")

    row1 = {
        "timestamp": "2026-12-01T20:00:00+00:00",
        "mint": "MintA",
        "symbol": "AAA",
        "phase": "ENTRY",
        "action": "BUY",
        "confidence": "0.80",
        "assessment_id": "asmt-001",
        "model_id": "gemini-decision-1",
        "assessment_source": "GEMINI_DIRECT",
        "assessed_at": "2026-12-01T20:00:00+00:00",
        "from_narrative_cache": "False",
        "execution_attempted": "False",
        "execution_outcome": "PENDING",
        "rationale": "Initial rationale",
        "submitted_questions_json": '["q1"]',
        "supplied_context_json": '{"mc":100000}',
        "returned_scores_json": '{"conf":0.8}',
    }
    # 1. Initial ingest
    s1 = rdb.ingest_dataset(
        dataset_name="decisions",
        rows=[row1],
        key_fn=lambda r: f"aid:{r['assessment_id']}|ts:{r['timestamp']}",
        allow_update=True,
    )
    assert s1["added"] == 1

    # 2. Idempotent repeat
    s2 = rdb.ingest_dataset(
        dataset_name="decisions",
        rows=[row1],
        key_fn=lambda r: f"aid:{r['assessment_id']}|ts:{r['timestamp']}",
        allow_update=True,
    )
    assert s2["duplicates"] == 1
    assert s2["added"] == 0

    # 3. Mutable execution_outcome update -> updates decision_events, increments observation_count on ai_assessments
    row1_exec = {**row1, "execution_attempted": "True", "execution_outcome": "EXECUTED"}
    s3 = rdb.ingest_dataset(
        dataset_name="decisions",
        rows=[row1_exec],
        key_fn=lambda r: f"aid:{r['assessment_id']}|ts:{r['timestamp']}",
        allow_update=True,
    )
    assert s3["updated"] == 1
    obs = rdb._conn.execute("SELECT observation_count, conflict_flag FROM ai_assessments WHERE assessment_id = 'asmt-001'").fetchone()
    assert obs == (3, False)

    # 4. Conflicting immutable payload for the same assessment_id -> preserves BOTH payloads and flags conflict
    row1_conflict = {**row1, "rationale": "Tampered/Different historical rationale"}
    s4 = rdb.ingest_dataset(
        dataset_name="decisions",
        rows=[row1_conflict],
        key_fn=lambda r: f"aid:{r['assessment_id']}|ts:{r['timestamp']}",
        allow_update=True,
    )
    assert s4["conflicts"] == 1
    assert s4["added"] == 1
    asmt_count = rdb._conn.execute("SELECT COUNT(*), MIN(CAST(conflict_flag AS INT)) FROM ai_assessments WHERE assessment_id = 'asmt-001'").fetchone()
    assert asmt_count == (2, 1)
    assert rdb._conn.execute("SELECT COUNT(*) FROM record_conflicts").fetchone()[0] >= 1

    # 5. Transaction rollback leaves state untouched
    before_cnt = rdb._conn.execute("SELECT COUNT(*) FROM discovery_events").fetchone()[0]
    with pytest.raises(RuntimeError, match="abort"):
        with rdb.transaction() as c:
            c.execute(
                "INSERT INTO discovery_events (record_key, row_hash, raw_row_json, config_id, deployment_revision, ingested_at) VALUES ('k', 'h', '{}', 'c', 'r', 't')"
            )
            raise RuntimeError("abort")
    after_cnt = rdb._conn.execute("SELECT COUNT(*) FROM discovery_events").fetchone()[0]
    assert after_cnt == before_cnt

    # 6. Parquet backup + SHA-256 verification
    bmanifest = rdb.backup_to_parquet(tmp_path / "backups")
    assert bmanifest["ai_assessments"]["rows"] == 2
    assert len(bmanifest["ai_assessments"]["sha256"]) == 64
    rdb.close()


def test_paginated_closed_trades_endpoint_and_archival_recovery(tmp_path: Path) -> None:
    archive_dir = tmp_path / "telemetry_archive"
    reports_dir = tmp_path / "research_reports"
    rdb_path = tmp_path / "research" / "telemetry.duckdb"

    pages = {
        0: {
            "total": 3,
            "limit": 500,
            "offset": 0,
            "has_more": True,
            "trades": [
                {
                    "id": 1,
                    "timestamp": "2026-12-01T20:10:00+00:00",
                    "opened_at": "2026-12-01T20:00:00+00:00",
                    "mode": "paper",
                    "side": "SELL",
                    "mint": "Mint1",
                    "symbol": "T1",
                    "strategy": "GEMINI_AUTONOMOUS_ENTRY",
                    "entry_origin": "AI",
                    "exit_origin": "AI",
                    "exit_category": "TP",
                    "confidence_band": "HIGH",
                    "entry_sol": 0.1,
                    "exit_sol": 0.12,
                    "pnl_sol": 0.018,
                    "pnl_pct": 18.0,
                    "net_pnl_known": True,
                    "hold_seconds": 600.0,
                    "reason": "TRAILING_TP",
                },
                {
                    "id": 2,
                    "timestamp": "2026-12-01T20:20:00+00:00",
                    "opened_at": "2026-12-01T20:12:00+00:00",
                    "mode": "paper",
                    "side": "SELL",
                    "mint": "Mint2",
                    "symbol": "T2",
                    "strategy": "GEMINI_AUTONOMOUS_ENTRY",
                    "entry_origin": "AI",
                    "exit_origin": "AI",
                    "exit_category": "SL",
                    "confidence_band": "MEDIUM",
                    "entry_sol": 0.1,
                    "exit_sol": 0.09,
                    "pnl_sol": -0.012,
                    "pnl_pct": -12.0,
                    "net_pnl_known": True,
                    "hold_seconds": 480.0,
                    "reason": "HARD_STOP",
                },
            ],
        },
        2: {
            "total": 3,
            "limit": 500,
            "offset": 2,
            "has_more": False,
            "trades": [
                {
                    "id": 3,
                    "timestamp": "2026-12-01T20:30:00+00:00",
                    "opened_at": "2026-12-01T20:25:00+00:00",
                    "mode": "paper",
                    "side": "SELL",
                    "mint": "Mint3",
                    "symbol": "T3",
                    "strategy": "GEMINI_AUTONOMOUS_ENTRY",
                    "entry_origin": "MANUAL",
                    "exit_origin": "AI",
                    "exit_category": "TP",
                    "confidence_band": "HIGH",
                    "entry_sol": 0.1,
                    "exit_sol": 0.11,
                    "pnl_sol": None,
                    "pnl_pct": None,
                    "net_pnl_known": False,
                    "hold_seconds": 300.0,
                    "reason": "UNKNOWN_FEE",
                }
            ],
        },
    }
    state = {"fail_disc": True}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/api/export/discovery.csv" in url:
            if state["fail_disc"]:
                return httpx.Response(500, text="err")
            return httpx.Response(200, text="id,timestamp_utc,mint,symbol,stage,disposition,reason\n1,2026-12-01T20:00:00+00:00,Mint1,T1,DISCOVERY,OBSERVED,NEW\n")
        if "/api/export/decisions.csv" in url:
            return httpx.Response(200, text="timestamp,mint,symbol,phase,action,confidence,assessment_id,entry_eligible,execution_attempted,execution_outcome,from_narrative_cache,assessment_source\n2026-12-01T20:00:00+00:00,Mint1,T1,ENTRY,BUY,0.8,aid-1,True,True,EXECUTED,False,GEMINI_DIRECT\n")
        if "/api/export/actions.csv" in url:
            return httpx.Response(200, text="timestamp_utc,action,asset_id,strategy\n2026-12-01T20:00:01+00:00,BUY,Mint1,GEMINI_AUTONOMOUS_ENTRY\n")
        if "/api/export/closed-trades" in url:
            off = int(req.url.params.get("offset", "0"))
            return httpx.Response(200, json=pages[off])
        if "/api/telemetry" in url:
            return httpx.Response(
                200,
                json={
                    "execution_mode": "paper",
                    "entry_mode": "GEMINI_AUTONOMOUS_ENTRY",
                    "gemini_health": {"status": "OK", "latency_ms": 120.5},
                    "recent_trades": [],
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        # 1. Run with discovery failure -> failure recorded
        m1 = run_archive_cycle(
            archive_dir=archive_dir,
            research_db_path=rdb_path,
            reports_dir=reports_dir,
            http_client=client,
        )
        assert m1["datasets"]["closed_trades"]["total_archived_records"] == 3
        assert m1["datasets"]["discovery_telemetry"]["last_error"] is not None

        # 2. Recover discovery -> failure marked recovered, reports generated
        state["fail_disc"] = False
        run_archive_cycle(
            archive_dir=archive_dir,
            research_db_path=rdb_path,
            reports_dir=reports_dir,
            http_client=client,
        )

    for fname in ALLOWLISTED_REPORT_FILES:
        assert (reports_dir / fname).exists()

    summary = json.loads((reports_dir / "latest_summary.json").read_text(encoding="utf-8"))
    perf = summary["closed_trade_performance"]
    assert perf["total_closed_trades"] == 3
    assert perf["known_net_pnl_trades"] == 2
    assert perf["unknown_net_pnl_trades"] == 1
    assert perf["wins"] == 1
    assert perf["losses"] == 1
    assert perf["net_pnl_sol"] == pytest.approx(0.006)
    assert summary["decisions_and_assessments"]["independent_fresh_assessments"] == 1

    # CLI query filtering + publication allowlist checks
    rdb = ResearchDatabase(rdb_path)
    try:
        _, filtered = query_research_db(rdb, dataset="closed_trades", entry_origin="MANUAL", exit_category="TP")
        assert len(filtered) == 1
        assert filtered[0]["mint"] == "Mint3"
        rec_fail = rdb._conn.execute("SELECT recovered_at FROM archival_failures WHERE dataset = 'discovery_telemetry'").fetchone()
        assert rec_fail is not None and rec_fail[0] is not None
    finally:
        rdb.close()

    approved = validate_reports_for_publication(reports_dir)
    assert len(approved) == len(ALLOWLISTED_REPORT_FILES)

    # Secret scanner blocks publication if a secret is injected
    (reports_dir / "latest_summary.json").write_text('{"GEMINI_API_KEY": "AIzaSySecret1234567890123456789012345"}', encoding="utf-8")
    with pytest.raises(ValueError, match="secret"):
        validate_reports_for_publication(reports_dir)


def test_agent_db_closed_trades_pagination() -> None:
    db = AgentDatabase(":memory:")
    page = db.get_closed_trades_page(limit=10, offset=0)
    assert page["total"] == 0
    assert page["has_more"] is False
    assert page["trades"] == []
    db.close()


def test_safe_migration_interruption_and_restart(tmp_path: Path) -> None:
    archive_dir = tmp_path / "telemetry_archive"
    archive_dir.mkdir(parents=True)
    (archive_dir / "chibi_discovery_telemetry.csv").write_text(
        "id,timestamp_utc,mint,symbol,stage,disposition,reason\n"
        "1,2026-12-01T10:00:00+00:00,Mint1,M1,DISCOVERY,OBSERVED,NEW\n",
        encoding="utf-8",
    )
    rdb_path = tmp_path / "research" / "telemetry.duckdb"
    # First run
    v1 = migrate_legacy_to_parquet(archive_dir=archive_dir, research_db_path=rdb_path)
    assert v1["discovery_telemetry"]["reconstruction"]["verified"] is True
    # Restart / re-run migration -> idempotent, zero duplicates added, still verified
    v2 = migrate_legacy_to_parquet(archive_dir=archive_dir, research_db_path=rdb_path)
    assert v2["discovery_telemetry"]["research_db"]["added"] == 0
    assert v2["discovery_telemetry"]["research_db"]["duplicates"] == 1
    assert v2["discovery_telemetry"]["reconstruction"]["verified"] is True
