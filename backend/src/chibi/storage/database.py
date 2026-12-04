"""Thread-safe DuckDB database manager, 14-table schema, and core agent_state access."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import duckdb

from chibi.domain.models import FocusState
from chibi.storage.memory_guard import configure_duckdb_connection, prune_duckdb_tables
from chibi.storage.repositories import RepositoriesMixin


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso(now: Optional[datetime] = None) -> str:
    return (now or utc_now()).isoformat()


class AgentDatabase(RepositoriesMixin):
    """Thread-safe DuckDB persistence layer with Pi-safe limits and 14 core tables."""

    def __init__(
        self,
        db_path: str = "data/chibi_agent.duckdb",
        *,
        starting_sol: float = 0.7,
        memory_limit: str = "256MB",
        threads: int = 2,
        archive_dir: Optional[str] = None,
    ) -> None:
        self.db_path = str(db_path)
        self.archive_dir = archive_dir
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = duckdb.connect(self.db_path)
        configure_duckdb_connection(
            self._conn,
            memory_limit=memory_limit,
            threads=threads,
        )
        self._init_schema()
        self._ensure_initial_state(starting_sol=starting_sol)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def prune_bounded_tables(self, *, now: Optional[datetime] = None) -> dict[str, int]:
        return prune_duckdb_tables(self, now=now, archive_dir=self.archive_dir)

    def _init_schema(self) -> None:
        with self._lock:
            c = self._conn
            c.execute("CREATE SEQUENCE IF NOT EXISTS trades_id_seq START 1")
            c.execute("CREATE SEQUENCE IF NOT EXISTS decisions_id_seq START 1")
            c.execute("CREATE SEQUENCE IF NOT EXISTS action_log_id_seq START 1")
            c.execute("CREATE SEQUENCE IF NOT EXISTS monitor_ticks_id_seq START 1")

            c.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_state (
                    id INTEGER PRIMARY KEY,
                    focus_state VARCHAR NOT NULL,
                    sol_balance DOUBLE NOT NULL,
                    daily_start_sol DOUBLE NOT NULL,
                    daily_pnl_sol DOUBLE NOT NULL,
                    daily_reset_date VARCHAR NOT NULL,
                    active_position_json VARCHAR,
                    whale_position_json VARCHAR,
                    chart_positions_json VARCHAR DEFAULT '[]',
                    whale_positions_json VARCHAR DEFAULT '[]',
                    strategy VARCHAR DEFAULT 'SCALPER',
                    triggering_wallets_json VARCHAR DEFAULT '[]',
                    whale_shadow_exit_requested BOOLEAN DEFAULT FALSE,
                    last_decision_rationale VARCHAR DEFAULT '',
                    operating_mode VARCHAR DEFAULT 'AUTO',
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            # Additive migrations for existing DuckDB files (preserve all existing data!)
            c.execute("ALTER TABLE agent_state ADD COLUMN IF NOT EXISTS operating_mode VARCHAR DEFAULT 'AUTO'")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER DEFAULT nextval('trades_id_seq') PRIMARY KEY,
                    timestamp VARCHAR NOT NULL,
                    mode VARCHAR NOT NULL,
                    side VARCHAR NOT NULL,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    in_amount BIGINT NOT NULL,
                    out_amount BIGINT NOT NULL,
                    sol_value DOUBLE NOT NULL,
                    pnl_sol DOUBLE,
                    pnl_pct DOUBLE,
                    reason VARCHAR NOT NULL,
                    tx_signature VARCHAR,
                    rationale VARCHAR,
                    strategy VARCHAR DEFAULT 'SCALPER',
                    triggering_wallets_json VARCHAR DEFAULT '[]',
                    opened_at VARCHAR,
                    jupiter_price_impact_raw VARCHAR,
                    pair_address VARCHAR,
                    dex_id VARCHAR,
                    tx_fee_sol DOUBLE,
                    fee_status VARCHAR DEFAULT 'UNKNOWN',
                    entry_origin VARCHAR DEFAULT 'AI',
                    exit_origin VARCHAR DEFAULT 'AI'
                )
                """
            )
            c.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_origin VARCHAR DEFAULT 'AI'")
            c.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS exit_origin VARCHAR DEFAULT 'AI'")
            c.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_confidence DOUBLE")
            c.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_assessment_source VARCHAR")
            c.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_assessed_at VARCHAR")
            c.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS confidence_band VARCHAR")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS cooldowns (
                    mint VARCHAR PRIMARY KEY,
                    expires_at VARCHAR NOT NULL,
                    reason VARCHAR NOT NULL,
                    created_at VARCHAR
                )
                """
            )
            c.execute("ALTER TABLE cooldowns ADD COLUMN IF NOT EXISTS created_at VARCHAR")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS decisions_log (
                    id INTEGER DEFAULT nextval('decisions_id_seq') PRIMARY KEY,
                    timestamp VARCHAR NOT NULL,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    phase VARCHAR NOT NULL,
                    action VARCHAR NOT NULL,
                    confidence DOUBLE,
                    scores_json VARCHAR NOT NULL,
                    rationale VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS active_watchlist (
                    mint VARCHAR PRIMARY KEY,
                    symbol VARCHAR NOT NULL,
                    pair_address VARCHAR DEFAULT '',
                    dex_id VARCHAR,
                    added_at VARCHAR NOT NULL,
                    safety_passed BOOLEAN DEFAULT FALSE,
                    safety_checked_at VARCHAR,
                    entry_liquidity_usd DOUBLE DEFAULT 0.0,
                    peak_mc DOUBLE DEFAULT 0.0,
                    low_mc DOUBLE DEFAULT 0.0,
                    leg2_score DOUBLE DEFAULT 0.0,
                    leg2_breakdown_json VARCHAR,
                    vamp_strikes INTEGER DEFAULT 0,
                    rsi_5m DOUBLE,
                    setup_type VARCHAR DEFAULT 'NONE',
                    scalper_eligible BOOLEAN DEFAULT FALSE,
                    dist_from_1h_high_pct DOUBLE,
                    discovery_source VARCHAR DEFAULT 'DEXSCREENER',
                    jup_organic_score DOUBLE,
                    jup_meta_json VARCHAR,
                    last_evaluated_at VARCHAR,
                    latest_scores_json VARCHAR,
                    candidate_json VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS action_log (
                    id INTEGER DEFAULT nextval('action_log_id_seq') PRIMARY KEY,
                    timestamp_utc VARCHAR NOT NULL,
                    bot VARCHAR DEFAULT 'solana_meme',
                    mode VARCHAR NOT NULL,
                    action VARCHAR NOT NULL,
                    symbol VARCHAR,
                    asset_id VARCHAR,
                    qty DOUBLE,
                    notional DOUBLE,
                    unit VARCHAR DEFAULT 'SOL',
                    price_or_value DOUBLE,
                    pnl_amount DOUBLE,
                    pnl_pct DOUBLE,
                    strategy VARCHAR,
                    reason VARCHAR,
                    sol_equity DOUBLE,
                    daily_realized_sol DOUBLE,
                    circuit_breaker BOOLEAN,
                    mc_usd DOUBLE,
                    liq_usd DOUBLE,
                    soak_minutes DOUBLE,
                    rsi DOUBLE,
                    leg2_score DOUBLE,
                    narrative_score DOUBLE,
                    momentum_score DOUBLE,
                    vamp_score DOUBLE,
                    buy_confidence DOUBLE,
                    peak_pnl_pct DOUBLE,
                    hold_seconds DOUBLE,
                    triggering_whales VARCHAR,
                    whale_sol_flow DOUBLE,
                    breakout_score INTEGER,
                    breakout_state VARCHAR,
                    breakout_timeframe VARCHAR,
                    breakout_vol_ratio DOUBLE,
                    breakout_ema_ext_pct DOUBLE,
                    breakout_failed_gates VARCHAR,
                    jupiter_price_impact_raw VARCHAR,
                    monitor_sol_value DOUBLE,
                    price_source VARCHAR,
                    position_mfe_pct DOUBLE,
                    position_mae_pct DOUBLE,
                    pair_address VARCHAR,
                    dex_id VARCHAR,
                    router VARCHAR,
                    route_pool_keys VARCHAR,
                    pool_route_status VARCHAR,
                    quote_requested_at VARCHAR,
                    quote_responded_at VARCHAR
                )
                """
            )
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS quote_requested_at VARCHAR")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS quote_responded_at VARCHAR")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS breach_observed_at VARCHAR")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS decision_at VARCHAR")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS queued_at VARCHAR")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS execution_completed_at VARCHAR")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS quote_age_s DOUBLE")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS trigger_to_quote_ms DOUBLE")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS execution_delay_ms DOUBLE")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS quote_deterioration_sol DOUBLE")
            c.execute("ALTER TABLE action_log ADD COLUMN IF NOT EXISTS monitor_tick_id VARCHAR")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS monitor_ticks (
                    id INTEGER DEFAULT nextval('monitor_ticks_id_seq') PRIMARY KEY,
                    tick_id VARCHAR NOT NULL,
                    scheduled_at VARCHAR,
                    started_at VARCHAR NOT NULL,
                    completed_at VARCHAR,
                    inter_tick_interval_s DOUBLE,
                    scheduling_drift_s DOUBLE,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR,
                    opened_at VARCHAR,
                    valuation_source VARCHAR,
                    valuation_age_s DOUBLE,
                    observed_sol_value DOUBLE,
                    gross_pnl_pct DOUBLE,
                    est_net_pnl_pct DOUBLE,
                    mfe_pct DOUBLE,
                    mae_pct DOUBLE,
                    effective_sl_pct DOUBLE,
                    trail_armed BOOLEAN,
                    trail_pullback_pct DOUBLE,
                    breakeven_armed BOOLEAN,
                    exit_triggered BOOLEAN,
                    exit_reason VARCHAR,
                    threshold_breached BOOLEAN,
                    breach_observed_at VARCHAR
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS order_intents (
                    intent_id VARCHAR PRIMARY KEY,
                    reservation_id VARCHAR,
                    lane VARCHAR NOT NULL,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    pair_address VARCHAR,
                    dex_id VARCHAR,
                    side VARCHAR NOT NULL,
                    strategy VARCHAR NOT NULL,
                    router VARCHAR,
                    order_mode VARCHAR,
                    jupiter_request_id VARCHAR,
                    tx_signature VARCHAR,
                    last_valid_block_height BIGINT,
                    expire_at VARCHAR,
                    input_mint VARCHAR NOT NULL,
                    output_mint VARCHAR NOT NULL,
                    amount_atomic BIGINT NOT NULL,
                    expected_out_amount BIGINT,
                    other_amount_threshold BIGINT,
                    token_decimals INTEGER,
                    taker_pubkey VARCHAR,
                    reserved_sol DOUBLE NOT NULL,
                    status VARCHAR NOT NULL,
                    error_detail VARCHAR,
                    order_snapshot_json VARCHAR,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS x_seen_tweets (
                    tweet_id VARCHAR PRIMARY KEY,
                    fetched_at_utc VARCHAR NOT NULL,
                    author_username VARCHAR,
                    author_followers INTEGER DEFAULT 0,
                    like_count INTEGER DEFAULT 0,
                    text VARCHAR,
                    extracted_mints VARCHAR DEFAULT '[]'
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS social_signals (
                    mint VARCHAR PRIMARY KEY,
                    mention_count INTEGER NOT NULL DEFAULT 0,
                    unique_authors INTEGER NOT NULL DEFAULT 0,
                    total_likes INTEGER NOT NULL DEFAULT 0,
                    top_snippets_json VARCHAR NOT NULL DEFAULT '[]',
                    last_seen_utc VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS x_worker_state (
                    id INTEGER PRIMARY KEY,
                    last_poll_utc VARCHAR
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS whale_events (
                    signature VARCHAR PRIMARY KEY,
                    wallet VARCHAR NOT NULL,
                    mint VARCHAR NOT NULL,
                    side VARCHAR NOT NULL,
                    sol_amount DOUBLE NOT NULL,
                    token_amount DOUBLE NOT NULL,
                    timestamp_utc VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS whale_signals (
                    mint VARCHAR PRIMARY KEY,
                    buy_count INTEGER NOT NULL DEFAULT 0,
                    unique_whales INTEGER NOT NULL DEFAULT 0,
                    total_sol_spent DOUBLE NOT NULL DEFAULT 0.0,
                    sell_count INTEGER NOT NULL DEFAULT 0,
                    last_seen_utc VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS whale_decisions (
                    mint VARCHAR PRIMARY KEY,
                    status VARCHAR NOT NULL,
                    reason VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL,
                    breakout_telemetry_json VARCHAR
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS candidate_outcomes (
                    id VARCHAR PRIMARY KEY,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR,
                    source VARCHAR,
                    discovered_at VARCHAR NOT NULL,
                    decision VARCHAR,
                    decision_reason VARCHAR,
                    strategy VARCHAR,
                    entry_price_usd DOUBLE,
                    entry_mc_usd DOUBLE,
                    entry_liq_usd DOUBLE,
                    breakout_score INTEGER,
                    breakout_state VARCHAR,
                    leg2_score DOUBLE,
                    vamp_score DOUBLE,
                    rsi DOUBLE,
                    whale_sol_flow DOUBLE,
                    triggering_wallet VARCHAR,
                    price_1m_pct DOUBLE,
                    price_5m_pct DOUBLE,
                    price_15m_pct DOUBLE,
                    price_30m_pct DOUBLE,
                    mfe_pct DOUBLE,
                    mae_pct DOUBLE,
                    finalized BOOLEAN NOT NULL DEFAULT FALSE
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS conditional_orders (
                    order_id VARCHAR PRIMARY KEY,
                    idempotency_key VARCHAR,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    pair_address VARCHAR,
                    dex_id VARCHAR,
                    side VARCHAR NOT NULL,
                    order_type VARCHAR NOT NULL,
                    amount_sol DOUBLE,
                    token_amount BIGINT,
                    sell_pct DOUBLE,
                    trigger_price_usd DOUBLE,
                    limit_price_usd DOUBLE,
                    trailing_pct DOUBLE,
                    peak_price_usd DOUBLE,
                    reserved_sol DOUBLE DEFAULT 0.0,
                    reserved_tokens BIGINT DEFAULT 0,
                    status VARCHAR NOT NULL DEFAULT 'PENDING',
                    position_opened_at VARCHAR,
                    protection_json VARCHAR,
                    error_detail VARCHAR,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS assisted_proposals (
                    proposal_id VARCHAR PRIMARY KEY,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    pair_address VARCHAR,
                    dex_id VARCHAR,
                    amount_sol DOUBLE NOT NULL,
                    strategy VARCHAR NOT NULL,
                    confidence DOUBLE,
                    rationale VARCHAR,
                    status VARCHAR NOT NULL DEFAULT 'PENDING',
                    order_json VARCHAR NOT NULL,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            c.execute("CREATE SEQUENCE IF NOT EXISTS operator_audit_id_seq START 1")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS operator_audit_log (
                    id INTEGER DEFAULT nextval('operator_audit_id_seq') PRIMARY KEY,
                    timestamp_utc VARCHAR NOT NULL,
                    action VARCHAR NOT NULL,
                    mint VARCHAR,
                    order_id VARCHAR,
                    detail VARCHAR,
                    idempotency_key VARCHAR
                )
                """
            )
            c.execute("CREATE SEQUENCE IF NOT EXISTS discovery_telemetry_id_seq START 1")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS discovery_telemetry (
                    id INTEGER DEFAULT nextval('discovery_telemetry_id_seq') PRIMARY KEY,
                    timestamp_utc VARCHAR NOT NULL,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR,
                    discovery_source VARCHAR,
                    stage VARCHAR NOT NULL,
                    disposition VARCHAR NOT NULL,
                    reason VARCHAR NOT NULL,
                    mc_usd DOUBLE,
                    liq_usd DOUBLE,
                    vol_1h_usd DOUBLE,
                    pool_age_seconds DOUBLE,
                    rank_score DOUBLE,
                    provenance VARCHAR,
                    thresholds_json VARCHAR
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_callers (
                    id VARCHAR PRIMARY KEY,
                    chat_identifier VARCHAR UNIQUE NOT NULL,
                    display_name VARCHAR NOT NULL,
                    mode VARCHAR NOT NULL DEFAULT 'SHADOW',
                    notes VARCHAR,
                    created_at_utc TIMESTAMP NOT NULL,
                    updated_at_utc TIMESTAMP NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_calls (
                    id VARCHAR PRIMARY KEY,
                    caller_id VARCHAR NOT NULL,
                    chat_identifier VARCHAR NOT NULL,
                    message_id BIGINT NOT NULL,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR,
                    called_at_utc TIMESTAMP NOT NULL,
                    received_at_utc TIMESTAMP NOT NULL,
                    call_age_seconds DOUBLE NOT NULL,
                    caller_mode_at_call VARCHAR NOT NULL,
                    status VARCHAR NOT NULL,
                    birdeye_snapshot_json VARCHAR,
                    safety_verdict_json VARCHAR,
                    decision_verdict VARCHAR,
                    decision_confidence DOUBLE,
                    decision_reason VARCHAR,
                    trade_id VARCHAR,
                    raw_message_snippet VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS position_protections (
                    protection_id VARCHAR PRIMARY KEY,
                    mint VARCHAR NOT NULL,
                    position_opened_at VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    authorized_by VARCHAR NOT NULL DEFAULT 'USER',
                    config_version INTEGER NOT NULL DEFAULT 1,
                    status VARCHAR NOT NULL DEFAULT 'ACTIVE',
                    remaining_quantity_atomic BIGINT NOT NULL DEFAULT 0,
                    peak_price_usd DOUBLE,
                    peak_sol_value DOUBLE,
                    peak_net_pnl_pct DOUBLE,
                    config_json VARCHAR NOT NULL,
                    state_json VARCHAR NOT NULL,
                    warnings_json VARCHAR NOT NULL DEFAULT '[]',
                    last_evaluated_at VARCHAR,
                    last_error VARCHAR,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL,
                    UNIQUE (mint, position_opened_at)
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS protection_presets (
                    preset_id VARCHAR PRIMARY KEY,
                    name VARCHAR UNIQUE NOT NULL,
                    description VARCHAR,
                    config_json VARCHAR NOT NULL,
                    is_system_template BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS price_alerts (
                    alert_id VARCHAR PRIMARY KEY,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    position_opened_at VARCHAR,
                    condition_type VARCHAR NOT NULL,
                    threshold_value DOUBLE NOT NULL,
                    note VARCHAR,
                    status VARCHAR NOT NULL DEFAULT 'ACTIVE',
                    triggered_at VARCHAR,
                    triggered_price_usd DOUBLE,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )

    def _ensure_initial_state(self, *, starting_sol: float) -> None:
        now_dt = utc_now()
        today = now_dt.strftime("%Y-%m-%d")
        with self._lock:
            row = self._conn.execute("SELECT id FROM agent_state WHERE id = 1").fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO agent_state (
                        id, focus_state, sol_balance, daily_start_sol, daily_pnl_sol,
                        daily_reset_date, active_position_json, whale_position_json,
                        chart_positions_json, whale_positions_json, strategy,
                        triggering_wallets_json, whale_shadow_exit_requested,
                        last_decision_rationale, updated_at
                    ) VALUES (1, ?, ?, ?, 0.0, ?, NULL, NULL, '[]', '[]', 'SCALPER', '[]', FALSE, '', ?)
                    """,
                    [FocusState.SCANNING.value, float(starting_sol), float(starting_sol), today, now_dt.isoformat()],
                )

    def rollover_daily_if_needed_locked(self, *, now: Optional[datetime] = None) -> None:
        """Reset daily PnL counters on UTC date change. Caller must hold self._lock."""
        now_dt = now or utc_now()
        today = now_dt.strftime("%Y-%m-%d")
        row = self._conn.execute(
            "SELECT sol_balance, daily_reset_date FROM agent_state WHERE id = 1"
        ).fetchone()
        if row is not None and row[1] != today:
            self._conn.execute(
                """
                UPDATE agent_state
                SET daily_start_sol = ?, daily_pnl_sol = 0.0, daily_reset_date = ?, updated_at = ?
                WHERE id = 1
                """,
                [float(row[0]), today, now_dt.isoformat()],
            )

    def get_state(self, *, now: Optional[datetime] = None) -> dict[str, Any]:
        with self._lock:
            self.rollover_daily_if_needed_locked(now=now)
            row = self._conn.execute(
                """
                SELECT focus_state, sol_balance, daily_start_sol, daily_pnl_sol,
                       daily_reset_date, active_position_json, whale_position_json,
                       chart_positions_json, whale_positions_json, strategy,
                       triggering_wallets_json, whale_shadow_exit_requested,
                       last_decision_rationale, updated_at, operating_mode
                FROM agent_state WHERE id = 1
                """
            ).fetchone()
            assert row is not None
            return {
                "focus_state": row[0],
                "sol_balance": float(row[1]),
                "daily_start_sol": float(row[2]),
                "daily_pnl_sol": float(row[3]),
                "daily_reset_date": row[4],
                "active_position": json.loads(row[5]) if row[5] else None,
                "whale_position": json.loads(row[6]) if row[6] else None,
                "chart_positions": json.loads(row[7]) if row[7] else [],
                "whale_positions": json.loads(row[8]) if row[8] else [],
                "strategy": row[9] or "SCALPER",
                "triggering_wallets": json.loads(row[10]) if row[10] else [],
                "whale_shadow_exit_requested": bool(row[11]),
                "last_decision_rationale": row[12] or "",
                "updated_at": row[13],
                "operating_mode": (row[14] or "AUTO").upper(),
            }

    def set_operating_mode(self, mode: str) -> str:
        norm = mode.strip().upper()
        if norm not in ("AUTO", "ASSISTED", "MANUAL"):
            raise ValueError(f"Invalid operating mode: {mode}")
        with self._lock:
            self._conn.execute(
                "UPDATE agent_state SET operating_mode = ?, updated_at = ? WHERE id = 1",
                [norm, utc_now_iso()],
            )
        return norm

    def set_last_decision_rationale(self, rationale: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE agent_state SET last_decision_rationale = ?, updated_at = ? WHERE id = 1",
                [rationale, utc_now_iso()],
            )

    def set_focus_state(self, focus_state: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE agent_state SET focus_state = ?, updated_at = ? WHERE id = 1",
                [focus_state, utc_now_iso()],
            )

    def flag_whale_shadow_exit(self, mint: str, wallet: str) -> bool:
        """Monotonically flag matching open WHALE_SCALP positions when a triggering whale sells."""
        flagged = False
        with self._lock:
            st = self.get_state()
            whale_positions = list(st["whale_positions"])
            for pos in whale_positions:
                if pos.get("mint") == mint and wallet in (pos.get("triggering_wallets") or []):
                    pos["whale_shadow_exit_flag"] = True
                    flagged = True
            if flagged:
                first = whale_positions[0] if whale_positions else None
                self._conn.execute(
                    """
                    UPDATE agent_state
                    SET whale_positions_json = ?,
                        whale_position_json = ?,
                        whale_shadow_exit_requested = TRUE,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    [json.dumps(whale_positions), json.dumps(first) if first else None, utc_now_iso()],
                )
        return flagged
