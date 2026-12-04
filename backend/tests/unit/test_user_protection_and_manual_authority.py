"""Automated tests for manual-only execution authority & user-authorized position protection engine."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from chibi.api.app import create_app
from chibi.config import AgentConfig
from chibi.domain.models import PendingOrder, SafetyReport
from chibi.engine.executor import execute_pending_order
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.storage.protection_repo import (
    create_price_alert,
    create_protection_preset,
    get_position_protection,
    list_price_alerts,
    list_protection_presets,
    reconcile_protections_after_manual_sell,
    upsert_position_protection,
)
from chibi.strategies.protection_engine import (
    evaluate_price_alerts,
    evaluate_user_protection_plan,
    finalize_protection_execution,
)

MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
PAIR = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"


def _cfg(**overrides: Any) -> AgentConfig:
    base = dict(
        EXECUTION_MODE="paper",
        DUCKDB_PATH=":memory:",
        GEMINI_API_KEY="",
        TELEMETRY_API_KEY="",
        OPERATOR_API_KEY="",
        PAPER_STARTING_SOL=2.0,
        PAPER_TX_FEE_SOL=0.001,
        MANUAL_ONLY_EXECUTION_AUTHORITY=True,
        PROTECTION_MAX_MARKET_DATA_AGE_SECONDS=30.0,
    )
    base.update(overrides)
    return AgentConfig(**base)


def _mock_jupiter(out_amount: str = "100000000") -> Any:
    jup = MagicMock()
    jup.fetch_swap_order = AsyncMock(
        return_value={
            "outAmount": out_amount,
            "priceImpactPct": "-0.002",
            "router": "metis",
            "routePlan": [],
        }
    )
    jup.fetch_prices_in_sol = AsyncMock(return_value=({MINT: 0.001}, {MINT: 6}))
    return jup


def _mock_safety() -> Any:
    sg = MagicMock()
    sg.check_token_safety = AsyncMock(
        return_value=SafetyReport(mint=MINT, passed=True, reasons=[], top10_holders_pct=10.0, lp_locked_pct=100.0)
    )
    return sg


def _open_position_fixture(
    db: AgentDatabase,
    ledger: StateLedger,
    *,
    entry_sol: float = 0.5,
    tokens: int = 1_000_000,
    entry_price_usd: float = 0.10,
) -> dict[str, Any]:
    opened_at = datetime.now(timezone.utc).isoformat()
    pos = {
        "slot": "chart_slot",
        "mint": MINT,
        "symbol": "BONK",
        "pair_address": PAIR,
        "dex_id": "raydium",
        "strategy": "MANUAL_MARKET",
        "opened_at": opened_at,
        "token_amount": tokens,
        "reference_token_amount": tokens,
        "token_decimals": 6,
        "entry_sol": entry_sol,
        "initial_entry_sol": entry_sol,
        "remaining_cost_basis_sol": entry_sol,
        "entry_fee_sol": 0.001,
        "accumulated_fees_sol": 0.001,
        "fee_accounting_status": "PAPER_ASSUMED",
        "partial_tp_taken": False,
        "realized_partial_pnl_sol": 0.0,
        "current_sol_value": entry_sol,
        "peak_sol_value": entry_sol,
        "entry_price_usd": entry_price_usd,
        "current_price_usd": entry_price_usd,
        "entry_origin": "MANUAL",
        "management_ownership": "OPERATOR_MANAGED",
        "entry_liquidity_usd": 100_000.0,
    }
    ledger.apply_trade_settlement(
        lane="chart_slot",
        side="BUY",
        mint=MINT,
        sol_delta=-(entry_sol + 0.001),
        pnl_delta=0.0,
        updated_position=pos,
        opened_at=opened_at,
        target_focus_state="IN_POSITION",
    )
    return pos


@pytest.mark.asyncio
async def test_manual_only_execution_authority_distinguishes_autonomous_vs_user_protection() -> None:
    cfg = _cfg(MANUAL_ONLY_EXECUTION_AUTHORITY=True, EXECUTION_MODE="paper")
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    pos = _open_position_fixture(db, ledger)
    jup = _mock_jupiter("500000000")
    sg = _mock_safety()

    async with httpx.AsyncClient() as http_client:
        # 1. Autonomous BUY is prohibited
        auto_buy = PendingOrder(
            lane="chart_slot",
            side="BUY",
            mint=MINT,
            symbol="BONK",
            amount_atomic=int(0.1 * 1e9),
            strategy="GEMINI_AUTONOMOUS_ENTRY",
            entry_origin="AI",
            authorization_origin="AUTONOMOUS",
        )
        r1 = await execute_pending_order(auto_buy, config=cfg, db=db, ledger=ledger, http_client=http_client, jupiter=jup, safety_gate=sg)
        assert r1["executed"] is False
        assert r1["reason"] == "AUTONOMOUS_BUY_PROHIBITED"

        # 2. Protection trigger can NEVER initiate a BUY
        prot_buy = PendingOrder(
            lane="chart_slot",
            side="BUY",
            mint=MINT,
            symbol="BONK",
            amount_atomic=int(0.1 * 1e9),
            strategy="MANUAL_MARKET",
            entry_origin="MANUAL",
            authorization_origin="USER_CONDITIONAL_PROTECTION",
        )
        r2 = await execute_pending_order(prot_buy, config=cfg, db=db, ledger=ledger, http_client=http_client, jupiter=jup, safety_gate=sg)
        assert r2["executed"] is False
        assert r2["reason"] == "PROTECTION_BUY_PROHIBITED"

        # 3. Autonomous / AI exit is prohibited
        ai_sell = PendingOrder(
            lane="chart_slot",
            side="SELL",
            mint=MINT,
            symbol="BONK",
            amount_atomic=pos["token_amount"],
            opened_at=pos["opened_at"],
            exit_origin="AI",
            authorization_origin="AUTONOMOUS",
        )
        r3 = await execute_pending_order(ai_sell, config=cfg, db=db, ledger=ledger, http_client=http_client, jupiter=jup)
        assert r3["executed"] is False
        assert r3["reason"] == "AUTONOMOUS_EXIT_PROHIBITED"

        # 4. Live execution rejected during paper migration
        live_cfg = _cfg(MANUAL_ONLY_EXECUTION_AUTHORITY=True, EXECUTION_MODE="live")
        user_prot_sell = PendingOrder(
            lane="chart_slot",
            side="SELL",
            mint=MINT,
            symbol="BONK",
            amount_atomic=pos["token_amount"],
            opened_at=pos["opened_at"],
            exit_origin="PROTECTIVE",
            authorization_origin="USER_CONDITIONAL_PROTECTION",
        )
        r4 = await execute_pending_order(user_prot_sell, config=live_cfg, db=db, ledger=ledger, http_client=http_client, jupiter=jup)
        assert r4["executed"] is False
        assert r4["reason"] == "MANUAL_TERMINAL_PAPER_ONLY"

        # 5. Explicitly authorized USER_CONDITIONAL_PROTECTION SELL IS permitted in paper mode
        r5 = await execute_pending_order(user_prot_sell, config=cfg, db=db, ledger=ledger, http_client=http_client, jupiter=jup)
        assert r5["executed"] is True

    # 6. Non-USER cannot create/modify protection plans
    with pytest.raises(PermissionError):
        upsert_position_protection(
            db,
            mint=MINT,
            position_opened_at=pos["opened_at"],
            symbol="BONK",
            remaining_quantity_atomic=100,
            config={},
            authorized_by="GEMINI",
        )
    db.close()


def test_breakeven_trailing_tp_and_restart_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "restart_prot.duckdb"
    cfg = _cfg(DUCKDB_PATH=str(db_file))
    db = AgentDatabase(str(db_file), starting_sol=2.0)
    ledger = StateLedger(db)
    pos = _open_position_fixture(db, ledger, entry_sol=0.5, tokens=1_000_000, entry_price_usd=0.10)

    plan = upsert_position_protection(
        db,
        mint=MINT,
        position_opened_at=pos["opened_at"],
        symbol="BONK",
        remaining_quantity_atomic=pos["token_amount"],
        config={
            "stop_loss": {"enabled": True, "pnl_pct": 15.0, "price_usd": None},
            "breakeven": {"enabled": True, "activation_pnl_pct": 10.0, "protected_net_return_pct": 1.0},
            "trailing_take_profit": {"enabled": True, "activation_pnl_pct": 20.0, "pullback_from_peak_price_pct": 10.0},
            "trailing_stop_loss": {"enabled": False, "pullback_from_peak_price_pct": 12.0},
            "take_profit_targets": [],
        },
        authorized_by="USER",
        initial_price_usd=0.10,
        initial_sol_value=0.5,
    )

    # Price rises +25% (0.125 USD, 0.625 SOL) -> arms BOTH breakeven and trailing TP, peak_price_usd=0.125
    trig1 = evaluate_user_protection_plan(
        db=db,
        pos=pos,
        plan=plan,
        current_sol=0.625,
        current_price_usd=0.125,
        current_liquidity_usd=100_000.0,
        valuation_age_s=1.0,
        price_source="jupiter_price_v3",
        config=cfg,
    )
    assert trig1 is None
    db.close()

    # Simulate full process restart by reopening DuckDB from disk
    db2 = AgentDatabase(str(db_file), starting_sol=2.0)
    reloaded = get_position_protection(db2, mint=MINT, position_opened_at=pos["opened_at"])
    assert reloaded is not None
    assert reloaded["status"] == "ARMED"
    assert reloaded["peak_price_usd"] == pytest.approx(0.125)
    assert reloaded["state"]["breakeven"]["armed"] is True
    assert reloaded["state"]["trailing_take_profit"]["armed"] is True

    # Pullback 10.4% from peak token price (0.125 -> 0.112 USD) triggers TRAILING_TAKE_PROFIT
    trig2 = evaluate_user_protection_plan(
        db=db2,
        pos=pos,
        plan=reloaded,
        current_sol=0.56,
        current_price_usd=0.112,
        current_liquidity_usd=100_000.0,
        valuation_age_s=1.0,
        price_source="jupiter_price_v3",
        config=cfg,
    )
    assert trig2 is not None
    assert trig2.rule_key == "trailing_take_profit"
    assert trig2.order.side == "SELL"
    assert trig2.order.authorization_origin == "USER_CONDITIONAL_PROTECTION"
    db2.close()


def test_conflict_resolution_partial_tp_and_stale_data_rejection() -> None:
    cfg = _cfg()
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    pos = _open_position_fixture(db, ledger, entry_sol=0.5, tokens=1_000_000, entry_price_usd=0.10)

    plan = upsert_position_protection(
        db,
        mint=MINT,
        position_opened_at=pos["opened_at"],
        symbol="BONK",
        remaining_quantity_atomic=1_000_000,
        config={
            "stop_loss": {"enabled": True, "pnl_pct": 10.0, "price_usd": None},
            "breakeven": {"enabled": False, "activation_pnl_pct": 8.0, "protected_net_return_pct": 1.0},
            "trailing_take_profit": {"enabled": False, "activation_pnl_pct": 15.0, "pullback_from_peak_price_pct": 10.0},
            "trailing_stop_loss": {"enabled": True, "pullback_from_peak_price_pct": 8.0},
            "take_profit_targets": [
                {"target_id": "tp-1", "trigger_mode": "PNL_PCT", "trigger_value": 20.0, "sell_pct_of_remaining": 50.0, "enabled": True},
            ],
        },
        authorized_by="USER",
        initial_price_usd=0.10,
    )

    # 1. Stale data rejected (> 30s)
    assert (
        evaluate_user_protection_plan(
            db=db,
            pos=pos,
            plan=plan,
            current_sol=0.40,
            current_price_usd=0.08,
            current_liquidity_usd=100_000.0,
            valuation_age_s=45.0,
            price_source="jupiter_price_v3",
            config=cfg,
        )
        is None
    )
    stale_plan = get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"])
    assert any(w["code"] == "STALE_MARKET_DATA" for w in stale_plan["warnings"])

    # 2. Historical replay rejected
    assert (
        evaluate_user_protection_plan(
            db=db,
            pos=pos,
            plan=stale_plan,
            current_sol=0.40,
            current_price_usd=0.08,
            current_liquidity_usd=100_000.0,
            valuation_age_s=1.0,
            price_source="jupiter_price_v3",
            config=cfg,
            is_historical_replay=True,
        )
        is None
    )

    # 3. Partial TP triggers on +25% PnL -> sells 50% (500,000 atomic)
    fresh_plan = get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"])
    tp_trig = evaluate_user_protection_plan(
        db=db,
        pos=pos,
        plan=fresh_plan,
        current_sol=0.625,
        current_price_usd=0.125,
        current_liquidity_usd=100_000.0,
        valuation_age_s=1.0,
        price_source="jupiter_price_v3",
        config=cfg,
    )
    assert tp_trig is not None
    assert tp_trig.rule_key == "take_profit_target"
    assert tp_trig.order.side == "PARTIAL_SELL"
    assert tp_trig.order.amount_atomic == 500_000

    pos["token_amount"] = 500_000
    pos["partial_tp_taken"] = True
    pos["remaining_cost_basis_sol"] = 0.25
    finalize_protection_execution(
        db,
        plan=get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"]),
        trigger=tp_trig,
        exec_result={"executed": True},
        remaining_tokens_after=500_000,
    )
    after_tp = get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"])
    assert after_tp["status"] == "PARTIALLY_FILLED"
    assert after_tp["remaining_quantity_atomic"] == 500_000
    assert after_tp["state"]["take_profit_targets"]["tp-1"]["status"] == "FILLED"

    # 4. Conflict resolution: drop -20% triggers BOTH Stop Loss (P0) and Trailing SL (P1) -> P0 wins, cancels TSL on fill
    conflict_trig = evaluate_user_protection_plan(
        db=db,
        pos=pos,
        plan=after_tp,
        current_sol=0.20,
        current_price_usd=0.08,
        current_liquidity_usd=100_000.0,
        valuation_age_s=1.0,
        price_source="jupiter_price_v3",
        config=cfg,
    )
    assert conflict_trig is not None
    assert conflict_trig.rule_key == "stop_loss"
    assert "trailing_stop_loss" in conflict_trig.superseded_rules
    assert conflict_trig.order.amount_atomic == 500_000  # never exceeds remaining qty

    finalize_protection_execution(
        db,
        plan=get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"]),
        trigger=conflict_trig,
        exec_result={"executed": True},
        remaining_tokens_after=0,
    )
    final_plan = get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"])
    assert final_plan["status"] == "FILLED"
    assert final_plan["state"]["trailing_stop_loss"]["status"] == "CANCELED"
    db.close()


def test_manual_sell_reconciliation_presets_and_non_executing_alerts() -> None:
    cfg = _cfg()
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    pos = _open_position_fixture(db, ledger, entry_sol=0.5, tokens=1_000_000, entry_price_usd=0.10)

    # Presets never create/authorize position protections
    presets = list_protection_presets(db)
    assert len(presets) >= 2
    created_preset = create_protection_preset(
        db,
        name="My Custom Guard",
        description="Test preset",
        config={"stop_loss": {"enabled": True, "pnl_pct": 8.0}},
    )
    assert created_preset["name"] == "My Custom Guard"
    assert get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"]) is None

    # Create user protection, then verify manual partial sell resizes and manual full sell cancels
    upsert_position_protection(
        db,
        mint=MINT,
        position_opened_at=pos["opened_at"],
        symbol="BONK",
        remaining_quantity_atomic=1_000_000,
        config={"stop_loss": {"enabled": True, "pnl_pct": 10.0}},
        authorized_by="USER",
    )
    r_part = reconcile_protections_after_manual_sell(
        db,
        mint=MINT,
        position_opened_at=pos["opened_at"],
        remaining_tokens=400_000,
        is_full_sell=False,
    )
    assert r_part["protection_outcome"] == "resized"
    p_part = get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"])
    assert p_part["remaining_quantity_atomic"] == 400_000
    assert p_part["config_version"] == 2

    r_full = reconcile_protections_after_manual_sell(
        db,
        mint=MINT,
        position_opened_at=pos["opened_at"],
        remaining_tokens=0,
        is_full_sell=True,
    )
    assert r_full["protection_outcome"] == "canceled"
    assert get_position_protection(db, mint=MINT, position_opened_at=pos["opened_at"])["status"] == "CANCELED"

    # Non-executing price alerts trigger without executing trades
    alert = create_price_alert(db, mint=MINT, symbol="BONK", condition_type="PRICE_ABOVE", threshold_value=0.15)
    triggered = evaluate_price_alerts(db=db, prices_by_mint={MINT: 0.16})
    assert len(triggered) == 1
    assert triggered[0]["alert_id"] == alert["alert_id"]
    assert triggered[0]["status"] == "TRIGGERED"
    assert db._conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
    db.close()


def test_protection_presets_and_alerts_api_endpoints() -> None:
    cfg = _cfg()
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    pos = _open_position_fixture(db, ledger, entry_sol=0.5, tokens=1_000_000, entry_price_usd=0.10)
    app = create_app(config=cfg, db=db, ledger=ledger, jupiter=_mock_jupiter(), safety_gate=_mock_safety())
    client = TestClient(app)

    # PUT protection plan on open position
    r_put = client.put(
        f"/api/terminal/positions/{MINT}/protection-plan",
        json={
            "opened_at": pos["opened_at"],
            "stop_loss": {"enabled": True, "pnl_pct": 12.0},
            "breakeven": {"enabled": True, "activation_pnl_pct": 10.0, "protected_net_return_pct": 1.5},
            "take_profit_targets": [
                {"target_id": "tp-1", "trigger_mode": "PNL_PCT", "trigger_value": 25.0, "sell_pct_of_remaining": 50.0, "enabled": True}
            ],
        },
    )
    assert r_put.status_code == 200
    assert r_put.json()["protection_plan"]["status"] == "ACTIVE"

    # Disable then cancel
    r_dis = client.post(
        f"/api/terminal/positions/{MINT}/protection-plan/disable",
        params={"opened_at": pos["opened_at"]},
    )
    assert r_dis.status_code == 200
    assert r_dis.json()["protection_plan"]["status"] == "DISABLED"

    r_can = client.delete(
        f"/api/terminal/positions/{MINT}/protection-plan",
        params={"opened_at": pos["opened_at"]},
    )
    assert r_can.status_code == 200
    assert r_can.json()["protection_plan"]["status"] == "CANCELED"

    # Alert CRUD
    r_al = client.post(
        "/api/terminal/alerts",
        json={"mint": MINT, "symbol": "BONK", "condition_type": "PRICE_BELOW", "threshold_value": 0.08},
    )
    assert r_al.status_code == 201
    aid = r_al.json()["alert"]["alert_id"]
    r_al_patch = client.patch(f"/api/terminal/alerts/{aid}", json={"status": "DISABLED"})
    assert r_al_patch.status_code == 200
    assert r_al_patch.json()["alert"]["status"] == "DISABLED"
    assert len(list_price_alerts(db, active_only=True)) == 0
    db.close()
