"""Bounded in-memory pool-bound market trajectory store & descriptive market-state classifier."""

from __future__ import annotations

import math
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

MAX_SNAPSHOT_MINTS = 250


def _horizon_pct(
    series: list[tuple[float, float]],
    *,
    now_ts: float,
    horizon_seconds: float,
    tolerance_seconds: float,
) -> Optional[float]:
    """Return % price change over `horizon_seconds` from real timestamped points without fabricating data."""
    if len(series) < 2:
        return None
    latest_ts, latest_px = series[-1]
    if latest_px <= 0 or (now_ts - latest_ts) > 180.0:
        return None
    target_ts = latest_ts - horizon_seconds
    best_px: Optional[float] = None
    best_dist = float("inf")
    for ts, px in series[:-1]:
        if px <= 0:
            continue
        dist = abs(ts - target_ts)
        if dist <= tolerance_seconds and dist < best_dist:
            best_dist = dist
            best_px = px
    if best_px is None or best_px <= 0:
        return None
    return round(((latest_px - best_px) / best_px) * 100.0, 2)


def classify_market_state(features: dict[str, Any]) -> str:
    """Classify descriptive market state for intelligence context (never a mandatory entry gate)."""
    snap_count = int(features.get("snapshot_count") or 0)
    has_candles = bool(features.get("has_genuine_candles"))
    has_tx = bool(features.get("has_tx_events"))
    if snap_count < 2 and not has_candles:
        return "INSUFFICIENT_EVIDENCE"

    p5 = features.get("price_change_5m_pct")
    p1 = features.get("price_change_1m_pct")
    p15 = features.get("price_change_15m_pct")
    vol_chg = features.get("sampled_vol_1h_change_pct")
    imbal = features.get("buy_sell_imbalance")
    lg_sell_cnt = int(features.get("large_sell_count") or 0)
    dist_hi = features.get("dist_from_recent_high_pct")
    pb_cnt = int(features.get("pullback_count") or 0)
    recov = features.get("recovery_from_low_pct")

    # Distribution: heavy sell imbalance or large sells while off highs / fading
    if has_tx and imbal is not None and imbal <= -0.25 and (lg_sell_cnt >= 2 or (p5 is not None and p5 < 0)):
        return "DISTRIBUTION"
    if p5 is not None and p5 <= -15.0 and (imbal is None or imbal < 0.0):
        return "DISTRIBUTION"

    # Overextended: extreme short-term vertical move right at highs with minimal pullback
    if p5 is not None and p5 >= 40.0 and (dist_hi is None or dist_hi >= -2.0):
        return "OVEREXTENDED"
    if p15 is not None and p15 >= 90.0 and (dist_hi is None or dist_hi >= -2.5):
        return "OVEREXTENDED"

    # Continuation: constructive pullback + recovery or sustained multi-minute advance with healthy flow
    if pb_cnt >= 1 and recov is not None and recov >= 4.0 and (p5 is None or p5 >= 3.0) and (imbal is None or imbal > 0.05):
        return "CONTINUATION"
    if p15 is not None and 12.0 <= p15 < 90.0 and (p5 is not None and 3.0 <= p5 < 40.0) and (imbal is None or imbal > 0.05):
        return "CONTINUATION"

    # Early expansion: volume picking up + positive short-horizon price progression without overextension
    vol_rising = (vol_chg is not None and vol_chg >= 20.0) or (features.get("vol_accel_x") or 0.0) >= 1.5
    px_rising = (p1 is not None and p1 >= 2.0) or (p5 is not None and 4.0 <= p5 < 35.0)
    if vol_rising and px_rising and (imbal is None or imbal >= 0.0):
        return "EARLY_EXPANSION"

    # Emerging: modest initial activity or participation uptick
    if (p5 is not None and p5 > 0.5) or (vol_chg is not None and vol_chg >= 10.0) or (has_tx and (imbal or 0.0) > 0.10):
        return "EMERGING"

    return "DORMANT"


class MarketSnapshotStore:
    """Stores bounded rolling pool-specific observations, Birdeye tx/holder enrichment, and 1m candle summaries."""

    def __init__(self, *, max_points_per_mint: int = 45, max_mints: int = MAX_SNAPSHOT_MINTS) -> None:
        self._max_points = max(2, int(max_points_per_mint))
        self._max_mints = max(10, int(max_mints))
        self._series: dict[tuple[str, str], deque[dict[str, Any]]] = {}
        self._trades: dict[tuple[str, str], dict[str, Any]] = {}
        self._holders: dict[str, dict[str, Any]] = {}
        self._ohlcv_1m: dict[tuple[str, str], dict[str, Any]] = {}

    def record(
        self,
        mint: str,
        *,
        pair_address: str,
        market_data_source: str = "dexscreener_pinned_pair",
        price_usd: float,
        market_cap_usd: float,
        liquidity_usd: float,
        volume_1h_usd: float,
        volume_5m_usd: float,
        buys_5m: int,
        sells_5m: int,
        ts: Optional[float] = None,
    ) -> None:
        if not mint or not pair_address or market_cap_usd <= 0 or liquidity_usd <= 0:
            return
        now = time.time() if ts is None else ts
        key = (mint, pair_address)
        buf = self._series.get(key)
        if buf is not None and buf and buf[-1].get("source") != market_data_source:
            buf = None
        if buf is None:
            if len(self._series) >= self._max_mints:
                oldest_key = min(
                    self._series.keys(),
                    key=lambda k: float(self._series[k][-1]["ts"]) if self._series[k] else 0.0,
                )
                self._series.pop(oldest_key, None)
                self._trades.pop(oldest_key, None)
                self._ohlcv_1m.pop(oldest_key, None)
            buf = deque(maxlen=self._max_points)
            self._series[key] = buf
        # Avoid duplicate samples within 5s
        if buf and (now - float(buf[-1]["ts"])) < 5.0:
            return
        total_5m = buys_5m + sells_5m
        buf.append(
            {
                "ts": now,
                "source": market_data_source,
                "price_usd": price_usd,
                "mc_usd": market_cap_usd,
                "liq_usd": liquidity_usd,
                "vol_1h_usd": volume_1h_usd,
                "vol_5m_usd": volume_5m_usd,
                "buy_ratio_5m": (buys_5m / total_5m) if total_5m > 0 else None,
            }
        )

    def record_birdeye_trades(
        self,
        mint: str,
        *,
        pair_address: str,
        trade_summary: dict[str, Any],
    ) -> None:
        if mint and pair_address and isinstance(trade_summary, dict):
            self._trades[(mint, pair_address)] = dict(trade_summary)

    def record_birdeye_holders(
        self,
        mint: str,
        *,
        holder_summary: dict[str, Any],
    ) -> None:
        if mint and isinstance(holder_summary, dict):
            self._holders[mint] = dict(holder_summary)

    def record_ohlcv_summary(
        self,
        mint: str,
        *,
        pair_address: str,
        candles_1m: list[Any],
        now_ts: Optional[float] = None,
    ) -> None:
        if not mint or not pair_address or not candles_1m:
            return
        now = time.time() if now_ts is None else now_ts
        pts = [(float(getattr(c, "timestamp", getattr(c, "ts", 0.0))), float(c.close)) for c in candles_1m if getattr(c, "close", 0) > 0]
        if not pts:
            return
        self._ohlcv_1m[(mint, pair_address)] = {
            "points": pts,
            "candle_count": len(pts),
            "fetched_at": now,
            "source": "birdeye_ohlcv_1m",
        }

    @staticmethod
    def _iso(ts: float) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    def summarize(
        self,
        mint: str,
        *,
        pair_address: str,
        pool_age_seconds: Optional[float] = None,
        trade_size_sol: float = 0.1,
        sol_price_usd: Optional[float] = None,
        paper_tx_fee_sol: float = 0.001,
        now_ts: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Summarize pool-specific market trajectory, tx flow, structure, friction, and descriptive state."""
        key = (mint, pair_address)
        buf = self._series.get(key)
        ohlcv_rec = self._ohlcv_1m.get(key)
        trade_rec = self._trades.get(key)
        holder_rec = self._holders.get(mint)

        if (not buf or len(buf) < 2) and not ohlcv_rec:
            return None

        now = time.time() if now_ts is None else now_ts
        has_samples = bool(buf and len(buf) >= 2)
        sample_pts: list[tuple[float, float]] = [(float(p["ts"]), float(p["price_usd"])) for p in buf] if buf else []
        candle_pts: list[tuple[float, float]] = list(ohlcv_rec["points"]) if ohlcv_rec else []

        if has_samples and buf is not None:
            first = buf[0]
            last = buf[-1]
            span_sec = round(max(0.0, float(last["ts"]) - float(first["ts"])), 1)
            age = round(max(0.0, now - float(last["ts"])), 1)
            mc0, mc1 = float(first["mc_usd"]), float(last["mc_usd"])
            liq0, liq1 = float(first["liq_usd"]), float(last["liq_usd"])
            vol0, vol1 = float(first["vol_1h_usd"]), float(last["vol_1h_usd"])
            p0, p1 = float(first["price_usd"]), float(last["price_usd"])
            vol5_1 = float(last["vol_5m_usd"])
            vol_accel_x = round((vol5_1 * 12.0) / max(vol1, 1.0), 2)

            mc_chg = round(((mc1 - mc0) / mc0) * 100.0, 2) if mc0 > 0 else None
            liq_chg = round(((liq1 - liq0) / liq0) * 100.0, 2) if liq0 > 0 else None
            vol_chg = round(((vol1 - vol0) / vol0) * 100.0, 2) if vol0 > 0 else None
            px_chg = round(((p1 - p0) / p0) * 100.0, 2) if p0 > 0 else None

            expected_amm_liq = round((math.sqrt(mc1 / mc0) - 1.0) * 100.0, 2) if (mc0 > 0 and mc1 > 0) else None
            excess_liq = round(liq_chg - expected_amm_liq, 2) if (liq_chg is not None and expected_amm_liq is not None) else None

            peak_px = 0.0
            low_px = float("inf")
            pb_count = 0
            in_pb = False
            max_pb = 0.0
            for _, px in sample_pts:
                if px > peak_px:
                    peak_px = px
                    in_pb = False
                if px < low_px:
                    low_px = px
                if peak_px > 0:
                    dd = ((px / peak_px) - 1.0) * 100.0
                    max_pb = min(max_pb, dd)
                    if dd <= -4.0 and not in_pb:
                        pb_count += 1
                        in_pb = True
            dist_hi = round(((p1 / peak_px) - 1.0) * 100.0, 2) if peak_px > 0 else None
            dist_lo = round(((p1 / low_px) - 1.0) * 100.0, 2) if (low_px > 0 and math.isfinite(low_px)) else None
            recov = dist_lo
        else:
            first = last = None
            span_sec = round(max(0.0, candle_pts[-1][0] - candle_pts[0][0]), 1) if len(candle_pts) >= 2 else 0.0
            age = round(max(0.0, now - float(ohlcv_rec["fetched_at"])), 1) if ohlcv_rec else 0.0
            liq1 = 0.0
            vol_accel_x = None
            mc_chg = liq_chg = vol_chg = px_chg = expected_amm_liq = excess_liq = None
            pb_count = 0
            max_pb = 0.0
            dist_hi = dist_lo = recov = None

        p15s = _horizon_pct(sample_pts, now_ts=now, horizon_seconds=15.0, tolerance_seconds=12.0)
        p30s = _horizon_pct(sample_pts, now_ts=now, horizon_seconds=30.0, tolerance_seconds=20.0)
        c_or_s = candle_pts if (ohlcv_rec and (now - float(ohlcv_rec["fetched_at"])) <= 120.0) else sample_pts
        p1m = _horizon_pct(c_or_s, now_ts=now, horizon_seconds=60.0, tolerance_seconds=45.0)
        p3m = _horizon_pct(c_or_s, now_ts=now, horizon_seconds=180.0, tolerance_seconds=75.0)
        p5m = _horizon_pct(c_or_s, now_ts=now, horizon_seconds=300.0, tolerance_seconds=120.0)
        p15m = _horizon_pct(c_or_s, now_ts=now, horizon_seconds=900.0, tolerance_seconds=240.0)

        accel_1m_vs_5m = None
        if p1m is not None and p5m is not None:
            accel_1m_vs_5m = round(p1m - (p5m / 5.0), 2)

        est_impact_pct: Optional[float] = None
        est_friction_pct: Optional[float] = None
        if liq1 > 0 and trade_size_sol > 0:
            order_usd = trade_size_sol * (sol_price_usd if sol_price_usd and sol_price_usd > 0 else 150.0)
            est_impact_pct = round((order_usd / max(liq1 * 0.5, 1.0)) * 100.0, 2)
            fee_pct = ((2.0 * paper_tx_fee_sol) / trade_size_sol) * 100.0
            est_friction_pct = round(est_impact_pct + fee_pct, 2)

        tx_fresh = bool(trade_rec and (now - float(trade_rec.get("fetched_at") or 0.0)) <= 90.0)
        sources: list[str] = []
        if has_samples and last is not None:
            sources.append(str(last.get("source") or "dexscreener_pinned_pair"))
        if ohlcv_rec:
            sources.append(str(ohlcv_rec.get("source") or "birdeye_ohlcv_1m"))
        if tx_fresh:
            sources.append("birdeye_txs_pair")
        if holder_rec:
            sources.append("birdeye_token_holder")

        out: dict[str, Any] = {
            "source_type": "sampled_market_observations",
            "market_data_source": last.get("source") if last is not None else "birdeye_ohlcv_1m",
            "pair_address": pair_address,
            "is_ohlcv_candles": False,
            "has_genuine_candles": bool(ohlcv_rec),
            "has_sampled_observations": has_samples,
            "has_tx_events": tx_fresh,
            "data_sources": sources,
            "snapshot_count": len(buf) if buf else 0,
            "candle_count_1m": int(ohlcv_rec["candle_count"]) if ohlcv_rec else 0,
            "first_observed_at": self._iso(float(first["ts"])) if first else self._iso(candle_pts[0][0]),
            "last_observed_at": self._iso(float(last["ts"])) if last else self._iso(candle_pts[-1][0]),
            "latest_sample_age_seconds": age,
            "coverage_status": "sufficient" if age <= 180.0 else "stale_samples",
            "window_seconds": span_sec,
            "observation_duration_seconds": span_sec,
            "pool_age_seconds": round(pool_age_seconds, 1) if pool_age_seconds is not None else None,
            "price_change_15s_pct": p15s,
            "price_change_30s_pct": p30s,
            "price_change_1m_pct": p1m,
            "price_change_3m_pct": p3m,
            "price_change_5m_pct": p5m,
            "price_change_15m_pct": p15m,
            "price_accel_1m_vs_5m": accel_1m_vs_5m,
            "vol_accel_x": vol_accel_x,
            "sampled_mc_change_pct": mc_chg,
            "sampled_liq_change_pct": liq_chg,
            "expected_amm_liq_change_pct": expected_amm_liq,
            "excess_liq_change_pct": excess_liq,
            "sampled_vol_1h_change_pct": vol_chg,
            "sampled_price_change_pct": px_chg,
            "pullback_count": pb_count,
            "max_pullback_pct": round(max_pb, 2),
            "dist_from_recent_high_pct": dist_hi,
            "dist_from_recent_low_pct": dist_lo,
            "recovery_from_low_pct": recov,
            "estimated_impact_pct": est_impact_pct,
            "estimated_friction_pct": est_friction_pct,
            "buy_volume_usd": trade_rec.get("buy_volume_usd") if tx_fresh and trade_rec else None,
            "sell_volume_usd": trade_rec.get("sell_volume_usd") if tx_fresh and trade_rec else None,
            "net_flow_usd": trade_rec.get("net_flow_usd") if tx_fresh and trade_rec else None,
            "buy_sell_imbalance": trade_rec.get("buy_sell_imbalance") if tx_fresh and trade_rec else None,
            "distinct_buyers": trade_rec.get("distinct_buyers") if tx_fresh and trade_rec else None,
            "distinct_sellers": trade_rec.get("distinct_sellers") if tx_fresh and trade_rec else None,
            "avg_tx_size_usd": trade_rec.get("avg_tx_size_usd") if tx_fresh and trade_rec else None,
            "avg_tx_size_change_pct": trade_rec.get("avg_tx_size_change_pct") if tx_fresh and trade_rec else None,
            "large_sell_count": trade_rec.get("large_sell_count") if tx_fresh and trade_rec else None,
            "large_sell_usd": trade_rec.get("large_sell_usd") if tx_fresh and trade_rec else None,
            "top10_holder_pct": holder_rec.get("top10_holder_pct") if holder_rec else None,
            "top1_holder_pct": holder_rec.get("top1_holder_pct") if holder_rec else None,
        }
        out["market_state"] = classify_market_state(out)
        return out
