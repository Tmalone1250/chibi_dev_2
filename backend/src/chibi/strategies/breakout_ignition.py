"""5-pillar Breakout Ignition engine (0-100) with Wilder RSI, EMA9/21, VWAP, and 15m HTF."""

from __future__ import annotations

from typing import Optional

from chibi.clients.geckoterminal import Candle
from chibi.config import AgentConfig
from chibi.domain.models import BreakoutTelemetry


def compute_wilder_rsi(closes: list[float], period: int = 14) -> Optional[float]:
    if len(closes) < 2:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    eff_period = min(period, len(deltas))
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:eff_period]) / eff_period
    avg_loss = sum(losses[:eff_period]) / eff_period
    for i in range(eff_period, len(deltas)):
        avg_gain = ((avg_gain * (eff_period - 1)) + gains[i]) / eff_period
        avg_loss = ((avg_loss * (eff_period - 1)) + losses[i]) / eff_period

    if avg_loss <= 1e-12:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    ema = [values[0]]
    for v in values[1:]:
        ema.append((v * k) + (ema[-1] * (1.0 - k)))
    return ema


def compute_vwap(candles: list[Candle], lookback: int = 30) -> float:
    window = candles[-lookback:]
    pv = 0.0
    vol = 0.0
    for c in window:
        typical = (c.high + c.low + c.close) / 3.0
        pv += typical * c.volume
        vol += c.volume
    if vol <= 0:
        return window[-1].close if window else 0.0
    return pv / vol


def _aggregate_15m_candles(candles: list[Candle], bar_seconds: int) -> list[Candle]:
    bucket_sec = 900
    buckets: dict[int, list[Candle]] = {}
    for c in candles:
        b = int(c.timestamp // bucket_sec) * bucket_sec
        buckets.setdefault(b, []).append(c)
    out: list[Candle] = []
    for b_ts in sorted(buckets):
        grp = buckets[b_ts]
        out.append(
            Candle(
                timestamp=float(b_ts),
                open=grp[0].open,
                high=max(x.high for x in grp),
                low=min(x.low for x in grp),
                close=grp[-1].close,
                volume=sum(x.volume for x in grp),
            )
        )
    return out


def evaluate_breakout_ignition(
    candles: list[Candle],
    *,
    timeframe: str = "5m",
    buys_5m: int = 0,
    sells_5m: int = 0,
    buys_1h: int = 0,
    config: Optional[AgentConfig] = None,
) -> Optional[BreakoutTelemetry]:
    """Compute the 5-pillar Breakout Ignition score (0-100) and state classification."""
    cfg = config or AgentConfig()
    is_1m = timeframe.startswith("1m")
    min_bars = 15 if is_1m else 12
    if len(candles) < min_bars:
        return None

    curr = candles[-1]
    closes = [c.close for c in candles]
    price = curr.close
    if price <= 0:
        return None

    passed_gates: list[str] = []
    failed_gates: list[str] = []
    score = 0

    # --- Pillar 1: Coil / Base (20 pts) ---
    coil_bars = candles[-5:-1]
    coil_low = min(c.low for c in coil_bars)
    coil_high = max(c.high for c in coil_bars)
    coil_range_pct = ((coil_high - coil_low) / coil_low) * 100.0 if coil_low > 0 else 999.0
    lows3 = [c.low for c in candles[-4:-1]]
    higher_lows = len(lows3) == 3 and lows3[0] <= lows3[1] <= lows3[2] and lows3[2] > lows3[0]

    if coil_range_pct <= cfg.BREAKOUT_MAX_COIL_RANGE_PCT or higher_lows:
        score += 20
        passed_gates.append("COIL")
    elif coil_range_pct <= cfg.BREAKOUT_MAX_COIL_RANGE_PCT + 4.0:
        score += 10
        failed_gates.append("COIL")
    else:
        failed_gates.append("COIL")

    # --- Pillar 2: Resistance Break & Body Conviction (25 pts) ---
    res_lookback = 30 if is_1m else 6
    prior_bars = candles[-(res_lookback + 1) : -1]
    swing_high = max(c.high for c in prior_bars)
    breakout_close_ok = curr.close > swing_high and curr.close > curr.open
    bar_range = curr.high - curr.low
    body_pos_pct = ((curr.close - curr.low) / bar_range) if bar_range > 0 else 0.0
    res_passed = breakout_close_ok and body_pos_pct >= 0.65

    if res_passed:
        score += 25
        passed_gates.append("RES")
    elif breakout_close_ok:
        score += 12
        failed_gates.append("RES")
    else:
        failed_gates.append("RES")

    # --- Pillar 3: Volume & Flow Spike (25 pts) ---
    prev_vols = [c.volume for c in candles[-6:-1]]
    avg_vol = sum(prev_vols) / len(prev_vols) if prev_vols else 0.0
    vol_ratio = (curr.volume / avg_vol) if avg_vol > 0 else 0.0
    vol_passed = vol_ratio >= cfg.BREAKOUT_MIN_VOL_RATIO

    if vol_passed:
        score += 10
        passed_gates.append("VOL")
    elif vol_ratio >= 1.2:
        score += 5
        failed_gates.append("VOL")
    else:
        failed_gates.append("VOL")

    total_5m = buys_5m + sells_5m
    buy_ratio_5m = (buys_5m / total_5m) if total_5m > 0 else 0.0
    if buy_ratio_5m >= 0.62:
        score += 8
        passed_gates.append("FLOW")
    elif buy_ratio_5m >= 0.55:
        score += 4
        failed_gates.append("FLOW")
    else:
        failed_gates.append("FLOW")

    if buys_1h == 0 and buys_5m >= 15:
        buy_accel = 2.0
    else:
        buy_accel = (buys_5m / (buys_1h / 12.0)) if buys_1h > 0 else 0.0
    if buy_accel >= 1.5:
        score += 7
    elif buy_accel >= 1.2:
        score += 3

    # --- Pillar 4: MA / VWAP / RSI Alignment (15 pts) ---
    ema9_series = compute_ema_series(closes, 9)
    ema21_series = compute_ema_series(closes, 21)
    ema9 = ema9_series[-1]
    ema21 = ema21_series[-1]
    ema_ok = len(ema9_series) >= 2 and ema9 > ema21 and ema9_series[-1] > ema9_series[-2]
    if ema_ok:
        score += 5
        passed_gates.append("EMA")
    else:
        failed_gates.append("EMA")

    vwap = compute_vwap(candles, lookback=30)
    if vwap > 0 and price > vwap:
        score += 5
        passed_gates.append("VWAP")
    else:
        failed_gates.append("VWAP")

    rsi_val = compute_wilder_rsi(closes, 14)
    if rsi_val is not None and rsi_val <= 78.0:
        score += 5
        passed_gates.append("RSI")
    else:
        failed_gates.append("RSI")

    # --- Pillar 5: HTF 15m Context & Anti-Chase Extension (15 pts) ---
    htf_bars = _aggregate_15m_candles(candles, 60 if is_1m else 300)
    htf_ok = False
    if len(htf_bars) >= 2:
        htf_ema21 = compute_ema_series([b.close for b in htf_bars], 21)[-1]
        htf_ok = (price > htf_ema21) or (
            htf_bars[-1].low >= htf_bars[-2].low and htf_bars[-1].close >= htf_bars[-1].open
        )
    elif htf_bars:
        htf_ok = htf_bars[-1].close >= htf_bars[-1].open
    if htf_ok:
        score += 7
        passed_gates.append("HTF")
    else:
        failed_gates.append("HTF")

    ext_ema9_pct = ((price - ema9) / ema9) * 100.0 if ema9 > 0 else 0.0
    ext_vwap_pct = ((price - vwap) / vwap) * 100.0 if vwap > 0 else 0.0
    over_extended = ext_ema9_pct > 12.0 or ext_vwap_pct > 12.0
    if not over_extended:
        score += 8
        passed_gates.append("EXT")
    else:
        failed_gates.append("EXT")

    # --- State Classification ---
    if over_extended:
        state = "EXTENDED"
    elif score >= cfg.BREAKOUT_MIN_SCORE and res_passed and vol_passed:
        state = "IGNITION"
    elif score >= 50:
        state = "COILING"
    else:
        state = "FORMING"

    detected = (
        score >= cfg.BREAKOUT_MIN_SCORE
        and res_passed
        and vol_passed
        and state != "EXTENDED"
        and (rsi_val is None or rsi_val <= 78.0)
    )

    return BreakoutTelemetry(
        score=score,
        state=state,  # type: ignore[arg-type]
        timeframe=timeframe,
        vol_ratio=round(vol_ratio, 2),
        coil_range_pct=round(coil_range_pct, 2),
        ema_ext_pct=round(ext_ema9_pct, 2),
        vwap_ext_pct=round(ext_vwap_pct, 2),
        passed_gates=passed_gates,
        failed_gates=failed_gates,
        detected=detected,
    )
