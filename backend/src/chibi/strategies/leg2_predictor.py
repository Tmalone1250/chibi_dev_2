"""Pure-Python deterministic Leg 2 Predictor (0-100)."""

from __future__ import annotations

from chibi.domain.models import Leg2Score


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def compute_leg2_score(
    *,
    buys_5m: int,
    sells_5m: int,
    vol_5m_usd: float,
    vol_1h_usd: float,
    price_change_5m_pct: float,
    price_change_1h_pct: float,
    market_cap_usd: float,
    liquidity_usd: float,
    entry_liquidity_usd: float = 0.0,
    tracked_peak_mc: float = 0.0,
    tracked_low_mc: float = 0.0,
) -> Leg2Score:
    # 1. Buy Absorption (0-30 pts)
    txns_5m = buys_5m + sells_5m
    if txns_5m >= 15:
        buy_ratio = buys_5m / txns_5m
        buy_pts = 30.0 * _clamp((buy_ratio - 0.50) / 0.12, 0.0, 1.0)
    else:
        buy_pts = 0.0

    # 2. Volume Acceleration (0-25 pts)
    if vol_5m_usd > 0:
        vol_accel = (vol_5m_usd * 12.0) / max(vol_1h_usd, 1.0)
        vol_pts = 25.0 * _clamp(vol_accel / 1.3, 0.0, 1.0)
    else:
        vol_pts = 0.0

    # 3. Bounce Structure (0-25 pts)
    if price_change_1h_pct >= 15.0 and 2.0 <= price_change_5m_pct <= 25.0:
        bounce_pts = 25.0
    elif price_change_5m_pct <= 0.0:
        bounce_pts = 0.0
    else:
        h1_pts = 12.5 * _clamp(price_change_1h_pct / 15.0, 0.0, 1.0)
        if 2.0 <= price_change_5m_pct <= 25.0:
            m5_pts = 12.5
        elif price_change_5m_pct < 2.0:
            m5_pts = 12.5 * _clamp(price_change_5m_pct / 2.0, 0.0, 1.0)
        else:
            m5_pts = 12.5 * _clamp(1.0 - (price_change_5m_pct - 25.0) / 25.0, 0.0, 1.0)
        curl_bonus = (
            2.5
            if (tracked_peak_mc > tracked_low_mc > 0 and market_cap_usd > tracked_low_mc * 1.02)
            else 0.0
        )
        bounce_pts = min(25.0, h1_pts + m5_pts + curl_bonus)

    # 4. Liquidity Depth & Stability (0-20 pts)
    depth_pts = 10.0 * _clamp((liquidity_usd / max(market_cap_usd, 1.0)) / 0.10, 0.0, 1.0)
    if entry_liquidity_usd > 0:
        liq_drop_pct = max(0.0, (entry_liquidity_usd - liquidity_usd) / entry_liquidity_usd)
    else:
        liq_drop_pct = 0.0
    if liq_drop_pct <= 0.05:
        stab_pts = 10.0
    else:
        stab_pts = 10.0 * _clamp(1.0 - (liq_drop_pct - 0.05) / 0.10, 0.0, 1.0)
    liq_pts = depth_pts + stab_pts

    total = round(buy_pts + vol_pts + bounce_pts + liq_pts, 2)
    return Leg2Score(
        score=total,
        buy_absorption_pts=round(buy_pts, 2),
        volume_accel_pts=round(vol_pts, 2),
        bounce_structure_pts=round(bounce_pts, 2),
        liquidity_pts=round(liq_pts, 2),
    )
