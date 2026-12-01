"""Focused tests for paper-only AI position management, deterministic priority, PROTECT tightening, and paper exit quote guard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import PendingOrder, PositionAssessment
from chibi.domain.pool_identity import WSOL_MINT
from chibi.engine.executor import execute_pending_order
from chibi.engine.monitor import is_position_assessment_due, run_position_monitor_node
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger

MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
POOL = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"


def _seed_open_position(db: AgentDatabase, ledger: StateLedger, opened_at: str) -> None:
    ledger.apply_trade_settlement(
        lane="chart_slot",
        side="BUY",
        mint=MINT,
        sol_delta=-0.501,
        pnl_delta=-0.001,
        updated_position={
            "slot": "chart_slot",
            "mint": MINT,
            "symbol": "OFFCUT",
            "pair_address": POOL,
            "dex_id": "raydium",
            "strategy": "AI_DIRECTED_ENTRY",
            "opened_at": opened_at,
            "token_amount": 100_000_000,
            "reference_token_amount": 100_000_000,
            "token_decimals": 6,
            "entry_sol": 0.5,
            "initial_entry_sol": 0.5,
            "remaining_cost_basis_sol": 0.5,
            "entry_fee_sol": 0.001,
            "fee_accounting_status": "PAPER_ASSUMED",
            "current_sol_value": 0.5,
            "peak_sol_value": 0.5,
            "entry_liquidity_usd": 60_000.0,
        },
        opened_at=opened_at,
    )


def test_position_assessment_scheduling() -> None:
    cfg = AgentConfig(_env_file=None, AI_POSITION_POLL_SECONDS=45.0, AI_POSITION_MIN_REASSESS_SECONDS=15.0)
    now = datetime.now(timezone.utc)
    # Due when never assessed
    assert is_position_assessment_due({}, current_pnl_pct=2.0, current_liquidity_usd=50_000.0, config=cfg, now_dt=now) is True
    # Not due 10s later even with large PnL move (respects min reassess floor)
    pos = {
        "last_ai_assessment": {
            "assessed_at": (now - timedelta(seconds=10)).isoformat(),
            "observed_pnl_pct": 0.0,
            "observed_liquidity_usd": 50_000.0,
        }
    }
    assert is_position_assessment_due(pos, current_pnl_pct=8.0, current_liquidity_usd=50_000.0, config=cfg, now_dt=now) is False
    # Due at 20s with material PnL delta >= 4%
    pos["last_ai_assessment"]["assessed_at"] = (now - timedelta(seconds=20)).isoformat()
    assert is_position_assessment_due(pos, current_pnl_pct=5.0, current_liquidity_usd=50_000.0, config=cfg, now_dt=now) is True
    # Due at 50s regardless of PnL change
    pos["last_ai_assessment"]["assessed_at"] = (now - timedelta(seconds=50)).isoformat()
    assert is_position_assessment_due(pos, current_pnl_pct=0.2, current_liquidity_usd=50_000.0, config=cfg, now_dt=now) is True


@pytest.mark.asyncio
async def test_ai_protect_tightens_and_ai_exit_emits_sell() -> None:
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper", AI_POSITION_MANAGER_ENABLED=True)
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    opened_at = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    _seed_open_position(db, ledger, opened_at)

    desired_action = {"action": "PROTECT", "conf": 0.80}

    class StubPosClient(GeminiDecisionClient):
        async def evaluate_positions_batch(self, position_contexts, *, config, timeout_seconds=12.0):
            ctx = position_contexts[0]
            key = f"{ctx['mint']}:{ctx['opened_at']}"
            return {
                key: PositionAssessment(
                    mint=ctx["mint"],
                    opened_at=ctx["opened_at"],
                    symbol=ctx["symbol"],
                    action=desired_action["action"],
                    confidence=desired_action["conf"],
                    rationale=f"Stub {desired_action['action']}",
                    source="gemini_live",
                    assessed_at=datetime.now(timezone.utc).isoformat(),
                    observed_pnl_pct=ctx["gross_pnl_pct"],
                    observed_liquidity_usd=ctx["current_liquidity_usd"],
                )
            }

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/price/v3" in url:
            # 100 tokens @ 0.0052 SOL/token = 0.52 SOL (+4%, no deterministic exit)
            return httpx.Response(
                200,
                json={"data": {WSOL_MINT: {"usdPrice": 200.0, "decimals": 9}, MINT: {"usdPrice": 1.04, "decimals": 6}}},
            )
        if "/tokens/v1/solana/" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "chainId": "solana",
                        "pairAddress": POOL,
                        "baseToken": {"address": MINT, "symbol": "OFFCUT"},
                        "liquidity": {"usd": 60_000.0},
                        "txns": {"m5": {"buys": 15, "sells": 10}},
                        "volume": {"m5": 5000.0, "h1": 40000.0},
                        "priceChange": {"m5": 2.0, "h1": 8.0},
                    }
                ],
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # 1. PROTECT tightens SL to 5% and arms trail/BE
        res1 = await run_position_monitor_node(
            {},
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
            decision_client=StubPosClient(api_key="test"),
        )
        assert res1["pending_order"] is None
        pos_after = db.get_state()["chart_positions"][0]
        assert pos_after["effective_hard_stop_pct"] == 0.05
        assert pos_after["trail_armed"] is True
        assert pos_after["last_ai_assessment"]["action"] == "PROTECT"

        # 2. Age last assessment and return EXIT -> emits paper SELL order
        pos_after["last_ai_assessment"]["assessed_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=60)
        ).isoformat()
        ledger.update_lane_positions_only(lane="chart_slot", positions=[pos_after])
        desired_action["action"] = "EXIT"
        desired_action["conf"] = 0.82

        res2 = await run_position_monitor_node(
            {},
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
            decision_client=StubPosClient(api_key="test"),
        )
        assert res2["pending_order"] is not None
        assert res2["pending_order"]["side"] == "SELL"
        assert "AI_POSITION_EXIT" in res2["pending_order"]["reason"]

        pos_decisions = [d for d in db.get_recent_decisions(limit=10) if d["phase"] == "POSITION"]
        assert len(pos_decisions) == 2
    db.close()


@pytest.mark.asyncio
async def test_paper_exit_unavailable_quote_preserves_position() -> None:
    cfg = AgentConfig(_env_file=None, EXECUTION_MODE="paper")
    db = AgentDatabase(":memory:", starting_sol=1.0)
    ledger = StateLedger(db)
    opened_at = datetime.now(timezone.utc).isoformat()
    _seed_open_position(db, ledger, opened_at)

    order = PendingOrder(
        lane="chart_slot",
        side="SELL",
        mint=MINT,
        symbol="OFFCUT",
        pair_address=POOL,
        amount_atomic=100_000_000,
        strategy="AI_DIRECTED_ENTRY",
        reason="AI_POSITION_EXIT (82%)",
        opened_at=opened_at,
    )

    # Jupiter swap order returns 503 (quote unavailable)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(503))
    ) as http:
        res = await execute_pending_order(
            order,
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=http,
            jupiter=JupiterClient(cfg),
        )

    assert res["executed"] is False
    assert res["reason"] == "PAPER_EXIT_QUOTE_UNAVAILABLE"
    st = db.get_state()
    assert len(st["chart_positions"]) == 1
    assert st["chart_positions"][0]["pending_exit_reason"] == "AI_POSITION_EXIT (82%)"
    assert db.get_recent_closed_trades() == []
    db.close()
