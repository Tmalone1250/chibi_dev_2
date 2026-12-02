"""Full-lifecycle deterministic Paper Trading E2E test: SCANNING -> BUY -> PARTIAL_TP -> SELL -> Telemetry."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from chibi.api.app import create_app
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import FocusState
from chibi.domain.pool_identity import WSOL_MINT
from chibi.engine.graph import build_agent_graph
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.strategies.safety_gate import SafetyGate

MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
POOL = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"


def _build_ignition_ohlcv_list(now_ts: float) -> list[list[float]]:
    base_ts = int((now_ts - 16 * 300) // 300) * 300
    prices = [0.95, 1.01, 0.98, 1.02, 0.97, 0.99, 0.96, 1.00, 0.99, 1.005, 1.01, 1.015, 1.02]
    rows = [
        [base_ts + i * 300, p * 0.995, p * 1.01, p * 0.99, p, 1000.0]
        for i, p in enumerate(prices)
    ]
    rows.append([base_ts + len(prices) * 300, 1.02, 1.08, 1.018, 1.075, 2500.0])
    return rows


@pytest.mark.asyncio
async def test_full_paper_trading_lifecycle_e2e() -> None:
    now_ts = time.time()
    market_state = {
        "token_usd": 1.0,
        "sol_usd": 200.0,
        "quote_sell_lamports": 590_000_000,  # 0.59 SOL (+18%)
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "token-boosts/latest" in url:
            return httpx.Response(200, json=[{"chainId": "solana", "tokenAddress": MINT, "totalAmount": 500}])
        if "token-boosts/top" in url or "token-profiles" in url or "community-takeovers" in url:
            return httpx.Response(200, json=[])
        if "trending_pools" in url:
            return httpx.Response(200, json={"included": []})
        if "/tokens/v2/top" in url:
            return httpx.Response(200, json=[])
        if "/tokens/v2/search" in url:
            return httpx.Response(200, json=[{"id": MINT, "symbol": "BONK", "organicScore": 85.0, "audit": {"isSus": False}}])
        if "/tokens/v1/solana/" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "chainId": "solana",
                        "dexId": "raydium",
                        "pairAddress": POOL,
                        "baseToken": {"address": MINT, "symbol": "BONK", "name": "Bonk"},
                        "priceUsd": str(market_state["token_usd"]),
                        "priceNative": str(market_state["token_usd"] / market_state["sol_usd"]),
                        "marketCap": 500_000.0,
                        "liquidity": {"usd": 80_000.0},
                        "volume": {"m5": 25_000.0, "h1": 120_000.0},
                        "txns": {"m5": {"buys": 32, "sells": 8}, "h1": {"buys": 120, "sells": 50}},
                        "priceChange": {"m5": 6.5, "h1": 18.0},
                        "pairCreatedAt": int((now_ts - 7200) * 1000),
                    }
                ],
            )
        if "/report/summary" in url:
            return httpx.Response(
                200,
                json={
                    "rugged": False,
                    "riskScore": 100,
                    "mintAuthority": None,
                    "freezeAuthority": None,
                    "topHolders": [{"pct": 5.0}],
                    "markets": [{"lp": {"lpLockedPct": 99.0}}],
                    "risks": [],
                },
            )
        if "/ultra/v1/shield" in url:
            return httpx.Response(200, json={"warnings": {MINT: []}})
        if "/ohlcv/minute" in url:
            return httpx.Response(
                200,
                json={"data": {"attributes": {"ohlcv_list": _build_ignition_ohlcv_list(now_ts)}}},
            )
        if "/price/v3" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        WSOL_MINT: {"usdPrice": market_state["sol_usd"], "decimals": 9},
                        MINT: {"usdPrice": market_state["token_usd"], "decimals": 6},
                    }
                },
            )
        if "/swap/v2/order" in url:
            in_mint = request.url.params.get("inputMint")
            amt = int(request.url.params.get("amount") or 0)
            if in_mint == WSOL_MINT:
                # 0.5 SOL buys 100_000_000 atomic tokens (100.0 tokens at 6 decimals)
                return httpx.Response(200, json={"outAmount": "100000000", "priceImpactPct": "0.12", "router": "metis"})
            sol_per_tok = market_state["token_usd"] / market_state["sol_usd"]
            out_lamports = int(round((amt / 1e6) * sol_per_tok * 1e9))
            return httpx.Response(
                200,
                json={"outAmount": str(out_lamports), "priceImpactPct": "0.15", "router": "metis"},
            )
        return httpx.Response(404, json={"detail": f"Unmocked URL: {url}"})

    cfg = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        PAPER_STARTING_SOL=1.0,
        TRADE_SIZE_SOL=0.5,
        OHLCV_PACING_DELAY_SECONDS=0.0,
        JUPITER_REQUEST_DELAY_SECONDS=0.0,
        GEMINI_API_KEY="",  # deterministic offline decision fallback
    )
    db = AgentDatabase(":memory:", starting_sol=cfg.PAPER_STARTING_SOL)
    ledger = StateLedger(db)
    jupiter = JupiterClient(cfg)
    gecko = GeckoTerminalClient(cfg)
    helius = HeliusClient(cfg)
    safety_gate = SafetyGate(cfg, jupiter)
    decision_client = GeminiDecisionClient(api_key="")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        compiled = build_agent_graph(
            config=cfg,
            db=db,
            ledger=ledger,
            decision_client=decision_client,
            http_client=mock_http,
            jupiter=jupiter,
            gecko=gecko,
            safety_gate=safety_gate,
        )
        app = create_app(config=cfg, db=db, http_client=mock_http, helius=helius, gecko=gecko)

        def _state_input() -> dict[str, Any]:
            st = db.get_state()
            return {
                "focus_state": st["focus_state"],
                "sol_balance": st["sol_balance"],
                "daily_start_sol": st["daily_start_sol"],
                "daily_pnl_sol": st["daily_pnl_sol"],
                "active_position": st["active_position"],
                "whale_position": st["whale_position"],
                "chart_positions": st["chart_positions"],
                "whale_positions": st["whale_positions"],
                "last_decision_rationale": st["last_decision_rationale"],
            }

        # Tick 1: Discover + Safety Pass + enters Watchlist (SOAKING < 3m)
        await compiled.ainvoke(_state_input())
        wl = db.get_watchlist()
        assert len(wl) == 1
        assert wl[0]["mint"] == MINT
        assert wl[0]["safety_passed"] is True
        assert db.get_state()["focus_state"] == FocusState.SCANNING.value

        # Fast-forward watchlist soak past 3m
        past_added = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        with db._lock:
            db._conn.execute("UPDATE active_watchlist SET added_at = ? WHERE mint = ?", [past_added, MINT])

        # Tick 2: Breakout Ignition + Alpha approval -> BUY executed -> IN_POSITION
        await compiled.ainvoke(_state_input())
        st_after_buy = db.get_state()
        assert st_after_buy["focus_state"] == FocusState.IN_POSITION.value
        assert len(st_after_buy["chart_positions"]) == 1
        assert st_after_buy["sol_balance"] == pytest.approx(0.499, abs=1e-5)

        # Verify FastAPI /api/telemetry shows the live open position
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api_client:
            t1 = (await api_client.get("/api/telemetry")).json()
            assert t1["focus_state"] == "IN_POSITION"
            assert len(t1["chart_positions"]) == 1
            assert t1["chart_positions"][0]["symbol"] == "BONK"

            # Tick 3: Price rises +18% (100 tokens @ 0.0059 SOL/tok = 0.59 SOL) -> PARTIAL_TP 50%
            market_state["token_usd"] = 1.18  # 1.18 / 200 = 0.0059 SOL/token
            market_state["quote_sell_lamports"] = 295_000_000  # 0.295 SOL for 50% tokens
            await compiled.ainvoke(_state_input())
            st_after_ptp = db.get_state()
            assert st_after_ptp["chart_positions"][0]["partial_tp_taken"] is True
            assert st_after_ptp["chart_positions"][0]["trail_armed"] is True

            # Tick 4: Runner pulls back -12% from peak (0.295 -> 0.255 SOL) -> TRAILING_TP full exit
            market_state["token_usd"] = 1.02  # 50 tokens * 0.0051 = 0.255 SOL
            market_state["quote_sell_lamports"] = 255_000_000
            await compiled.ainvoke(_state_input())

            t2 = (await api_client.get("/api/telemetry")).json()
            assert len(t2["recent_trades"]) == 1
            closed = t2["recent_trades"][0]
            assert closed["symbol"] == "BONK"
            assert closed["partial_tp_taken"] is True
            assert closed["net_pnl_known"] is True
            # Exit total = 0.295 + 0.255 = 0.55 SOL; entry = 0.50 SOL; 3 paper fees = 0.003 SOL -> +0.047 SOL
            assert closed["pnl_sol"] == pytest.approx(0.047, abs=1e-4)
            assert t2["closed_trades_summary"]["wins"] == 1

    db.close()
