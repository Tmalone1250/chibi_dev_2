"""Bounded in-memory market snapshot history from existing DexScreener/Jupiter polls."""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Optional

MAX_SNAPSHOT_MINTS = 250


class MarketSnapshotStore:
    """Stores bounded rolling sampled observations per mint (distinct from OHLCV candles)."""

    def __init__(self, *, max_points_per_mint: int = 30, max_mints: int = MAX_SNAPSHOT_MINTS) -> None:
        self._max_points = max(2, int(max_points_per_mint))
        self._max_mints = max(10, int(max_mints))
        self._series: dict[str, deque[dict[str, Any]]] = {}

    def record(
        self,
        mint: str,
        *,
        price_usd: float,
        market_cap_usd: float,
        liquidity_usd: float,
        volume_1h_usd: float,
        volume_5m_usd: float,
        buys_5m: int,
        sells_5m: int,
        ts: Optional[float] = None,
    ) -> None:
        if not mint or market_cap_usd <= 0 or liquidity_usd <= 0:
            return
        now = time.time() if ts is None else ts
        buf = self._series.get(mint)
        if buf is None:
            if len(self._series) >= self._max_mints:
                oldest_mint = min(
                    self._series.keys(),
                    key=lambda m: float(self._series[m][-1]["ts"]) if self._series[m] else 0.0,
                )
                self._series.pop(oldest_mint, None)
            buf = deque(maxlen=self._max_points)
            self._series[mint] = buf
        # Avoid duplicate samples within 5s
        if buf and (now - float(buf[-1]["ts"])) < 5.0:
            return
        total_5m = buys_5m + sells_5m
        buf.append(
            {
                "ts": now,
                "price_usd": price_usd,
                "mc_usd": market_cap_usd,
                "liq_usd": liquidity_usd,
                "vol_1h_usd": volume_1h_usd,
                "vol_5m_usd": volume_5m_usd,
                "buy_ratio_5m": (buys_5m / total_5m) if total_5m > 0 else None,
            }
        )

    def summarize(self, mint: str) -> Optional[dict[str, Any]]:
        """Summarize sampled observation progression without fabricating missing points."""
        buf = self._series.get(mint)
        if not buf or len(buf) < 2:
            return None
        first = buf[0]
        last = buf[-1]
        span_sec = round(max(0.0, float(last["ts"]) - float(first["ts"])), 1)
        mc0 = float(first["mc_usd"])
        liq0 = float(first["liq_usd"])
        vol0 = float(first["vol_1h_usd"])
        p0 = float(first["price_usd"])
        return {
            "source_type": "sampled_dexscreener_observations",
            "is_ohlcv_candles": False,
            "snapshot_count": len(buf),
            "window_seconds": span_sec,
            "sampled_mc_change_pct": round(((float(last["mc_usd"]) - mc0) / mc0) * 100.0, 2) if mc0 > 0 else None,
            "sampled_liq_change_pct": round(((float(last["liq_usd"]) - liq0) / liq0) * 100.0, 2) if liq0 > 0 else None,
            "sampled_vol_1h_change_pct": round(((float(last["vol_1h_usd"]) - vol0) / vol0) * 100.0, 2) if vol0 > 0 else None,
            "sampled_price_change_pct": round(((float(last["price_usd"]) - p0) / p0) * 100.0, 2) if p0 > 0 else None,
        }
