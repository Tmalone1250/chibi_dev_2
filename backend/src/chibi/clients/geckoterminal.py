"""GeckoTerminal trending pools and paced/cached OHLCV client with strict provenance."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from chibi.config import AgentConfig
from chibi.storage.memory_guard import prune_timestamped_cache

logger = logging.getLogger("chibi.clients.geckoterminal")

MAX_OHLCV_CACHE_ENTRIES = 64
MAX_BREAKOUT_CACHE_ENTRIES = 64
BREAKOUT_CACHE_TTL_SECONDS = 1800.0
ELIGIBLE_OHLCV_SOURCES = frozenset({"network_200", "cache_fresh", "pre_attached_verified"})


@dataclass
class Candle:
    timestamp: float
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class OhlcvFetchResult:
    candles: list[Candle] = field(default_factory=list)
    timeframe: str = "5m"
    source: str = "unavailable"
    last_status: int = 0
    last_ok_at: Optional[float] = None
    error: Optional[str] = None


@dataclass
class BreakoutTelemetryCacheEntry:
    telemetry: dict[str, Any]
    ohlcv_last_ok_at: float
    ohlcv_source: str
    data_age_seconds: float


class GeckoTerminalClient:
    """Stateful paced client for GeckoTerminal trending pools and OHLCV candles."""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._lock: Optional[asyncio.Lock] = None
        self._lock_loop_id: Optional[int] = None
        self._last_request_ts: float = 0.0
        self._backoff_until: float = 0.0
        self._consecutive_429: int = 0
        self._trending_cache: dict[str, Any] = {"mints": [], "fetched_at": 0.0, "backoff_until": 0.0}
        self._new_pools_cache: dict[str, Any] = {"mints": [], "fetched_at": 0.0, "backoff_until": 0.0}
        self._ohlcv_cache: dict[str, dict[str, Any]] = {}
        self._breakout_cache: dict[str, dict[str, Any]] = {}

    def _get_lock(self) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        if self._lock is None or self._lock_loop_id != loop_id:
            self._lock = asyncio.Lock()
            self._lock_loop_id = loop_id
        return self._lock

    async def _fetch_pool_mints(
        self,
        client: httpx.AsyncClient,
        *,
        endpoint: str,
        cache: dict[str, Any],
        label: str,
    ) -> list[str]:
        now = time.time()
        if (now - float(cache["fetched_at"])) < self._config.GECKOTERMINAL_CACHE_SECONDS:
            return list(cache["mints"])
        if now < float(cache["backoff_until"]):
            return list(cache["mints"])

        url = f"{self._config.GECKOTERMINAL_BASE_URL.rstrip('/')}{endpoint}"
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 429:
                cache["backoff_until"] = now + 60.0
                return list(cache["mints"])
            if resp.status_code != 200:
                return list(cache["mints"])
            payload = resp.json()
            mints: list[str] = []
            seen: set[str] = set()
            for item in payload.get("included") or []:
                if not isinstance(item, dict):
                    continue
                addr = str((item.get("attributes") or {}).get("address") or "").strip()
                if addr and addr not in seen:
                    seen.add(addr)
                    mints.append(addr)
            cache.update({"mints": mints, "fetched_at": now, "backoff_until": 0.0})
            return list(mints)
        except Exception as exc:
            logger.debug("GeckoTerminal %s error: %s", label, exc)
            return list(cache["mints"])

    async def fetch_trending_mints(self, client: httpx.AsyncClient) -> list[str]:
        return await self._fetch_pool_mints(
            client,
            endpoint="/networks/solana/trending_pools?include=base_token",
            cache=self._trending_cache,
            label="trending",
        )

    async def fetch_new_pools_mints(self, client: httpx.AsyncClient) -> list[str]:
        return await self._fetch_pool_mints(
            client,
            endpoint="/networks/solana/new_pools?include=base_token",
            cache=self._new_pools_cache,
            label="new_pools",
        )

    async def fetch_ohlcv(
        self,
        client: httpx.AsyncClient,
        pair_address: str,
        *,
        aggregate: int = 5,
        limit: int = 30,
        now_ts: Optional[float] = None,
    ) -> OhlcvFetchResult:
        """Fetch OHLCV with global pacing, 90s cache, and 429 exponential backoff."""
        tf = f"{aggregate}m"
        cache_key = pair_address if aggregate == 5 else f"{pair_address}:{tf}"
        now = time.time() if now_ts is None else now_ts

        prune_timestamped_cache(
            self._ohlcv_cache,
            max_entries=MAX_OHLCV_CACHE_ENTRIES,
            ttl_seconds=max(600.0, self._config.OHLCV_CACHE_SECONDS * 2.0),
            now=now,
        )

        cached = self._ohlcv_cache.get(cache_key)
        if cached and cached.get("last_ok") and (now - float(cached["fetched_at"])) < self._config.OHLCV_CACHE_SECONDS:
            return OhlcvFetchResult(
                candles=list(cached["candles"]),
                timeframe=tf,
                source="cache_fresh",
                last_status=200,
                last_ok_at=float(cached["fetched_at"]),
            )

        if now < self._backoff_until:
            return OhlcvFetchResult(
                candles=list(cached["candles"]) if cached else [],
                timeframe=tf,
                source="stale_backoff" if cached else "unavailable",
                last_status=429,
                last_ok_at=float(cached["fetched_at"]) if cached else None,
                error="global_429_backoff",
            )

        async with self._get_lock():
            now_inner = time.time() if now_ts is None else now_ts
            elapsed = now_inner - self._last_request_ts
            wait_needed = self._config.OHLCV_PACING_DELAY_SECONDS - elapsed
            if self._last_request_ts > 0 and wait_needed > 0 and now_ts is None:
                await asyncio.sleep(wait_needed)

            url = (
                f"{self._config.GECKOTERMINAL_BASE_URL.rstrip('/')}"
                f"/networks/solana/pools/{pair_address}/ohlcv/minute"
                f"?aggregate={aggregate}&limit={limit}&currency=usd"
            )
            self._last_request_ts = time.time() if now_ts is None else now_ts
            try:
                resp = await client.get(url, timeout=10.0)
                if resp.status_code == 429:
                    self._consecutive_429 += 1
                    backoff = min(120.0, 30.0 * (2 ** (self._consecutive_429 - 1)))
                    self._backoff_until = (time.time() if now_ts is None else now_ts) + backoff
                    logger.warning("[GeckoTerminal] HTTP 429 on OHLCV %s (%s) — backing off %.0fs", pair_address[:8], tf, backoff)
                    return OhlcvFetchResult(
                        candles=list(cached["candles"]) if cached else [],
                        timeframe=tf,
                        source="stale_429" if cached else "unavailable",
                        last_status=429,
                        last_ok_at=float(cached["fetched_at"]) if cached else None,
                        error="http_429",
                    )
                if resp.status_code != 200:
                    return OhlcvFetchResult(
                        candles=list(cached["candles"]) if cached else [],
                        timeframe=tf,
                        source="stale_error" if cached else "unavailable",
                        last_status=resp.status_code,
                        last_ok_at=float(cached["fetched_at"]) if cached else None,
                        error=f"http_{resp.status_code}",
                    )
                self._consecutive_429 = 0
                self._backoff_until = 0.0
                candles = parse_gecko_ohlcv_payload(resp.json())
                ok_ts = time.time() if now_ts is None else now_ts
                self._ohlcv_cache[cache_key] = {
                    "candles": candles,
                    "fetched_at": ok_ts,
                    "last_ok": True,
                }
                return OhlcvFetchResult(
                    candles=candles,
                    timeframe=tf,
                    source="network_200",
                    last_status=200,
                    last_ok_at=ok_ts,
                )
            except Exception as exc:
                return OhlcvFetchResult(
                    candles=list(cached["candles"]) if cached else [],
                    timeframe=tf,
                    source="stale_error" if cached else "unavailable",
                    last_status=0,
                    last_ok_at=float(cached["fetched_at"]) if cached else None,
                    error=str(exc),
                )

    def is_backoff_active(self, now_ts: Optional[float] = None) -> bool:
        now = time.time() if now_ts is None else now_ts
        return now < self._backoff_until

    def cache_breakout_telemetry(
        self,
        mint: str,
        telemetry: dict[str, Any],
        *,
        ohlcv_last_ok_at: float,
        ohlcv_source: str,
    ) -> None:
        now = time.time()
        prune_timestamped_cache(
            self._breakout_cache,
            max_entries=MAX_BREAKOUT_CACHE_ENTRIES,
            ttl_seconds=BREAKOUT_CACHE_TTL_SECONDS,
            now=now,
        )
        self._breakout_cache[mint] = {
            "telemetry": telemetry,
            "ohlcv_last_ok_at": ohlcv_last_ok_at,
            "ohlcv_source": ohlcv_source,
            "fetched_at": now,
        }

    def get_cached_breakout_telemetry(
        self, mint: str, *, now_ts: Optional[float] = None
    ) -> Optional[BreakoutTelemetryCacheEntry]:
        entry = self._breakout_cache.get(mint)
        if not entry:
            return None
        now = time.time() if now_ts is None else now_ts
        age = max(0.0, now - float(entry["ohlcv_last_ok_at"]))
        if age > BREAKOUT_CACHE_TTL_SECONDS:
            return None
        return BreakoutTelemetryCacheEntry(
            telemetry=entry["telemetry"],
            ohlcv_last_ok_at=float(entry["ohlcv_last_ok_at"]),
            ohlcv_source=str(entry["ohlcv_source"]),
            data_age_seconds=round(age, 1),
        )


def parse_gecko_ohlcv_payload(payload: dict[str, Any]) -> list[Candle]:
    """Parse GeckoTerminal ohlcv_list into ascending chronological Candle objects."""
    raw_list = (
        ((payload.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        if isinstance(payload, dict)
        else []
    )
    candles: list[Candle] = []
    for row in raw_list:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        try:
            candles.append(
                Candle(
                    timestamp=float(row[0]),
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    volume=float(row[5]),
                )
            )
        except (TypeError, ValueError):
            continue
    candles.sort(key=lambda c: c.timestamp)
    return candles


def normalize_and_filter_candles(
    candles: list[Candle],
    *,
    bar_seconds: int,
    decision_ts: Optional[float] = None,
) -> list[Candle]:
    """Strip unclosed candles (timestamp + bar_seconds > decision_ts) and sort ascending."""
    now = time.time() if decision_ts is None else decision_ts
    closed = [c for c in candles if (c.timestamp + bar_seconds) <= now]
    closed.sort(key=lambda c: c.timestamp)
    return closed


def evaluate_ohlcv_provenance(
    result: OhlcvFetchResult,
    *,
    max_cache_age_seconds: float = 90.0,
    now_ts: Optional[float] = None,
) -> tuple[bool, str]:
    """Fail-closed provenance check for OHLCV data."""
    if result.source not in ELIGIBLE_OHLCV_SOURCES:
        return False, f"ineligible_source:{result.source}"
    if result.last_status != 200:
        return False, f"bad_status:{result.last_status}"
    if result.last_ok_at is None:
        return False, "missing_timestamp"
    now = time.time() if now_ts is None else now_ts
    if result.last_ok_at > (now + 5.0):
        return False, "future_timestamp"
    if (now - result.last_ok_at) > max_cache_age_seconds:
        return False, "stale_ohlcv"
    return True, "ok"
