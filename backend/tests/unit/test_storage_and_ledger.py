"""Unit tests for Phase 1: config, pool identity, DuckDB schema, ledger, and repositories."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from chibi.config import AgentConfig
from chibi.domain.models import FocusState
from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID, WSOL_MINT, is_valid_pool_address
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.storage.repositories import (
    ACTION_LOG_COLUMNS,
    OUTCOME_COLUMNS,
    render_actions_csv,
    render_outcomes_csv,
    resolve_export_action_filter,
)

VALID_MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
VALID_POOL = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"


def test_config_defaults_port_8002_and_lanes() -> None:
    cfg = AgentConfig(_env_file=None)
    assert cfg.TELEMETRY_PORT == 8002
    assert cfg.lane_bounds() == (100_000.0, 3_000_000.0, 1800.0)
    cfg_grad = AgentConfig(_env_file=None, HUNTING_LANE="graduations")
    assert cfg_grad.lane_bounds() == (50_000.0, 150_000.0, 0.0)
    assert "BREAKOUT_IGNITION" in cfg.enabled_chart_strategies()


def test_pool_identity_validation() -> None:
    assert is_valid_pool_address(VALID_POOL, VALID_MINT) is True
    assert is_valid_pool_address(SYSTEM_PROGRAM_ID, VALID_MINT) is False
    assert is_valid_pool_address(VALID_MINT, VALID_MINT) is False
    assert is_valid_pool_address("unknown", VALID_MINT) is False
    assert is_valid_pool_address("", VALID_MINT) is False


def test_duckdb_init_and_utc_daily_rollover() -> None:
    db = AgentDatabase(":memory:", starting_sol=1.0)
    st = db.get_state()
    assert st["focus_state"] == FocusState.SCANNING.value
    assert st["sol_balance"] == 1.0
    assert st["daily_pnl_sol"] == 0.0

    # Simulate next UTC day rollover
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    ledger = StateLedger(db)
    ledger.apply_trade_settlement(
        lane="chart_slot",
        side="BUY",
        mint=VALID_MINT,
        sol_delta=-0.501,
        pnl_delta=-0.001,
        updated_position={
            "mint": VALID_MINT,
            "symbol": "BONK",
            "pair_address": VALID_POOL,
            "opened_at": datetime.now(timezone.utc).isoformat(),
            "token_amount": 1_000_000,
            "entry_sol": 0.5,
        },
    )
    st_tomorrow = db.get_state(now=tomorrow)
    assert st_tomorrow["daily_pnl_sol"] == 0.0
    assert st_tomorrow["daily_start_sol"] == st_tomorrow["sol_balance"]
    db.close()


def test_atomic_buy_reservation_guards_and_settlement() -> None:
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)

    res1, err1 = ledger.reserve_buy_slot(
        lane="chart_slot",
        mint=VALID_MINT,
        required_sol=0.5,
        max_lane_positions=3,
        max_open_positions=6,
        daily_max_loss_pct=0.20,
        tx_fee_sol=0.001,
    )
    assert err1 is None and res1 is not None

    # Duplicate mint blocked while reservation active
    res_dup, err_dup = ledger.reserve_buy_slot(
        lane="whale_slot",
        mint=VALID_MINT,
        required_sol=0.25,
        max_lane_positions=3,
        max_open_positions=6,
        daily_max_loss_pct=0.20,
    )
    assert res_dup is None and err_dup == "DUPLICATE_MINT"

    # Insufficient remaining SOL for another 0.501 SOL buy
    res_insuff, err_insuff = ledger.reserve_buy_slot(
        lane="chart_slot",
        mint=WSOL_MINT,
        required_sol=0.5,
        max_lane_positions=3,
        max_open_positions=6,
        daily_max_loss_pct=0.20,
        tx_fee_sol=0.001,
    )
    assert res_insuff is None and err_insuff == "INSUFFICIENT_SOL"

    opened_at = datetime.now(timezone.utc).isoformat()
    st = ledger.apply_trade_settlement(
        lane="chart_slot",
        side="BUY",
        mint=VALID_MINT,
        sol_delta=-0.501,
        pnl_delta=-0.001,
        updated_position={
            "mint": VALID_MINT,
            "symbol": "BONK",
            "pair_address": VALID_POOL,
            "opened_at": opened_at,
            "token_amount": 1000,
            "entry_sol": 0.5,
            "initial_entry_sol": 0.5,
            "remaining_cost_basis_sol": 0.5,
        },
        opened_at=opened_at,
        reservation_id=res1.reservation_id,
        trade_row={
            "timestamp": opened_at,
            "mode": "paper",
            "side": "BUY",
            "mint": VALID_MINT,
            "symbol": "BONK",
            "in_amount": 500_000_000,
            "out_amount": 1000,
            "sol_value": 0.5,
            "reason": "BREAKOUT_IGNITION",
            "opened_at": opened_at,
            "tx_fee_sol": 0.001,
            "fee_status": "PAPER_ASSUMED",
        },
    )
    assert st["focus_state"] == FocusState.IN_POSITION.value
    assert len(st["chart_positions"]) == 1
    assert st["chart_positions"][0]["pool_identity_status"] == "PINNED"

    # Exit guard prevents duplicate SELL
    guard, blocked = ledger.acquire_exit_guard(
        lane="chart_slot", mint=VALID_MINT, side="SELL", opened_at=opened_at
    )
    assert not blocked and guard is not None
    guard2, blocked2 = ledger.acquire_exit_guard(
        lane="chart_slot", mint=VALID_MINT, side="SELL", opened_at=opened_at
    )
    assert blocked2 and guard2 is None

    # Settle SELL and check lifecycle PnL reconstruction
    closed_at = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    ledger.apply_trade_settlement(
        lane="chart_slot",
        side="SELL",
        mint=VALID_MINT,
        sol_delta=0.599,
        pnl_delta=0.099,
        updated_position=None,
        opened_at=opened_at,
        trade_row={
            "timestamp": closed_at,
            "mode": "paper",
            "side": "SELL",
            "mint": VALID_MINT,
            "symbol": "BONK",
            "in_amount": 1000,
            "out_amount": 600_000_000,
            "sol_value": 0.6,
            "pnl_sol": 0.099,
            "pnl_pct": 19.8,
            "reason": "TRAILING_TP",
            "opened_at": opened_at,
            "tx_fee_sol": 0.001,
            "fee_status": "PAPER_ASSUMED",
        },
    )
    ledger.finalize_exit_guard(guard, committed=True)

    summary = db.get_closed_trades_summary()
    assert summary["total_trades"] == 1
    assert summary["wins"] == 1
    assert summary["net_pnl_sol"] == 0.098  # 0.6 - 0.5 - 0.002 fees
    db.close()


def test_csv_exports_and_whale_triggers() -> None:
    db = AgentDatabase(":memory:")
    db.log_action(mode="paper", action="BUY", symbol="BONK", asset_id=VALID_MINT, notional=0.5)
    actions = db.get_action_log(actions=resolve_export_action_filter("trades"))
    assert len(actions) == 1
    csv_text = render_actions_csv(actions)
    assert ",".join(ACTION_LOG_COLUMNS[:5]) in csv_text

    now = datetime.now(timezone.utc)
    db.record_whale_event(
        signature="sig1", wallet="W1", mint=VALID_MINT, side="BUY",
        sol_amount=1.0, token_amount=100, timestamp_utc=now.isoformat(),
    )
    db.record_whale_event(
        signature="sig2", wallet="W2", mint=VALID_MINT, side="BUY",
        sol_amount=0.8, token_amount=80, timestamp_utc=now.isoformat(),
    )
    db.recompute_whale_signals([VALID_MINT], now=now)
    triggers = db.get_whale_fast_track_triggers(now=now)
    assert len(triggers) == 1
    assert triggers[0]["trigger_type"] == "CONFLUENCE"
    assert triggers[0]["unique_wallets"] == 2

    db.upsert_candidate_outcome(
        {
            "id": "out-1",
            "mint": VALID_MINT,
            "symbol": "BONK",
            "source": "WHALE",
            "discovered_at": now.isoformat(),
            "decision": "BUY",
            "finalized": False,
        }
    )
    outcomes_csv = render_outcomes_csv(db.get_recent_outcomes())
    assert ",".join(OUTCOME_COLUMNS[:4]) in outcomes_csv
    db.close()


def test_pre_prune_lossless_spooling(tmp_path) -> None:
    archive_dir = tmp_path / "archive"
    db = AgentDatabase(":memory:", archive_dir=str(archive_dir))

    # Insert 5 discovery events with max_rows=2 -> 3 oldest should be spooled before deletion
    events = [
        {
            "mint": f"Mint{i}",
            "symbol": f"S{i}",
            "discovery_source": "DEXSCREENER",
            "stage": "DISCOVERY",
            "disposition": "OBSERVED",
            "reason": "NEW_MINT",
        }
        for i in range(5)
    ]
    db.log_discovery_events_batch(events, max_rows=2)
    assert len(db.get_discovery_telemetry(limit=10)) == 2
    disc_spool = archive_dir / "spool" / "discovery_telemetry" / "pending.jsonl"
    assert disc_spool.exists()
    assert len(disc_spool.read_text(encoding="utf-8").splitlines()) == 3

    # Test prune_duckdb_tables archives old action_log rows when > 20000 or via memory_guard
    from chibi.storage.archiver import archive_actions_rows

    spooled = archive_actions_rows(
        [{"timestamp_utc": "2026-12-01T00:00:00+00:00", "action": "DECISION_1", "asset_id": "Mint0"}],
        archive_dir=archive_dir,
    )
    assert spooled == 1
    act_spool = archive_dir / "spool" / "actions" / "pending.jsonl"
    assert act_spool.exists()
    assert len(act_spool.read_text(encoding="utf-8").splitlines()) == 1
    db.close()
