"""GeckoTerminal trending/new pools and shared rate-limited OHLCV client with strict provenance."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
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
    """Provider-wide rate-limited client for GeckoTerminal pools, OHLCV, and background enrichment."""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._lock: Optional[asyncio.Lock] = None
        self._lock_loop_id: Optional[int] = None
        self._last_request_ts: float = 0.0
        self._request_timestamps: deque[float] = deque()
        self._backoff_until: float = 0.0
        self._consecutive_429: int = 0

        # Provider telemetry counters
        self._total_requests: int = 0
        self._successful_requests: int = 0
        self._http_429_count: int = 0
        self._cache_hits: int = 0
        self._last_ok_at: Optional[float] = None

        self._trending_cache: dict[str, Any] = {"mints": [], "fetched_at": 0.0, "backoff_until": 0.0}
        self._new_pools_cache: dict[str, Any] = {"mints": [], "fetched_at": 0.0, "backoff_until": 0.0}
        self._ohlcv_cache: dict[str, dict[str, Any]] = {}
        self._breakout_cache: dict[str, dict[str, Any]] = {}

        # Bounded priority enrichment queue: key -> {"pair_address", "aggregate", "limit", "priority", "enqueued_at"}
        self._enrichment_queue: dict[str, dict[str, Any]] = {}

    def _get_lock(self) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        if self._lock is None or self._lock_loop_id != loop_id:
            self._lock = asyncio.Lock()
            self._lock_loop_id = loop_id
        return self._lock

    def _prune_window(self, now: float) -> None:
        window = max(1.0, float(self._config.GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS))
        cutoff = now - window
        while self._request_timestamps and self._request_timestamps[0] <= cutoff:
            self._request_timestamps.popleft()

    def _compute_429_backoff(self, resp: httpx.Response, now: float) -> float:
        retry_after_raw = resp.headers.get("Retry-After")
        if retry_after_raw:
            try:
                ra = float(retry_after_raw.strip())
                if ra > 0:
                    return min(300.0, ra + random.uniform(0.25, 1.5))
            except ValueError:
                pass
        base = min(180.0, 30.0 * (2 ** max(0, self._consecutive_429 - 1)))
        jitter = random.uniform(0.5, 4.0)
        return base + jitter

    async def _acquire_budget_slot(
        self,
        *,
        wait_for_budget: bool,
        now_ts: Optional[float] = None,
    ) -> bool:
        """Acquire a shared provider-wide rate-limit slot under self._lock.

        Never allows simultaneous callers to exceed GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS
        per rolling GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS window.
        """
        async with self._get_lock():
            now = time.time() if now_ts is None else now_ts
            if now < self._backoff_until:
                return False

            max_req = max(1, int(self._config.GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS))
            window = max(1.0, float(self._config.GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS))
            self._prune_window(now)

            if len(self._request_timestamps) >= max_req:
                if not wait_for_budget or now_ts is not None:
                    return False
                wait_sec = max(0.05, (self._request_timestamps[0] + window) - now)
                await asyncio.sleep(wait_sec)
                now = time.time()
                if now < self._backoff_until:
                    return False
                self._prune_window(now)
                if len(self._request_timestamps) >= max_req:
                    return False

            self._request_timestamps.append(now)
            self._last_request_ts = now
            self._total_requests += 1
            return True

    def _record_429(self, resp: httpx.Response, *, label: str, now_ts: Optional[float] = None) -> float:
        now = time.time() if now_ts is None else now_ts
        self._http_429_count += 1
        self._consecutive_429 += 1
        backoff = self._compute_429_backoff(resp, now)
        self._backoff_until = now + backoff
        logger.warning("[GeckoTerminal] HTTP 429 on %s — backing off %.1fs", label, backoff)
        return backoff

    def _record_success(self, *, now_ts: Optional[float] = None) -> float:
        now = time.time() if now_ts is None else now_ts
        self._successful_requests += 1
        self._consecutive_429 = 0
        self._backoff_until = 0.0
        self._last_ok_at = now
        return now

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
            self._cache_hits += 1
            return list(cache["mints"])
        if now < self._backoff_until or now < float(cache["backoff_until"]):
            return list(cache["mints"])

        if not await self._acquire_budget_slot(wait_for_budget=False):
            return list(cache["mints"])

        url = f"{self._config.GECKOTERMINAL_BASE_URL.rstrip('/')}{endpoint}"
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 429:
                self._record_429(resp, label=label)
                cache["backoff_until"] = self._backoff_until
                return list(cache["mints"])
            if resp.status_code != 200:
                return list(cache["mints"])
            ok_ts = self._record_success()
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
            cache.update({"mints": mints, "fetched_at": ok_ts, "backoff_until": 0.0})
            return list(mints)
        except Exception as exc:
            logger.debug("GeckoTerminal %s error: %s", label, exc)
            return list(cache["mints"])

    async def fetch_trending_mints(self, client: httpx.AsyncClient) -> list[str]:
        return await self._fetch_pool_mints(
            client,
            endpoint="/networks/solana/trending_pools?include=base_token",
            cache=self._trending_cache,
            label="trending_pools",
        )

    async def fetch_new_pools_mints(self, client: httpx.AsyncClient) -> list[str]:
        return await self._fetch_pool_mints(
            client,
            endpoint="/networks/solana/new_pools?include=base_token",
            cache=self._new_pools_cache,
            label="new_pools",
        )

    def _ohlcv_cache_key(self, pair_address: str, aggregate: int) -> str:
        return f"{pair_address}:{aggregate}m:{aggregate}"

    def get_cached_ohlcv(
        self,
        pair_address: str,
        *,
        aggregate: int = 5,
        now_ts: Optional[float] = None,
    ) -> Optional[OhlcvFetchResult]:
        """Return fresh cached OHLCV without issuing any network request."""
        if not pair_address:
            return None
        now = time.time() if now_ts is None else now_ts
        tf = f"{aggregate}m"
        cached = self._ohlcv_cache.get(self._ohlcv_cache_key(pair_address, aggregate))
        if cached and cached.get("last_ok") and (now - float(cached["fetched_at"])) < self._config.OHLCV_CACHE_SECONDS:
            self._cache_hits += 1
            return OhlcvFetchResult(
                candles=list(cached["candles"]),
                timeframe=tf,
                source="cache_fresh",
                last_status=200,
                last_ok_at=float(cached["fetched_at"]),
            )
        return None

    async def fetch_ohlcv(
        self,
        client: httpx.AsyncClient,
        pair_address: str,
        *,
        aggregate: int = 5,
        limit: int = 30,
        now_ts: Optional[float] = None,
        wait_for_budget: bool = True,
    ) -> OhlcvFetchResult:
        """Fetch OHLCV using shared rolling rate limit, cache, and global 429 backoff."""
        tf = f"{aggregate}m"
        cache_key = self._ohlcv_cache_key(pair_address, aggregate)
        now = time.time() if now_ts is None else now_ts

        prune_timestamped_cache(
            self._ohlcv_cache,
            max_entries=MAX_OHLCV_CACHE_ENTRIES,
            ttl_seconds=max(600.0, self._config.OHLCV_CACHE_SECONDS * 2.0),
            now=now,
        )

        cached = self._ohlcv_cache.get(cache_key)
        if cached and cached.get("last_ok") and (now - float(cached["fetched_at"])) < self._config.OHLCV_CACHE_SECONDS:
            self._cache_hits += 1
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

        acquired = await self._acquire_budget_slot(wait_for_budget=wait_for_budget, now_ts=now_ts)
        if not acquired:
            return OhlcvFetchResult(
                candles=list(cached["candles"]) if cached else [],
                timeframe=tf,
                source="stale_rate_limited" if cached else "unavailable",
                last_status=429 if now < self._backoff_until else 0,
                last_ok_at=float(cached["fetched_at"]) if cached else None,
                error="rate_limit_budget_exhausted" if not self.is_backoff_active(now) else "global_429_backoff",
            )

        url = (
            f"{self._config.GECKOTERMINAL_BASE_URL.rstrip('/')}"
            f"/networks/solana/pools/{pair_address}/ohlcv/minute"
            f"?aggregate={aggregate}&limit={limit}&currency=usd"
        )
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 429:
                self._record_429(resp, label=f"OHLCV {pair_address[:8]} ({tf})", now_ts=now_ts)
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
            ok_ts = self._record_success(now_ts=now_ts)
            candles = parse_gecko_ohlcv_payload(resp.json())
            self._ohlcv_cache[cache_key] = {
                "candles": candles,
                "fetched_at": ok_ts,
                "last_ok": True,
                "aggregate": aggregate,
                "timeframe": tf,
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

    def enqueue_ohlcv_enrichment(
        self,
        pair_address: str,
        *,
        aggregate: int = 5,
        limit: int = 30,
        priority: int = 2,
        now_ts: Optional[float] = None,
    ) -> None:
        """Queue a pool for non-blocking background OHLCV enrichment."""
        if not pair_address:
            return
        now = time.time() if now_ts is None else now_ts
        if self.get_cached_ohlcv(pair_address, aggregate=aggregate, now_ts=now) is not None:
            return
        key = self._ohlcv_cache_key(pair_address, aggregate)
        existing = self._enrichment_queue.get(key)
        if existing is not None:
            existing["priority"] = min(int(existing["priority"]), int(priority))
            return
        max_q = max(1, int(self._config.GECKOTERMINAL_OHLCV_ENRICHMENT_QUEUE_MAX))
        if len(self._enrichment_queue) >= max_q:
            # Evict lowest-priority (highest priority number), oldest item
            worst_key = max(
                self._enrichment_queue.keys(),
                key=lambda k: (self._enrichment_queue[k]["priority"], -self._enrichment_queue[k]["enqueued_at"]),
            )
            if self._enrichment_queue[worst_key]["priority"] <= priority:
                return
            self._enrichment_queue.pop(worst_key, None)
        self._enrichment_queue[key] = {
            "pair_address": pair_address,
            "aggregate": aggregate,
            "limit": limit,
            "priority": int(priority),
            "enqueued_at": now,
        }

    async def process_enrichment_queue(
        self,
        client: httpx.AsyncClient,
        *,
        max_items: Optional[int] = None,
        now_ts: Optional[float] = None,
    ) -> int:
        """Drain up to max_items from the background OHLCV queue without blocking on budget."""
        now = time.time() if now_ts is None else now_ts
        if self.is_backoff_active(now) or not self._enrichment_queue:
            return 0
        limit_n = max_items if max_items is not None else self._config.GECKOTERMINAL_BACKGROUND_ENRICH_PER_TICK
        ordered = sorted(
            self._enrichment_queue.items(),
            key=lambda kv: (kv[1]["priority"], kv[1]["enqueued_at"]),
        )
        processed = 0
        for key, item in ordered[: max(0, int(limit_n))]:
            res = await self.fetch_ohlcv(
                client,
                item["pair_address"],
                aggregate=int(item["aggregate"]),
                limit=int(item["limit"]),
                now_ts=now_ts,
                wait_for_budget=False,
            )
            if res.error in ("rate_limit_budget_exhausted", "global_429_backoff"):
                break
            self._enrichment_queue.pop(key, None)
            processed += 1
        return processed

    def is_backoff_active(self, now_ts: Optional[float] = None) -> bool:
        now = time.time() if now_ts is None else now_ts
        return now < self._backoff_until

    def get_telemetry_snapshot(self, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        self._prune_window(now)
        backoff_rem = max(0.0, self._backoff_until - now) if self._backoff_until > now else 0.0
        latest_age = round(max(0.0, now - self._last_ok_at), 1) if self._last_ok_at is not None else None
        return {
            "requests_last_60s": len(self._request_timestamps),
            "rate_limit_budget_max": int(self._config.GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS),
            "rate_limit_window_seconds": float(self._config.GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS),
            "total_requests": self._total_requests,
            "successful_requests": self._successful_requests,
            "http_429_count": self._http_429_count,
            "cache_hits": self._cache_hits,
            "active_backoff": backoff_rem > 0.0,
            "backoff_remaining_seconds": round(backoff_rem, 1),
            "enrichment_queue_depth": len(self._enrichment_queue),
            "latest_data_age_seconds": latest_age,
        }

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
