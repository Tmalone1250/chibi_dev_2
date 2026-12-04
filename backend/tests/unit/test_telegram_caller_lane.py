"""Unit tests for the TELEGRAM_CALLER lane: extraction, gates, SHADOW/ACTIVE, paper-only guard, and CRUD API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from chibi.api.app import create_app
from chibi.clients.geckoterminal import Candle, OhlcvFetchResult
from chibi.config import AgentConfig
from chibi.domain.models import PendingOrder, SafetyReport
from chibi.engine.executor import execute_pending_order
from chibi.lanes.telegram_caller_lane import TelegramCallerLane, extract_solana_mints
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger

# Valid 32-byte Solana pubkey (Bonk mint) and another valid 32-byte pubkey (JUP mint)
MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MINT_B = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
PAIR_A = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"


def _make_config(**overrides: Any) -> AgentConfig:
    base = dict(
        EXECUTION_MODE="paper",
        DUCKDB_PATH=":memory:",
        GEMINI_API_KEY="",
        BIRDEYE_API_KEY="",
        TELEMETRY_API_KEY="",
        TELEGRAM_CALLER_LANE_ENABLED=True,
        TELEGRAM_CALL_STALE_SECONDS=60,
        TELEGRAM_CALL_DEDUPE_COOLDOWN_SECONDS=900,
        TELEGRAM_CALLER_MIN_CONFIDENCE=0.65,
        TRADE_SIZE_SOL=0.2,
        PAPER_STARTING_SOL=2.0,
    )
    base.update(overrides)
    return AgentConfig(**base)


def _make_mocks(
    *,
    safety_passed: bool = True,
    verdict: str = "ENTER",
    confidence: float = 0.82,
    price_usd: float = 0.0025,
) -> tuple[Any, Any, Any, Any]:
    birdeye = MagicMock()
    birdeye.fetch_token_overview = AsyncMock(
        return_value={
            "symbol": "BONK",
            "price": price_usd,
            "liquidity": 120_000.0,
            "mc": 1_500_000.0,
            "decimals": 5,
            "lastTradePairAddress": PAIR_A,
            "priceChange5mPercent": 4.2,
        }
    )
    birdeye.fetch_pair_trades = AsyncMock(
        return_value={
            "buys_count": 32,
            "sells_count": 10,
            "buy_vol_usd": 24_000.0,
            "sell_vol_usd": 6_000.0,
            "distinct_buyers": 25,
            "distinct_sellers": 8,
        }
    )
    birdeye.fetch_ohlcv_v3 = AsyncMock(
        return_value=OhlcvFetchResult(
            candles=[
                Candle(
                    timestamp=datetime.now(timezone.utc).timestamp() - 30.0,
                    open=price_usd * 0.96,
                    high=price_usd * 1.01,
                    low=price_usd * 0.95,
                    close=price_usd,
                    volume=15_000.0,
                )
            ],
            timeframe="1m",
            source="birdeye_200",
        )
    )
    birdeye.get_telemetry_snapshot = MagicMock(
        return_value={
            "enabled": True,
            "configured": True,
            "cu_used_month": 50_000,
            "cu_monthly_budget": 2_500_000,
            "cu_budget_pct": 2.0,
            "cu_hard_stopped": False,
        }
    )

    safety_gate = MagicMock()
    safety_gate.check_token_safety = AsyncMock(
        return_value=SafetyReport(
            mint=MINT_A,
            passed=safety_passed,
            reasons=[] if safety_passed else ["rugcheck:mint_authority_active"],
            top10_holders_pct=12.0,
            lp_locked_pct=99.0,
        )
    )

    decision_client = MagicMock()
    decision_client.evaluate_telegram_call = AsyncMock(
        return_value={
            "verdict": verdict,
            "confidence": confidence,
            "reason": f"TEST_{verdict}",
            "reason_code": "HEALTHY_EARLY_ENTRY" if verdict == "ENTER" else "POST_CALL_SPIKE_EXHAUSTION",
            "source": "gemini_live",
            "probabilities": {verdict: confidence},
        }
    )

    jupiter = MagicMock()
    jupiter.fetch_swap_order = AsyncMock(
        return_value={
            "outAmount": "80000000",
            "priceImpactPct": "-0.004",
            "router": "metis",
            "routePlan": [{"swapInfo": {"inputMint": "So11111111111111111111111111111111111111112", "outputMint": MINT_A, "ammKey": PAIR_A}}],
        }
    )
    return birdeye, safety_gate, decision_client, jupiter


def test_extract_solana_mints_from_raw_and_links() -> None:
    text = (
        f"New gem! https://pump.fun/coin/{MINT_A} "
        f"and https://dexscreener.com/solana/{MINT_A} "
        f"also https://birdeye.so/token/{MINT_B}?chain=solana "
        f"and https://gmgn.ai/sol/token/ref123_{MINT_B} "
        "ignore WSOL So11111111111111111111111111111111111111112 "
        "and invalid NotAValidSolanaMintAddress123456789012345"
    )
    mints = extract_solana_mints(text)
    assert mints == [MINT_A, MINT_B]


@pytest.mark.asyncio
async def test_stale_call_rejected_without_enrichment() -> None:
    cfg = _make_config()
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    birdeye, safety_gate, decision_client, jupiter = _make_mocks()
    caller = db.create_telegram_caller(chat_identifier="@alpha_calls", display_name="Alpha Calls")

    async with httpx.AsyncClient() as http_client:
        lane = TelegramCallerLane(
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            birdeye=birdeye,
            safety_gate=safety_gate,
            decision_client=decision_client,
        )
        now = datetime.now(timezone.utc)
        res = await lane.process_incoming_message(
            chat_id=-100111,
            chat_username="alpha_calls",
            message_id=101,
            text=f"Buy {MINT_A}",
            message_date=now - timedelta(seconds=75),
            now_utc=now,
        )
    assert len(res) == 1
    assert res[0]["status"] == "SKIPPED_STALE"
    birdeye.fetch_token_overview.assert_not_called()
    safety_gate.check_token_safety.assert_not_called()
    decision_client.evaluate_telegram_call.assert_not_called()
    db.close()


@pytest.mark.asyncio
async def test_dedupe_cooldown_15m_per_caller_per_mint() -> None:
    cfg = _make_config()
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    birdeye, safety_gate, decision_client, jupiter = _make_mocks()
    db.create_telegram_caller(chat_identifier="@caller_one", display_name="Caller One")
    db.create_telegram_caller(chat_identifier="@caller_two", display_name="Caller Two")

    async with httpx.AsyncClient() as http_client:
        lane = TelegramCallerLane(
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            birdeye=birdeye,
            safety_gate=safety_gate,
            decision_client=decision_client,
        )
        t0 = datetime.now(timezone.utc)
        first = await lane.process_incoming_message(
            chat_id=1,
            chat_username="caller_one",
            message_id=1,
            text=f"https://pump.fun/{MINT_A}",
            message_date=t0 - timedelta(seconds=5),
            now_utc=t0,
        )
        assert first[0]["status"] == "SHADOW_ENTER"

        # Same caller, same mint 5 minutes later -> SKIPPED_DEDUPE
        t1 = t0 + timedelta(minutes=5)
        second = await lane.process_incoming_message(
            chat_id=1,
            chat_username="caller_one",
            message_id=2,
            text=f"Still liking {MINT_A}",
            message_date=t1 - timedelta(seconds=3),
            now_utc=t1,
        )
        assert second[0]["status"] == "SKIPPED_DEDUPE"

        # Different caller, same mint -> allowed
        third = await lane.process_incoming_message(
            chat_id=2,
            chat_username="caller_two",
            message_id=3,
            text=f"Fresh call {MINT_A}",
            message_date=t1 - timedelta(seconds=2),
            now_utc=t1,
        )
        assert third[0]["status"] == "SHADOW_ENTER"
    db.close()


@pytest.mark.asyncio
async def test_shadow_vs_active_execution_gating_and_paper_guard() -> None:
    cfg = _make_config(EXECUTION_MODE="paper")
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    birdeye, safety_gate, decision_client, jupiter = _make_mocks(verdict="ENTER", confidence=0.85, price_usd=0.0031)

    shadow_caller = db.create_telegram_caller(chat_identifier="@shadow_ch", display_name="Shadow Ch")
    active_caller = db.create_telegram_caller(chat_identifier="-100999888", display_name="Active Ch")
    db.update_telegram_caller(active_caller["id"], mode="ACTIVE")

    async with httpx.AsyncClient() as http_client:
        lane = TelegramCallerLane(
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            birdeye=birdeye,
            safety_gate=safety_gate,
            decision_client=decision_client,
        )
        now = datetime.now(timezone.utc)

        # 1. SHADOW caller -> logs SHADOW_ENTER + shadow_entry_price_usd, zero orders submitted
        s_res = await lane.process_incoming_message(
            chat_id=10,
            chat_username="shadow_ch",
            message_id=10,
            text=f"Shadow call {MINT_A}",
            message_date=now - timedelta(seconds=4),
            now_utc=now,
        )
        assert s_res[0]["status"] == "SHADOW_ENTER"
        assert s_res[0]["trade_id"] is None
        assert s_res[0]["birdeye_snapshot"]["shadow_entry_price_usd"] == pytest.approx(0.0031)
        assert len(db.get_state()["chart_positions"]) == 0

        # 2. ACTIVE caller -> executes in paper mode, links trade_id, attaches caller_id
        a_res = await lane.process_incoming_message(
            chat_id=-100999888,
            chat_username=None,
            message_id=11,
            text=f"Active call {MINT_A}",
            message_date=now - timedelta(seconds=4),
            now_utc=now,
        )
        assert a_res[0]["status"] == "EXECUTED"
        assert a_res[0]["trade_id"] is not None
        positions = db.get_state()["chart_positions"]
        assert len(positions) == 1
        assert positions[0]["strategy"] == "TELEGRAM_CALLER"
        assert positions[0]["caller_id"] == active_caller["id"]

        # 3. Paper-only guard in executor rejects live execution for TELEGRAM_CALLER
        live_cfg = _make_config(EXECUTION_MODE="live")
        live_order = PendingOrder(
            lane="chart_slot",
            side="BUY",
            mint=MINT_B,
            symbol="JUP",
            amount_atomic=int(0.2 * 1e9),
            strategy="TELEGRAM_CALLER",
            caller_id=active_caller["id"],
        )
        live_res = await execute_pending_order(
            live_order,
            config=live_cfg,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            safety_gate=safety_gate,
        )
        assert live_res["executed"] is False
        assert live_res["reason"] == "TELEGRAM_CALLER_PAPER_ONLY"
    db.close()


def test_telegram_calls_crud_api_and_whitelist_reload() -> None:
    cfg = _make_config()
    db = AgentDatabase(":memory:", starting_sol=2.0)
    ledger = StateLedger(db)
    birdeye, safety_gate, decision_client, jupiter = _make_mocks()
    lane = TelegramCallerLane(
        config=cfg,
        db=db,
        ledger=ledger,
        http_client=httpx.AsyncClient(),
        jupiter=jupiter,
        birdeye=birdeye,
        safety_gate=safety_gate,
        decision_client=decision_client,
    )
    app = create_app(
        config=cfg,
        db=db,
        ledger=ledger,
        birdeye=birdeye,
        telegram_caller_lane=lane,
    )
    client = TestClient(app)

    # POST always initializes as SHADOW and immediately reloads in-memory whitelist
    r_create = client.post(
        "/api/telegram-calls/callers",
        json={"chat_identifier": "@trench_alpha", "display_name": "Trench Alpha", "notes": "SectBot 3.8x"},
    )
    assert r_create.status_code == 201
    caller = r_create.json()["caller"]
    assert caller["mode"] == "SHADOW"
    assert caller["chat_identifier"] == "@trench_alpha"
    assert lane.match_caller(chat_username="trench_alpha") is not None

    # Duplicate returns 409
    r_dup = client.post(
        "/api/telegram-calls/callers",
        json={"chat_identifier": "@trench_alpha", "display_name": "Dup"},
    )
    assert r_dup.status_code == 409

    # PATCH updates mode to ACTIVE and reloads whitelist
    r_patch = client.patch(
        f"/api/telegram-calls/callers/{caller['id']}",
        json={"mode": "ACTIVE", "notes": "Promoted"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["caller"]["mode"] == "ACTIVE"
    assert lane.match_caller(chat_username="trench_alpha")["mode"] == "ACTIVE"

    # GET overview, callers, feed, trades
    r_ov = client.get("/api/telegram-calls/overview")
    assert r_ov.status_code == 200
    assert r_ov.json()["paper_only_enforced"] is True
    assert r_ov.json()["summary"]["callers_active"] == 1

    r_list = client.get("/api/telegram-calls/callers")
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 1

    r_feed = client.get("/api/telegram-calls/feed")
    assert r_feed.status_code == 200
    assert r_feed.json()["total"] == 0

    r_trades = client.get("/api/telegram-calls/trades")
    assert r_trades.status_code == 200
    assert r_trades.json()["open_positions"] == []

    # DELETE with 0 calls removes row; with >= 1 call archives to DISABLED
    r_del = client.delete(f"/api/telegram-calls/callers/{caller['id']}")
    assert r_del.status_code == 200
    assert r_del.json()["outcome"] == "deleted"
    assert lane.match_caller(chat_username="trench_alpha") is None

    c2 = db.create_telegram_caller(chat_identifier="@keep_history", display_name="Keep History")
    now = datetime.now(timezone.utc)
    db.record_telegram_call(
        caller_id=c2["id"],
        chat_identifier="@keep_history",
        message_id=1,
        mint=MINT_A,
        called_at_utc=now,
        received_at_utc=now,
        call_age_seconds=1.0,
        caller_mode_at_call="SHADOW",
        status="SHADOW_ENTER",
        raw_message_snippet="call",
    )
    r_arch = client.delete(f"/api/telegram-calls/callers/{c2['id']}")
    assert r_arch.status_code == 200
    assert r_arch.json()["outcome"] == "archived"
    assert db.get_telegram_caller(c2["id"])["mode"] == "DISABLED"
    db.close()
