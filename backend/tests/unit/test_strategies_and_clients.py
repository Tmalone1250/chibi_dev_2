"""Unit tests for Phase 2: safety gate, breakout ignition, scalper, Leg 2, exits, and Helius parser."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from chibi.clients.geckoterminal import Candle
from chibi.clients.helius import parse_helius_swap_event
from chibi.config import AgentConfig
from chibi.domain.pool_identity import WSOL_MINT
from chibi.strategies.breakout_ignition import evaluate_breakout_ignition
from chibi.strategies.chart_exits import evaluate_chart_exit
from chibi.strategies.leg2_predictor import compute_leg2_score
from chibi.strategies.safety_gate import evaluate_jupiter_shield, evaluate_rugcheck_report
from chibi.strategies.scalper_engine import evaluate_scalper_entry
from chibi.strategies.whale_exits import evaluate_whale_exit


def _make_ignition_candles() -> list[Candle]:
    """Build 14 closed 5m candles forming a tight coil followed by a strong breakout bar."""
    base_ts = 1_700_000_000.0
    candles: list[Candle] = []
    # Realistic rally -> pullback -> tight coil around 1.00-1.02 so RSI stays ~60
    prices = [0.95, 1.01, 0.98, 1.02, 0.97, 0.99, 0.96, 1.00, 0.99, 1.005, 1.01, 1.015, 1.02]
    for i, p in enumerate(prices):
        candles.append(
            Candle(
                timestamp=base_ts + i * 300,
                open=p * 0.995,
                high=p * 1.01,
                low=p * 0.99,
                close=p,
                volume=1000.0,
            )
        )
    # Breakout candle: closes well above swing high (1.0302) with strong body & 2.5x volume, <12% above EMA9
    candles.append(
        Candle(
            timestamp=base_ts + len(prices) * 300,
            open=1.02,
            high=1.08,
            low=1.018,
            close=1.075,
            volume=2500.0,
        )
    )
    return candles


def test_breakout_ignition_and_scalper_entry() -> None:
    cfg = AgentConfig(_env_file=None, MIN_WATCHLIST_SOAK_MINUTES=3.0)
    candles = _make_ignition_candles()
    bt = evaluate_breakout_ignition(candles, timeframe="5m", buys_5m=30, sells_5m=8, buys_1h=120, config=cfg)
    assert bt is not None
    assert bt.score >= 75
    assert bt.state == "IGNITION"
    assert bt.detected is True

    # Blocked while soaking (< 3m)
    sig_soak = evaluate_scalper_entry(
        candles, timeframe="5m", time_in_slot_minutes=1.0, buys_5m=30, sells_5m=8, buys_1h=120, config=cfg
    )
    assert sig_soak.eligible is False
    assert "SOAKING" in sig_soak.reason

    # Eligible after soak
    sig_ok = evaluate_scalper_entry(
        candles, timeframe="5m", time_in_slot_minutes=4.0, buys_5m=30, sells_5m=8, buys_1h=120, config=cfg
    )
    assert sig_ok.eligible is True
    assert sig_ok.setup_type == "BREAKOUT_IGNITION"


def test_leg2_predictor_scoring() -> None:
    res = compute_leg2_score(
        buys_5m=25,
        sells_5m=5,
        vol_5m_usd=20_000.0,
        vol_1h_usd=100_000.0,
        price_change_5m_pct=8.0,
        price_change_1h_pct=20.0,
        market_cap_usd=500_000.0,
        liquidity_usd=60_000.0,
        entry_liquidity_usd=60_000.0,
    )
    assert res.score >= 90.0


def test_safety_gate_parsers() -> None:
    cfg = AgentConfig()
    bad_rc = {"rugged": False, "mintAuthority": "SomeAuth111", "topHolders": [{"pct": 25.0}]}
    reasons, top10, _ = evaluate_rugcheck_report(bad_rc, cfg)
    assert "rugcheck:mint_authority_active" in reasons
    assert top10 == 25.0

    bad_shield = {"warnings": {"MINT1": [{"type": "HONEYPOT", "severity": "critical"}]}}
    valid, sh_reasons = evaluate_jupiter_shield(bad_shield, "MINT1")
    assert valid is True
    assert any("HONEYPOT" in r for r in sh_reasons)


def test_chart_exit_layers() -> None:
    cfg = AgentConfig()
    opened = datetime.now(timezone.utc) - timedelta(minutes=6)
    base_pos = {
        "mint": "MINT_TEST",
        "symbol": "TEST",
        "opened_at": opened.isoformat(),
        "token_amount": 1000,
        "entry_sol": 0.5,
        "initial_entry_sol": 0.5,
        "remaining_cost_basis_sol": 0.5,
        "entry_fee_sol": 0.001,
        "fee_accounting_status": "PAPER_ASSUMED",
        "entry_liquidity_usd": 50_000.0,
        "peak_sol_value": 0.5,
    }

    # Hard stop at -12%
    p1 = dict(base_pos)
    ex = evaluate_chart_exit(
        p1, current_sol=0.44, current_liquidity_usd=50_000.0, buys_5m=10, sells_5m=5, flow_available=True, config=cfg
    )
    assert ex is not None and ex.priority == 0 and ex.order.side == "SELL"

    # Partial TP at +16%
    p2 = dict(base_pos)
    ex2 = evaluate_chart_exit(
        p2, current_sol=0.58, current_liquidity_usd=50_000.0, buys_5m=10, sells_5m=5, flow_available=True, config=cfg
    )
    assert ex2 is not None and ex2.priority == 2 and ex2.order.side == "PARTIAL_SELL"
    assert ex2.order.amount_atomic == 500


def test_whale_exit_layers_and_helius_parser() -> None:
    cfg = AgentConfig()
    opened = datetime.now(timezone.utc) - timedelta(seconds=310)
    pos = {
        "mint": "MINT_W",
        "symbol": "WHL",
        "opened_at": opened.isoformat(),
        "token_amount": 1000,
        "entry_sol": 0.25,
        "initial_entry_sol": 0.25,
        "remaining_cost_basis_sol": 0.25,
        "peak_sol_value": 0.25,
        "whale_shadow_exit_flag": False,
    }
    # Time stop (>300s and +1% < +4%)
    order = evaluate_whale_exit(pos, current_sol=0.2525, config=cfg)
    assert order is not None and "WHALE_TIME_STOP" in order.reason

    # Shadow exit preempts everything
    pos["whale_shadow_exit_flag"] = True
    order2 = evaluate_whale_exit(pos, current_sol=0.29, config=cfg)
    assert order2 is not None and order2.reason == "WHALE_SHADOW_EXIT"

    # Helius SWAP event parser
    tx = {
        "type": "SWAP",
        "signature": "sig_abc",
        "feePayer": "WHALE_1",
        "timestamp": 1_700_000_000,
        "nativeTransfers": [{"fromUserAccount": "WHALE_1", "toUserAccount": "POOL", "amount": 2_000_000_000}],
        "tokenTransfers": [
            {"mint": WSOL_MINT, "fromUserAccount": "WHALE_1", "toUserAccount": "POOL", "tokenAmount": 2.0},
            {"mint": "MEME_MINT", "fromUserAccount": "POOL", "toUserAccount": "WHALE_1", "tokenAmount": 50000},
        ],
    }
    ev = parse_helius_swap_event(tx, tracked_wallets={"WHALE_1"}, strict_roster=True)
    assert ev is not None
    assert ev["side"] == "BUY"
    assert ev["sol_amount"] == 2.0
    assert ev["mint"] == "MEME_MINT"
