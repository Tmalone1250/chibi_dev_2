"""Focused tests for CHIBI Trading Terminal: authority modes, ownership, conditional orders, security, attribution."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from chibi.api.app import create_app
from chibi.clients.geckoterminal import Candle, GeckoTerminalClient, OhlcvFetchResult
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import PositionAssessment
from chibi.engine.monitor import evaluate_conditional_orders, run_position_monitor_node
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.strategies.chart_exits import evaluate_chart_exit
from chibi.strategies.safety_gate import SafetyGate, SafetyReport


MINT_A = "MintAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
PAIR_A = "PairAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


class _StubJupiter(JupiterClient):
    def __init__(self, cfg: AgentConfig, *, quote_out: int = 10_000_000, exit_quote_out: int = 120_000_000) -> None:
        super().__init__(cfg)
        self.quote_out = quote_out
        self.exit_quote_out = exit_quote_out
        self.fail_exit_quote = False

    async def fetch_swap_order(
        self,
        client: httpx.AsyncClient,
        *,
        input_mint: str,
        output_mint: str,
        amount_atomic: int,
        taker: str | None = None,
    ) -> dict[str, Any] | None:
        if output_mint == MINT_A:
            return {"outAmount": str(self.quote_out), "priceImpactPct": "0.15", "slippageBps": 50, "router": "jup-test"}
        if self.fail_exit_quote:
            return None
        return {"outAmount": str(self.exit_quote_out), "priceImpactPct": "0.20", "slippageBps": 50, "router": "jup-test"}

    async def fetch_prices_in_sol(
        self, client: httpx.AsyncClient, mints: list[str]
    ) -> tuple[dict[str, float], dict[str, int]]:
        return ({m: 0.00001 for m in mints}, {m: 6 for m in mints})


class _StubSafetyGate(SafetyGate):
    async def check_token_safety(self, *args: Any, **kwargs: Any) -> SafetyReport:
        mint = str(args[1]) if len(args) > 1 else str(kwargs.get("mint") or MINT_A)
        return SafetyReport(mint=mint, passed=True, reasons=[], checked_at=datetime.now(timezone.utc).isoformat())


class _StubGecko(GeckoTerminalClient):
    async def fetch_ohlcv(self, *args: Any, **kwargs: Any) -> OhlcvFetchResult:
        return OhlcvFetchResult(
            candles=[
                Candle(timestamp=1700000000, open=0.001, high=0.0012, low=0.0009, close=0.0011, volume=5000.0),
                Candle(timestamp=1700000300, open=0.0011, high=0.0013, low=0.0010, close=0.00125, volume=7500.0),
            ],
            timeframe="5m",
            source="network_200",
            last_status=200,
            last_ok_at=1700000300.0,
        )


def _mock_dex_transport(price_usd: float = 0.001) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if "dexscreener" in str(request.url):
            return httpx.Response(
                200,
                json=[
                    {
                        "pairAddress": PAIR_A,
                        "dexId": "raydium",
                        "baseToken": {"address": MINT_A, "symbol": "CHIBITEST"},
                        "priceUsd": str(price_usd),
                        "liquidity": {"usd": 85000.0},
                        "marketCap": 250000.0,
                        "txns": {"m5": {"buys": 12, "sells": 5}},
                    }
                ],
            )
        return httpx.Response(200, json={})

    return httpx.MockTransport(handler)


def test_mode_persistence_across_restart_and_live_mode_block(tmp_path: Path) -> None:
    db_path = str(tmp_path / "terminal.duckdb")
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", OPERATOR_API_KEY="op-secret", DUCKDB_PATH=db_path)
    db = AgentDatabase(db_path=db_path, starting_sol=0.7)
    ledger = StateLedger(db)
    app = create_app(config=cfg, db=db, ledger=ledger)
    client = TestClient(app)

    # Auth required
    r_unauth = client.get("/api/terminal/state")
    assert r_unauth.status_code == 401

    headers = {"Authorization": "Bearer op-secret"}
    r_state = client.get("/api/terminal/state", headers=headers)
    assert r_state.status_code == 200
    assert r_state.json()["operating_mode"] == "AUTO"

    # Switch to ASSISTED, then MANUAL
    assert client.post("/api/terminal/mode", headers=headers, json={"operating_mode": "ASSISTED"}).json()["operating_mode"] == "ASSISTED"
    assert client.post("/api/terminal/mode", headers=headers, json={"operating_mode": "MANUAL"}).json()["operating_mode"] == "MANUAL"
    db.close()

    # Re-open DB (simulating service restart) — mode must persist
    db2 = AgentDatabase(db_path=db_path, starting_sol=0.7)
    assert db2.get_state()["operating_mode"] == "MANUAL"
    db2.close()

    # Live mode strictly forbidden on all terminal endpoints
    live_cfg = AgentConfig(_env_file=None, EXECUTION_MODE="live", OPERATOR_API_KEY="op-secret", DUCKDB_PATH=str(tmp_path / "live.duckdb"))
    live_app = create_app(config=live_cfg)
    live_client = TestClient(live_app)
    r_live = live_client.get("/api/terminal/state", headers=headers)
    assert r_live.status_code == 403


def test_manual_buy_idempotency_protection_floor_quick_sell_and_attribution(tmp_path: Path) -> None:
    db_path = str(tmp_path / "manual_flow.duckdb")
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", OPERATOR_API_KEY="op-secret", HARD_STOP_LOSS_PCT=0.25)
    db = AgentDatabase(db_path=db_path, starting_sol=0.7)
    ledger = StateLedger(db)
    jup = _StubJupiter(cfg, quote_out=10_000_000, exit_quote_out=60_000_000)
    http = httpx.AsyncClient(transport=_mock_dex_transport(0.001))
    app = create_app(
        config=cfg,
        db=db,
        ledger=ledger,
        http_client=http,
        jupiter=jup,
        gecko=_StubGecko(cfg),
        safety_gate=_StubSafetyGate(cfg, jup),
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer op-secret"}

    # 1. Manual market BUY with idempotency key
    buy_headers = {**headers, "X-Idempotency-Key": "idem-buy-1"}
    r_buy = client.post(
        "/api/terminal/order",
        headers=buy_headers,
        json={
            "side": "BUY",
            "order_type": "MARKET",
            "mint": MINT_A,
            "symbol": "CHIBITEST",
            "amount_sol": 0.10,
            "management_ownership": "OPERATOR_MANAGED",
        },
    )
    assert r_buy.status_code == 200
    assert r_buy.json()["executed"] is True

    # Replay with same idempotency key returns duplicate=True without opening a second buy
    r_dup = client.post(
        "/api/terminal/order",
        headers=buy_headers,
        json={
            "side": "BUY",
            "order_type": "MARKET",
            "mint": MINT_A,
            "amount_sol": 0.10,
        },
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["duplicate"] is True

    # 2. Attempting to loosen SL beyond mandatory system floor (25%) is rejected
    r_bad_sl = client.post(
        f"/api/terminal/positions/{MINT_A}/protection",
        headers=headers,
        json={"stop_loss_pct": 0.40},
    )
    assert r_bad_sl.status_code == 400

    # Tightening SL to 15% + setting breakeven succeeds
    r_ok_sl = client.post(
        f"/api/terminal/positions/{MINT_A}/protection",
        headers=headers,
        json={"stop_loss_pct": 0.15, "set_breakeven": True},
    )
    assert r_ok_sl.status_code == 200
    assert r_ok_sl.json()["position"]["effective_hard_stop_pct"] == 0.15
    assert r_ok_sl.json()["position"]["breakeven_armed"] is True

    # 3. Genuine candles endpoint returns real candles & trade markers
    r_candles = client.get(f"/api/terminal/candles/{PAIR_A}?timeframe=5m&mint={MINT_A}", headers=headers)
    assert r_candles.status_code == 200
    c_json = r_candles.json()
    assert len(c_json["candles"]) == 2
    assert c_json["stale"] is False
    assert len(c_json["trade_markers"]) == 1

    # 4. Partial quick sell 50%, then full sell 100%
    r_p1 = client.post(f"/api/terminal/positions/{MINT_A}/sell", headers=headers, json={"sell_pct": 50})
    assert r_p1.status_code == 200
    assert r_p1.json()["side"] == "PARTIAL_SELL"

    r_p2 = client.post(f"/api/terminal/positions/{MINT_A}/sell", headers=headers, json={"sell_pct": 100})
    assert r_p2.status_code == 200
    assert r_p2.json()["side"] == "SELL"

    # 5. Attribution separates MANUAL_ENTRY / MANUAL_EXIT from AI-only summary
    closed = db.get_recent_closed_trades(limit=10)
    assert len(closed) == 1
    assert closed[0]["attribution"] == "MANUAL_ENTRY / MANUAL_EXIT"
    assert db.get_closed_trades_summary(ai_only=True)["total_trades"] == 0
    assert db.get_closed_trades_summary(ai_only=False)["total_trades"] == 1
    db.close()


@pytest.mark.asyncio
async def test_take_control_blocks_stale_ai_exit_but_preserves_mandatory_hard_stop(tmp_path: Path) -> None:
    db_path = str(tmp_path / "ownership.duckdb")
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", AI_POSITION_MANAGER_ENABLED=True, HARD_STOP_LOSS_PCT=0.25)
    db = AgentDatabase(db_path=db_path, starting_sol=0.7)
    ledger = StateLedger(db)
    opened_at = datetime.now(timezone.utc).isoformat()

    pos = {
        "slot": "chart_slot",
        "mint": MINT_A,
        "symbol": "OWNTEST",
        "pair_address": PAIR_A,
        "dex_id": "raydium",
        "opened_at": opened_at,
        "token_amount": 10_000_000,
        "reference_token_amount": 10_000_000,
        "token_decimals": 6,
        "entry_sol": 0.10,
        "initial_entry_sol": 0.10,
        "remaining_cost_basis_sol": 0.10,
        "current_sol_value": 0.10,
        "peak_sol_value": 0.10,
        "entry_origin": "AI",
        "management_ownership": "AI_MANAGED",
        "ownership_version": 0,
    }
    ledger.update_lane_positions_only(lane="chart_slot", positions=[pos], focus_state="IN_POSITION")

    class _RacingDecisionClient(GeminiDecisionClient):
        async def evaluate_positions_batch(self, contexts: list[dict[str, Any]], *, config: AgentConfig) -> dict[str, PositionAssessment]:
            # Simulate operator clicking "Take Control" while Gemini request is in flight!
            ledger.set_position_ownership(mint=MINT_A, ownership="OPERATOR_MANAGED", opened_at=opened_at)
            now_iso = datetime.now(timezone.utc).isoformat()
            return {
                f"{MINT_A}:{opened_at}": PositionAssessment(
                    mint=MINT_A,
                    opened_at=opened_at,
                    symbol="OWNTEST",
                    action="EXIT",
                    confidence=0.95,
                    rationale="AI wants to exit",
                    source="gemini_live",
                    assessed_at=now_iso,
                    observed_pnl_pct=0.0,
                )
            }

    jup = _StubJupiter(cfg, exit_quote_out=100_000_000)
    async with httpx.AsyncClient(transport=_mock_dex_transport(0.001)) as http:
        res = await run_position_monitor_node(
            {},
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=jup,
            decision_client=_RacingDecisionClient(api_key="test"),
        )
    # Stale AI EXIT must NOT execute after Take Control, yet assessment is still recorded as advisory!
    assert res["pending_order"] is None
    st_after = db.get_state()
    assert st_after["chart_positions"][0]["management_ownership"] == "OPERATOR_MANAGED"
    assert st_after["chart_positions"][0]["last_ai_assessment"]["action"] == "EXIT"

    # However, mandatory HARD_STOP_LOSS (-30% <= -25%) MUST still fire on OPERATOR_MANAGED position
    op_pos = dict(st_after["chart_positions"][0])
    ex = evaluate_chart_exit(
        op_pos,
        current_sol=0.07,
        current_liquidity_usd=85000.0,
        buys_5m=5,
        sells_5m=5,
        flow_available=True,
        config=cfg,
    )
    assert ex is not None
    assert "HARD_STOP_LOSS" in ex.order.reason
    assert ex.order.exit_origin == "PROTECTIVE"

    # Optional AI PARTIAL_TP (+20%) must NOT fire on OPERATOR_MANAGED position
    op_pos_gain = dict(st_after["chart_positions"][0])
    ex_gain = evaluate_chart_exit(
        op_pos_gain,
        current_sol=0.12,
        current_liquidity_usd=85000.0,
        buys_5m=10,
        sells_5m=2,
        flow_available=True,
        config=cfg,
    )
    assert ex_gain is None
    db.close()


@pytest.mark.asyncio
async def test_conditional_limit_buy_and_stop_loss_awaiting_quote(tmp_path: Path) -> None:
    db_path = str(tmp_path / "cond.duckdb")
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper")
    db = AgentDatabase(db_path=db_path, starting_sol=0.7)
    ledger = StateLedger(db)
    jup = _StubJupiter(cfg, quote_out=10_000_000, exit_quote_out=90_000_000)
    safety = _StubSafetyGate(cfg, jup)

    # Create a LIMIT_BUY at $0.0010 for 0.10 SOL
    cond, created = db.create_conditional_order(
        {
            "order_id": "ord-limit-1",
            "mint": MINT_A,
            "symbol": "COND",
            "pair_address": PAIR_A,
            "side": "BUY",
            "order_type": "LIMIT_BUY",
            "amount_sol": 0.10,
            "limit_price_usd": 0.0010,
            "reserved_sol": 0.10,
            "status": "PENDING",
        }
    )
    assert created is True
    assert ledger.get_capital_summary()["reserved_sol"] == 0.10
    assert ledger.get_capital_summary()["available_sol"] == 0.60

    # Price is $0.0009 <= $0.0010 -> triggers & fills!
    pairs_low = [{"pairAddress": PAIR_A, "dexId": "raydium", "baseToken": {"address": MINT_A, "symbol": "COND"}, "priceUsd": "0.0009", "liquidity": {"usd": 50000.0}}]
    async with httpx.AsyncClient(transport=_mock_dex_transport(0.0009)) as http:
        res = await evaluate_conditional_orders(
            conditional_orders=[cond],
            pairs=pairs_low,
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=jup,
            safety_gate=safety,
        )
    assert len(res) == 1 and res[0]["executed"] is True
    assert db.get_conditional_order("ord-limit-1")["status"] == "FILLED"
    assert ledger.get_capital_summary()["reserved_sol"] == 0.0

    # Now create a STOP_LOSS conditional order and simulate unavailable quote -> AWAITING_QUOTE
    sl_ord, _ = db.create_conditional_order(
        {
            "order_id": "ord-sl-1",
            "mint": MINT_A,
            "symbol": "COND",
            "pair_address": PAIR_A,
            "side": "SELL",
            "order_type": "STOP_LOSS",
            "sell_pct": 100.0,
            "trigger_price_usd": 0.0008,
            "reserved_tokens": 10_000_000,
            "status": "PENDING",
        }
    )
    jup.fail_exit_quote = True
    pairs_drop = [{"pairAddress": PAIR_A, "dexId": "raydium", "baseToken": {"address": MINT_A, "symbol": "COND"}, "priceUsd": "0.0007", "liquidity": {"usd": 50000.0}}]
    async with httpx.AsyncClient(transport=_mock_dex_transport(0.0007)) as http:
        res_sl = await evaluate_conditional_orders(
            conditional_orders=[sl_ord],
            pairs=pairs_drop,
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=jup,
            safety_gate=safety,
        )
    assert res_sl[0]["executed"] is False
    assert db.get_conditional_order("ord-sl-1")["status"] == "AWAITING_QUOTE"
    # Position is preserved, never fabricated!
    assert len(db.get_state()["chart_positions"]) == 1
    db.close()


def test_strategy_cooldown_override_safety_veto_and_manual_sell_unblocked(tmp_path: Path) -> None:
    db_path = str(tmp_path / "cooldown_override.duckdb")
    cfg = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        OPERATOR_API_KEY="op-secret",
        VAMPIRE_ASSESSMENT_MODE="ENFORCED",
    )
    db = AgentDatabase(db_path=db_path, starting_sol=0.7)
    ledger = StateLedger(db)
    jup = _StubJupiter(cfg, quote_out=10_000_000, exit_quote_out=110_000_000)
    http = httpx.AsyncClient(transport=_mock_dex_transport(0.001))
    app = create_app(
        config=cfg,
        db=db,
        ledger=ledger,
        http_client=http,
        jupiter=jup,
        gecko=_StubGecko(cfg),
        safety_gate=_StubSafetyGate(cfg, jup),
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer op-secret"}

    # 1. Discretionary strategy cooldown (VAMP_2_STRIKES) blocks manual BUY without explicit override
    db.set_cooldown(MINT_A, minutes=20.0, reason="VAMP_2_STRIKES")

    r_quote = client.post(
        "/api/terminal/quote",
        headers=headers,
        json={"side": "BUY", "mint": MINT_A, "amount_sol": 0.10},
    )
    assert r_quote.status_code == 200
    cd_info = r_quote.json()["cooldown"]
    assert cd_info["reason"] == "VAMP_2_STRIKES"
    assert cd_info["override_eligible"] is True
    assert cd_info["remaining_seconds"] > 0

    r_blocked = client.post(
        "/api/terminal/order",
        headers=headers,
        json={"side": "BUY", "order_type": "MARKET", "mint": MINT_A, "amount_sol": 0.10},
    )
    assert r_blocked.status_code == 400
    assert "ON_COOLDOWN" in r_blocked.json()["detail"]

    # Autonomous & live-mode reservations must never bypass strategy cooldown
    _, auto_err = ledger.reserve_buy_slot(
        lane="chart_slot",
        mint=MINT_A,
        required_sol=0.10,
        max_lane_positions=1,
        max_open_positions=2,
        daily_max_loss_pct=0.25,
        is_manual_entry=False,
        override_strategy_cooldown=True,
        execution_mode="paper",
        vampire_mode="ENFORCED",
    )
    assert auto_err == "ON_COOLDOWN"

    _, live_err = ledger.reserve_buy_slot(
        lane="chart_slot",
        mint=MINT_A,
        required_sol=0.10,
        max_lane_positions=1,
        max_open_positions=2,
        daily_max_loss_pct=0.25,
        is_manual_entry=True,
        override_strategy_cooldown=True,
        execution_mode="live",
        vampire_mode="ENFORCED",
    )
    assert live_err == "ON_COOLDOWN"

    # 2. Explicit operator override succeeds in paper mode AND preserves AI_MANAGED ownership
    r_ok = client.post(
        "/api/terminal/order",
        headers=headers,
        json={
            "side": "BUY",
            "order_type": "MARKET",
            "mint": MINT_A,
            "amount_sol": 0.10,
            "management_ownership": "AI_MANAGED",
            "override_strategy_cooldown": True,
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["executed"] is True
    assert r_ok.json()["cooldown_overridden"] is True
    assert r_ok.json()["cooldown_override_reason"] == "VAMP_2_STRIKES"

    # Global cooldown record is preserved (NOT deleted or reset)
    assert db.is_on_cooldown(MINT_A) is True
    # Ownership is AI_MANAGED as requested by operator
    st = db.get_state()
    assert st["chart_positions"][0]["management_ownership"] == "AI_MANAGED"
    # Audit log recorded the override
    audit = db.get_operator_audit_log(limit=5)
    assert audit[0]["action"] == "MANUAL_BUY_COOLDOWN_OVERRIDE"
    assert "VAMP_2_STRIKES" in audit[0]["detail"]

    # 3. Manual SELL is NEVER blocked even if a SAFETY veto cooldown is placed on the mint
    db.set_cooldown(MINT_A, minutes=60.0, reason="SAFETY:MINT_AUTH_ACTIVE")
    r_sell = client.post(
        "/api/terminal/order",
        headers=headers,
        json={"side": "SELL", "order_type": "MARKET", "mint": MINT_A, "sell_pct": 100},
    )
    assert r_sell.status_code == 200
    assert r_sell.json()["executed"] is True

    # Closed lifecycle attribution preserves cooldown override provenance
    closed = db.get_recent_closed_trades(limit=5)
    assert closed[0]["cooldown_overridden"] is True
    assert closed[0]["cooldown_override_reason"] == "VAMP_2_STRIKES"

    # 4. Mandatory SAFETY veto cooldown CANNOT be overridden even with override_strategy_cooldown=True
    r_veto = client.post(
        "/api/terminal/order",
        headers=headers,
        json={
            "side": "BUY",
            "order_type": "MARKET",
            "mint": MINT_A,
            "amount_sol": 0.10,
            "override_strategy_cooldown": True,
        },
    )
    assert r_veto.status_code == 400
    assert "SAFETY_COOLDOWN_VETO" in r_veto.json()["detail"]
    db.close()
