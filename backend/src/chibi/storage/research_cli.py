"""Documented CLI for querying CHIBI research telemetry and publishing compact reports."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from chibi.storage.research_db import ResearchDatabase
from chibi.storage.research_reports import ALLOWLISTED_REPORT_FILES

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"GEMINI_API_KEY\s*[:=]", re.IGNORECASE),
    re.compile(r"SOLANA_PRIVATE_KEY", re.IGNORECASE),
    re.compile(r"TELEMETRY_API_KEY\s*[:=]", re.IGNORECASE),
    re.compile(r"OPERATOR_API_KEY\s*[:=]", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9\-_\.]{16,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{30,}"),
)


def query_research_db(
    rdb: ResearchDatabase,
    *,
    dataset: str = "decisions",
    start: Optional[str] = None,
    end: Optional[str] = None,
    mint: Optional[str] = None,
    assessment_id: Optional[str] = None,
    strategy: Optional[str] = None,
    deployment_revision: Optional[str] = None,
    config_id: Optional[str] = None,
    assessment_source: Optional[str] = None,
    confidence_band: Optional[str] = None,
    entry_origin: Optional[str] = None,
    exit_category: Optional[str] = None,
    limit: int = 500,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Query the research DuckDB with safe parameterized filters."""
    table_cfg = {
        "decisions": ("decision_events", "timestamp"),
        "assessments": ("ai_assessments", "assessed_at"),
        "discovery": ("discovery_events", "timestamp_utc"),
        "actions": ("agent_actions", "timestamp_utc"),
        "closed_trades": ("closed_trades", "timestamp"),
    }
    if dataset not in table_cfg:
        raise ValueError(f"Unsupported dataset: {dataset}")
    table, ts_col = table_cfg[dataset]

    clauses: list[str] = []
    params: list[Any] = []

    if start:
        clauses.append(f"{ts_col} >= ?")
        params.append(start)
    if end:
        clauses.append(f"{ts_col} <= ?")
        params.append(end)
    if mint:
        mint_col = "asset_id" if dataset == "actions" else "mint"
        clauses.append(f"{mint_col} = ?")
        params.append(mint)
    if assessment_id and dataset in ("decisions", "assessments"):
        clauses.append("assessment_id = ?")
        params.append(assessment_id)
    if strategy and dataset in ("actions", "closed_trades"):
        clauses.append("strategy = ?")
        params.append(strategy)
    if deployment_revision and dataset != "assessments":
        clauses.append("deployment_revision = ?")
        params.append(deployment_revision)
    if config_id and dataset != "assessments":
        clauses.append("config_id = ?")
        params.append(config_id)
    if assessment_source:
        if dataset in ("decisions", "assessments"):
            clauses.append("assessment_source = ?")
            params.append(assessment_source)
        elif dataset == "closed_trades":
            clauses.append("entry_assessment_source = ?")
            params.append(assessment_source)
    if confidence_band and dataset == "closed_trades":
        clauses.append("confidence_band = ?")
        params.append(confidence_band)
    if entry_origin and dataset == "closed_trades":
        clauses.append("entry_origin = ?")
        params.append(entry_origin)
    if exit_category and dataset == "closed_trades":
        clauses.append("exit_category = ?")
        params.append(exit_category)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM {table} {where_sql} ORDER BY {ts_col} DESC LIMIT ?"
    params.append(max(1, int(limit)))

    rel = rdb._conn.execute(sql, params)
    cols = [d[0] for d in (rel.description or [])]
    rows = [dict(zip(cols, r)) for r in rel.fetchall()]
    return cols, rows


def validate_reports_for_publication(
    reports_dir: Path,
    *,
    max_file_bytes: int = 512 * 1024,
) -> list[Path]:
    """Verify allowlisted report files exist, are bounded in size, and contain no secrets."""
    approved: list[Path] = []
    for name in ALLOWLISTED_REPORT_FILES:
        fpath = reports_dir / name
        if not fpath.exists():
            raise FileNotFoundError(f"Missing allowlisted research report: {fpath}")
        size = fpath.stat().st_size
        if size > max_file_bytes:
            raise ValueError(f"Report {name} exceeds max size ({size} > {max_file_bytes} bytes)")
        text = fpath.read_text(encoding="utf-8")
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                raise ValueError(f"Potential secret detected in {name}: matched {pat.pattern}")
        approved.append(fpath)
    return approved


def stage_allowlisted_reports(*, repo_root: Path, reports_dir: Path) -> list[str]:
    """Validate and `git add` only the allowlisted compact research reports."""
    approved = validate_reports_for_publication(reports_dir)
    rel_paths = [str(p.relative_to(repo_root)) for p in approved]
    subprocess.check_call(["git", "add", "--", *rel_paths], cwd=str(repo_root))
    return rel_paths


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="CHIBI Research Telemetry Query & Report CLI")
    parser.add_argument("--research-db", default="", help="Path to telemetry.duckdb")
    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser("query", help="Query and export research telemetry")
    q.add_argument("--dataset", choices=["decisions", "assessments", "discovery", "actions", "closed_trades"], default="decisions")
    q.add_argument("--start", default=None)
    q.add_argument("--end", default=None)
    q.add_argument("--mint", default=None)
    q.add_argument("--assessment-id", default=None)
    q.add_argument("--strategy", default=None)
    q.add_argument("--deployment-revision", default=None)
    q.add_argument("--config-id", default=None)
    q.add_argument("--assessment-source", default=None)
    q.add_argument("--confidence-band", default=None)
    q.add_argument("--entry-origin", default=None)
    q.add_argument("--exit-category", default=None)
    q.add_argument("--limit", type=int, default=200)
    q.add_argument("--format", choices=["json", "csv"], default="json")
    q.add_argument("--out", default="")

    pub = sub.add_parser("publish-reports", help="Validate and git-stage allowlisted compact research reports")
    pub.add_argument("--reports-dir", default="")

    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parents[4]

    if args.command == "publish-reports":
        rdir = Path(args.reports_dir) if args.reports_dir else (repo_root / "reports" / "research")
        staged = stage_allowlisted_reports(repo_root=repo_root, reports_dir=rdir)
        print(json.dumps({"staged": staged}, indent=2))
        return 0

    db_path = Path(args.research_db) if args.research_db else (repo_root / "backend" / "data" / "research" / "telemetry.duckdb")
    rdb = ResearchDatabase(db_path)
    try:
        cols, rows = query_research_db(
            rdb,
            dataset=args.dataset,
            start=args.start,
            end=args.end,
            mint=args.mint,
            assessment_id=args.assessment_id,
            strategy=args.strategy,
            deployment_revision=args.deployment_revision,
            config_id=args.config_id,
            assessment_source=args.assessment_source,
            confidence_band=args.confidence_band,
            entry_origin=args.entry_origin,
            exit_category=args.exit_category,
            limit=args.limit,
        )
    finally:
        rdb.close()

    if args.format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if r.get(c) is None else r.get(c) for c in cols])
        output = buf.getvalue()
    else:
        output = json.dumps(rows, indent=2, default=str) + "\n"

    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
