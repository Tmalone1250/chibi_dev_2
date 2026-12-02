# CHIBI Telemetry Research Archive

This directory contains compact, GitHub-accessible research summaries generated from the independent DuckDB research database (`backend/data/research/telemetry.duckdb`) and daily-partitioned ZSTD Parquet backups (`reports/telemetry_archive/parquet/`).

## Architecture

- **Runtime Isolation**: The research archiver (`chibi.storage.telemetry_archive`) never opens the live trading DuckDB (`backend/data/chibi_agent.duckdb`) directly. It ingests via authenticated local HTTP API exports (`/api/export/*`, `/api/telemetry`) and drains pre-prune in-process spool files (`backend/data/archive/spool/`).
- **Assessment vs. Evaluation Separation**: Immutable model assessment evidence (`ai_assessments`, keyed by `assessment_id:payload_hash`) is stored separately from repeated evaluation events (`decision_events`). Conflicting historical payloads are preserved in `record_conflicts` rather than overwritten.
- **Lossless Reconstruction**: Every ingested row stores its canonical JSON representation (`raw_row_json`) and SHA-256 `row_hash` for exact row-level verification.
- **ZSTD Parquet Backups**: Daily UTC partitions (`reports/telemetry_archive/parquet/<dataset>/date=YYYY-MM-DD/part-000.parquet`) and full-table backups (`_research_backup/*.parquet`) are written atomically with Zstandard compression and SHA-256 checksums.
- **Git History Note**: Large raw telemetry CSVs were untracked via `git rm --cached` without deleting local files. Removing tracked files from the index does not rewrite Git history or remove historical Git objects from prior commits.

## Research CLI (`chibi.storage.research_cli`)

Query and export filtered research telemetry from `backend/data/research/telemetry.duckdb`:

```bash
cd backend
.venv/bin/python -m chibi.storage.research_cli query \
  --dataset closed_trades \
  --start 2026-12-02T00:00:00+00:00 \
  --strategy GEMINI_AUTONOMOUS_ENTRY \
  --exit-category PROTECTIVE \
  --format csv \
  --out /tmp/closed_trades_filtered.csv
```

Supported filters: `--dataset` (`decisions`, `assessments`, `discovery`, `actions`, `closed_trades`), `--start`, `--end`, `--mint`, `--assessment-id`, `--strategy`, `--deployment-revision`, `--config-id`, `--assessment-source`, `--confidence-band`, `--entry-origin`, `--exit-category`, `--limit`, `--format` (`json`|`csv`), `--out`.

### Explicit Report Publication

```bash
cd backend
.venv/bin/python -m chibi.storage.research_cli publish-reports
```

Validates file sizes (`<= 512 KB`), scans for secret patterns, and stages only the 8 allowlisted files in `reports/research/`.
