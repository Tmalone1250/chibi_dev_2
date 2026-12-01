"""4-gate Scalper Expert Entry Engine (SWEEP_RECLAIM, DISPLACEMENT_RETEST, BREAKOUT_IGNITION)."""

from __future__ import annotations

from typing import Optional

from chibi.clients.geckoterminal import Candle
from chibi.config import AgentConfig
from chibi.domain.models import ScalperSignal
from chibi.strategies.breakout_ignition import (
    compute_ema_series,
    compute_wilder_rsi,
    evaluate_breakout_ignition,
)


def _detect_sweep_reclaim(candles: list[Candle]) -> bool:
    if len(candles) < 6:
        return False
    prior_window = candles[-13:-3] if len(candles) >= 13 else candles[:-3]
    if not prior_window:
        return False
    swing_low = min(c.low for c in prior_window)
    curr = candles[-1]
    if not (curr.close > curr.open and curr.close > swing_low):
        return False
    return any(c.low < swing_low and c.close > swing_low for c in candles[-3:])


def _detect_displacement_retest(candles: list[Candle], rsi_5m: Optional[float]) -> bool:
    n = len(candles)
    if n < 8 or rsi_5m is None or not (42.0 <= rsi_5m <= 65.0):
        return False
    curr = candles[-1]
    if not (curr.close > curr.open and curr.close > candles[-2].high):
        return False

    ema9 = compute_ema_series([c.close for c in candles], 9)
    start_idx = max(1, n - 8)
    for idx in range(start_idx, n - 2):
        bar = candles[idx]
        body = bar.close - bar.open
        if body <= 0:
            continue
        prior = candles[max(0, idx - 10) : idx]
        if not prior:
            continue
        avg_body = sum(abs(c.close - c.open) for c in prior) / len(prior)
        if avg_body <= 0 or body < 1.5 * avg_body:
            continue
        retest_bars = candles[idx + 1 : n - 1]
        if len(retest_bars) < 2:
            continue
        impulse_high = bar.high
        pullback_low = min(c.low for c in retest_bars)
        if impulse_high <= 0:
            continue
        pullback_pct = (impulse_high - pullback_low) / impulse_high
        disp_midpoint = (bar.open + bar.close) / 2.0
        support_ref = max(disp_midpoint, ema9[idx])
        if 0.10 <= pullback_pct <= 0.30 and pullback_low <= support_ref * 1.03:
            return True
    return False


def evaluate_scalper_entry(
    candles: list[Candle],
    *,
    timeframe: str = "5m",
    time_in_slot_minutes: float = 0.0,
    buys_5m: int = 0,
    sells_5m: int = 0,
    buys_1h: int = 0,
    config: Optional[AgentConfig] = None,
) -> ScalperSignal:
    """Evaluate all 4 deterministic scalper gates and return a typed ScalperSignal."""
    cfg = config or AgentConfig()
    enabled = cfg.enabled_chart_strategies()
    is_1m = timeframe.startswith("1m")

    closes = [c.close for c in candles]
    rsi_5m = compute_wilder_rsi(closes, 14) if closes else None

    dist_from_1h_high: Optional[float] = None
    if candles and candles[-1].close > 0:
        high_window = candles[-60:] if is_1m else candles[-12:]
        high_1h = max(c.high for c in high_window)
        if high_1h > 0:
            dist_from_1h_high = round(max(0.0, (high_1h - candles[-1].close) / high_1h), 4)

    bt = evaluate_breakout_ignition(
        candles,
        timeframe=timeframe,
        buys_5m=buys_5m,
        sells_5m=sells_5m,
        buys_1h=buys_1h,
        config=cfg,
    )

    # Gate 1: Mandatory Soak
    if time_in_slot_minutes < cfg.MIN_WATCHLIST_SOAK_MINUTES:
        return ScalperSignal(
            eligible=False,
            setup_type="NONE",
            rsi_5m=rsi_5m,
            dist_from_1h_high_pct=dist_from_1h_high,
            reason=f"SOAKING ({time_in_slot_minutes:.1f}/{cfg.MIN_WATCHLIST_SOAK_MINUTES:.1f}m)",
            breakout_telemetry=bt,
        )

    # Gate 4 pre-check: minimum 5m transaction count
    total_5m = buys_5m + sells_5m
    buy_ratio_5m = (buys_5m / total_5m) if total_5m > 0 else 0.0
    if total_5m < cfg.SCALPER_MIN_TXNS_5M:
        return ScalperSignal(
            eligible=False,
            setup_type="NONE",
            rsi_5m=rsi_5m,
            dist_from_1h_high_pct=dist_from_1h_high,
            reason=f"LOW_5M_TXNS ({total_5m} < {cfg.SCALPER_MIN_TXNS_5M})",
            breakout_telemetry=bt,
        )

    # Gate 3: Market-Physics Setup Priority
    setup_type = "NONE"
    if not is_1m:
        if "SWEEP_RECLAIM" in enabled and _detect_sweep_reclaim(candles):
            setup_type = "SWEEP_RECLAIM"
        elif "DISPLACEMENT_RETEST" in enabled and _detect_displacement_retest(candles, rsi_5m):
            setup_type = "DISPLACEMENT_RETEST"

    if setup_type == "NONE" and "BREAKOUT_IGNITION" in enabled and bt is not None and bt.detected:
        setup_type = "BREAKOUT_IGNITION"

    if setup_type == "NONE":
        return ScalperSignal(
            eligible=False,
            setup_type="NONE",
            rsi_5m=rsi_5m,
            dist_from_1h_high_pct=dist_from_1h_high,
            reason="NO_SETUP",
            breakout_telemetry=bt,
        )

    # Gate 2: Anti-Chase & RSI Cooling
    if setup_type == "BREAKOUT_IGNITION":
        if rsi_5m is not None and rsi_5m > 78.0:
            return ScalperSignal(
                eligible=False,
                setup_type=setup_type,
                rsi_5m=rsi_5m,
                dist_from_1h_high_pct=dist_from_1h_high,
                reason=f"RSI_OVERBOUGHT ({rsi_5m:.1f} > 78)",
                breakout_telemetry=bt,
            )
    else:
        if rsi_5m is not None and rsi_5m > cfg.SCALPER_MAX_RSI_5M:
            return ScalperSignal(
                eligible=False,
                setup_type=setup_type,
                rsi_5m=rsi_5m,
                dist_from_1h_high_pct=dist_from_1h_high,
                reason=f"RSI_OVERBOUGHT ({rsi_5m:.1f} > {cfg.SCALPER_MAX_RSI_5M})",
                breakout_telemetry=bt,
            )
        if dist_from_1h_high is not None and dist_from_1h_high < cfg.ANTI_CHASE_HIGH_BUFFER_PCT:
            return ScalperSignal(
                eligible=False,
                setup_type=setup_type,
                rsi_5m=rsi_5m,
                dist_from_1h_high_pct=dist_from_1h_high,
                reason=f"TOO_CLOSE_TO_1H_HIGH ({dist_from_1h_high*100:.1f}%)",
                breakout_telemetry=bt,
            )
        if buy_ratio_5m < cfg.SCALPER_MIN_BUY_RATIO_5M:
            return ScalperSignal(
                eligible=False,
                setup_type=setup_type,
                rsi_5m=rsi_5m,
                dist_from_1h_high_pct=dist_from_1h_high,
                reason=f"LOW_BUY_RATIO ({buy_ratio_5m:.0%})",
                breakout_telemetry=bt,
            )

    return ScalperSignal(
        eligible=True,
        setup_type=setup_type,
        rsi_5m=rsi_5m,
        dist_from_1h_high_pct=dist_from_1h_high,
        reason=f"ELIGIBLE:{setup_type}",
        breakout_telemetry=bt,
    )
