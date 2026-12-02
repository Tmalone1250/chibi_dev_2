"""Cumulative append-only archival for bounded runtime telemetry tables."""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any

from chibi.storage.repositories import ACTION_LOG_COLUMNS, DECISION_LOG_COLUMNS, DISCOVERY_TELEMETRY_COLUMNS

logger = logging.getLogger("chibi.storage.archiver")


def _append_spool_rows(
    dataset: str,
    rows: list[dict[str, Any]],
    *,
    archive_dir: str | Path,
) -> int:
    """Append pruned telemetry rows to an append-only JSONL spool for lossless Parquet compaction."""
    if not rows:
        return 0
    spool_dir = Path(archive_dir) / "spool" / dataset
    spool_dir.mkdir(parents=True, exist_ok=True)
    spool_file = spool_dir / "pending.jsonl"
    with spool_file.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
    logger.info("[Archiver] Spooled %d %s record(s) to %s", len(rows), dataset, spool_file)
    return len(rows)


def archive_actions_rows(rows: list[dict[str, Any]], *, archive_dir: str | Path) -> int:
    """Losslessly spool pruned action_log rows before DuckDB deletion."""
    if not rows:
        return 0
    normalized = [
        {col: row.get(col) for col in ACTION_LOG_COLUMNS}
        for row in rows
    ]
    return _append_spool_rows("actions", normalized, archive_dir=archive_dir)


def archive_discovery_rows(rows: list[dict[str, Any]], *, archive_dir: str | Path) -> int:
    """Losslessly spool pruned discovery_telemetry rows before DuckDB deletion."""
    if not rows:
        return 0
    normalized = [
        {col: row.get(col) for col in DISCOVERY_TELEMETRY_COLUMNS}
        for row in rows
    ]
    return _append_spool_rows("discovery_telemetry", normalized, archive_dir=archive_dir)


def _decision_record_key(row: dict[str, Any]) -> str:
    scores = row.get("scores") or {}
    aid = str(scores.get("assessment_id") or "").strip()
    if aid:
        return aid
    if row.get("id") is not None:
        return f"row-{row['id']}"
    return f"{row.get('timestamp', '')}:{row.get('mint', '')}:{row.get('phase', '')}"


def _flatten_decision_row(row: dict[str, Any]) -> dict[str, Any]:
    scores = row.get("scores") or {}
    blocking = scores.get("blocking_reasons") or []
    advisories = scores.get("advisory_flags") or []
    return {
        "timestamp": row.get("timestamp"),
        "mint": row.get("mint"),
        "symbol": row.get("symbol"),
        "phase": row.get("phase"),
        "action": row.get("action"),
        "confidence": row.get("confidence"),
        "narrative_strength": scores.get("narrative_strength"),
        "momentum_quality": scores.get("momentum_quality"),
        "is_copycat_vamp": scores.get("is_copycat_vamp"),
        "vamp_mode": scores.get("vamp_mode"),
        "vamp_classification": scores.get("vamp_classification"),
        "vamp_evidence_status": scores.get("vamp_evidence_status"),
        "from_narrative_cache": scores.get("from_narrative_cache"),
        "assessment_id": scores.get("assessment_id") or _decision_record_key(row),
        "assessed_at": scores.get("assessed_at"),
        "model_id": scores.get("model_id"),
        "assessment_source": scores.get("assessment_source"),
        "cache_age_seconds": scores.get("cache_age_seconds"),
        "approved": scores.get("approved"),
        "entry_eligible": scores.get("entry_eligible"),
        "entry_reason": scores.get("entry_reason"),
        "blocking_reasons": " | ".join(str(x) for x in blocking) if isinstance(blocking, list) else blocking,
        "advisory_flags": " | ".join(str(x) for x in advisories) if isinstance(advisories, list) else advisories,
        "execution_attempted": scores.get("execution_attempted"),
        "execution_outcome": scores.get("execution_outcome"),
        "setup_type": scores.get("setup_type"),
        "leg2_score": scores.get("leg2_score"),
        "rationale": row.get("rationale"),
        "local_rationale_summary": scores.get("local_rationale_summary"),
        "returned_scores_json": json.dumps(scores.get("returned_scores"), separators=(",", ":"))
        if scores.get("returned_scores") is not None
        else "",
        "eligibility_gates_json": json.dumps(scores.get("eligibility_gates"), separators=(",", ":"))
        if scores.get("eligibility_gates") is not None
        else "",
        "submitted_questions_json": json.dumps(scores.get("submitted_questions"), separators=(",", ":"))
        if scores.get("submitted_questions") is not None
        else "",
        "supplied_context_json": json.dumps(scores.get("supplied_context"), separators=(",", ":"))
        if scores.get("supplied_context") is not None
        else "",
        "local_opportunity_signal_json": json.dumps(
            scores.get("local_opportunity_signal"), separators=(",", ":")
        )
        if scores.get("local_opportunity_signal") is not None
        else "",
        "reassessment_reason": scores.get("reassessment_reason"),
    }


def archive_decisions_rows(rows: list[dict[str, Any]], *, archive_dir: str | Path) -> int:
    """Append decision rows cumulatively to JSONL + CSV with stable assessment_id deduplication."""
    if not rows:
        return 0
    out_dir = Path(archive_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    index_path = out_dir / ".decisions_archive_keys.txt"
    jsonl_path = out_dir / "decisions_archive.jsonl"
    csv_path = out_dir / "decisions_archive.csv"

    seen: set[str] = set()
    if index_path.exists():
        try:
            seen = {line.strip() for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()}
        except OSError:
            seen = set()

    new_rows: list[tuple[str, dict[str, Any]]] = []
    flat_rows: list[dict[str, Any]] = []
    for row in rows:
        key = _decision_record_key(row)
        if key in seen:
            continue
        seen.add(key)
        new_rows.append((key, row))
        flat_rows.append(_flatten_decision_row(row))

    if not new_rows:
        return 0

    write_header = not csv_path.exists() or csv_path.stat().st_size == 0
    with (
        jsonl_path.open("a", encoding="utf-8") as jfh,
        csv_path.open("a", encoding="utf-8", newline="") as cfh,
        index_path.open("a", encoding="utf-8") as ifh,
    ):
        writer = csv.writer(cfh)
        if write_header:
            writer.writerow(DECISION_LOG_COLUMNS)
        for (key, row), flat in zip(new_rows, flat_rows):
            jfh.write(json.dumps({"record_key": key, **row}, separators=(",", ":")) + "\n")
            writer.writerow(["" if flat.get(col) is None else flat.get(col) for col in DECISION_LOG_COLUMNS])
            ifh.write(f"{key}\n")

    _append_spool_rows("decisions", flat_rows, archive_dir=out_dir)
    logger.info("[Archiver] Archived %d decision record(s) to %s", len(new_rows), out_dir)
    return len(new_rows)
