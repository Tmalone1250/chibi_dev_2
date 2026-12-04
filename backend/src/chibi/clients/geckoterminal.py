"""GeckoTerminal trending/new pools and shared rate-limited OHLCV client with strict provenance."""

from __future__ import annotations

import asyncio
import email.utils
import logging
import math
import random
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import timezone
from typing import Any, Optional

import httpx

from chibi.config import TerminalConfig
from chibi.storage.memory_guard import prune_timestamped_cache

logger = logging.getLogger("chibi.clients.geckoterminal")

MAX_OHLCV_CACHE_ENTRIES = 64
MAX_BREAKOUT_CACHE_ENTRIES = 64
BREAKOUT_CACHE_TTL_SECONDS = 1800.0
ENRICHMENT_ITEM_TTL_SECONDS = 600.0
ENRICHMENT_MAX_ATTEMPTS = 3
MIN_CLOSED_5M_CANDLES = 12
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


def parse_retry_after_seconds(raw_value: Optional[str], *, now_epoch: Optional[float] = None) -> Optional[float]:
    """Parse RFC 7231 Retry-After header supporting both delta-seconds and HTTP-date."""
    if not raw_value:
        return None
    val = raw_value.strip()
    if not val:
        return None
    try:
        secs = float(val)
        if math.isfinite(secs) and secs > 0:
            return min(3600.0, secs)
        return None
    except ValueError:
        pass

    try:
        dt = email.utils.parsedate_to_datetime(val)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref_now = now_epoch if (now_epoch is not None and now_epoch > 1e9) else time.time()
        delta = dt.timestamp() - ref_now
        if math.isfinite(delta) and delta > 0:
            return min(3600.0, delta)
    except Exception:
        return None
    return None


def validate_and_parse_gecko_ohlcv(payload: Any) -> tuple[list[Candle], Optional[str]]:
    """Strictly validate and parse GeckoTerminal OHLCV payload.

    Rejects missing structure, empty candle lists, non-finite values, non-positive
    timestamps or prices, negative volume, inconsistent OHLC bounds, and duplicate
    timestamps so malformed or empty responses are never cached as valid history.
    """
    if not isinstance(payload, dict):
        return [], "malformed_payload"
    data = payload.get("data")
    if not isinstance(data, dict):
        return [], "malformed_payload"
    attrs = data.get("attributes")
    if not isinstance(attrs, dict) or "ohlcv_list" not in attrs:
        return [], "missing_ohlcv_list"
    raw_list = attrs.get("ohlcv_list")
    if not isinstance(raw_list, list):
        return [], "malformed_ohlcv_list"
    if len(raw_list) == 0:
        return [], "empty_ohlcv"

    candles: list[Candle] = []
    seen_timestamps: set[float] = set()
    for row in raw_list:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            return [], "malformed_candle_row"
        try:
            ts = float(row[0])
            o = float(row[1])
            h = float(row[2])
            low_v = float(row[3])
            c = float(row[4])
            vol = float(row[5])
        except (TypeError, ValueError):
            return [], "non_numeric_candle"

        if not all(math.isfinite(v) for v in (ts, o, h, low_v, c, vol)):
            return [], "non_finite_candle"
        if ts <= 0:
            return [], "invalid_candle_timestamp"
        if o <= 0 or h <= 0 or low_v <= 0 or c <= 0:
            return [], "non_positive_candle_price"
        if vol < 0:
            return [], "negative_candle_volume"
        if h < max(o, c, low_v) or low_v > min(o, c, h):
            return [], "inconsistent_ohlc_bounds"
        if ts in seen_timestamps:
            return [], "duplicate_candle_timestamp"
        seen_timestamps.add(ts)
        candles.append(Candle(timestamp=ts, open=o, high=h, low=low_v, close=c, volume=vol))

    candles.sort(key=lambda c: c.timestamp)
    return candles, None


def parse_gecko_ohlcv_payload(payload: dict[str, Any]) -> list[Candle]:
    """Compatibility wrapper returning validated ascending Candle objects (or [] on invalid/empty)."""
    candles, err = validate_and_parse_gecko_ohlcv(payload)
    return candles if err is None else []


class GeckoTerminalClient:
    """Provider-wide rate-limited client for GeckoTerminal pools, OHLCV, and background enrichment."""

    def __init__(self, config: TerminalConfig) -> None:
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

        # Bounded priority enrichment queue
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
        parsed_ra = parse_retry_after_seconds(resp.headers.get("Retry-After"), now_epoch=now)
        if parsed_ra is not None:
            # Never shorten a valid provider-requested Retry-After deadline
            return parsed_ra + random.uniform(0.25, 1.25)
        base = min(180.0, 30.0 * (2 ** max(0, self._consecutive_429 - 1)))
        jitter = random.uniform(0.5, 4.0)
        return base + jitter

    async def _acquire_budget_slot(
        self,
        *,
        wait_for_budget: bool,
        now_ts: Optional[float] = None,
    ) -> bool:
        """Acquire a shared provider-wide rate-limit slot without holding the lock across sleep."""
        max_req = max(1, int(self._config.GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS))
        window = max(1.0, float(self._config.GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS))

        while True:
            wait_sec = 0.0
            async with self._get_lock():
                now = time.time() if now_ts is None else now_ts
                if now < self._backoff_until:
                    return False

                self._prune_window(now)
                if len(self._request_timestamps) < max_req:
                    self._request_timestamps.append(now)
                    self._last_request_ts = now
                    self._total_requests += 1
                    return True

                if not wait_for_budget or now_ts is not None:
                    return False

                wait_sec = max(0.05, (self._request_timestamps[0] + window) - now)

            # Release lock before sleeping so wait_for_budget=False callers return promptly
            await asyncio.sleep(wait_sec)

    async def _record_429(self, resp: httpx.Response, *, label: str, now_ts: Optional[float] = None) -> float:
        async with self._get_lock():
            now = time.time() if now_ts is None else now_ts
            self._http_429_count += 1
            self._consecutive_429 += 1
            backoff = self._compute_429_backoff(resp, now)
            # Monotonic deadline: never shorten an already active longer backoff
            self._backoff_until = max(self._backoff_until, now + backoff)
            effective_rem = max(0.0, self._backoff_until - now)
        logger.warning("[GeckoTerminal] HTTP 429 on %s — backing off %.1fs", label, effective_rem)
        return effective_rem

    async def _record_success(self, *, now_ts: Optional[float] = None) -> float:
        async with self._get_lock():
            now = time.time() if now_ts is None else now_ts
            self._successful_requests += 1
            self._last_ok_at = now
            # Only clear consecutive_429 if no concurrent in-flight 429 backoff is currently active!
            if now >= self._backoff_until:
                self._consecutive_429 = 0
                self._backoff_until = 0.0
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
        if self.is_backoff_active(now) or now < float(cache["backoff_until"]):
            return list(cache["mints"])

        if not await self._acquire_budget_slot(wait_for_budget=False):
            return list(cache["mints"])

        url = f"{self._config.GECKOTERMINAL_BASE_URL.rstrip('/')}{endpoint}"
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 429:
                await self._record_429(resp, label=label)
                cache["backoff_until"] = self._backoff_until
                return list(cache["mints"])
            if resp.status_code != 200:
                return list(cache["mints"])
            ok_ts = await self._record_success()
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

    @staticmethod
    def _cache_satisfies_coverage(cached: dict[str, Any], requested_limit: int) -> bool:
        """True if cached entry either fetched at least requested_limit or already holds >= requested_limit bars."""
        req_lim = int(cached.get("requested_limit") or 0)
        candles = cached.get("candles") or []
        return req_lim >= requested_limit or len(candles) >= requested_limit

    def get_cached_ohlcv(
        self,
        pair_address: str,
        *,
        aggregate: int = 5,
        limit: int = 30,
        now_ts: Optional[float] = None,
    ) -> Optional[OhlcvFetchResult]:
        """Return fresh cached OHLCV satisfying requested coverage without issuing any network request."""
        if not pair_address:
            return None
        now = time.time() if now_ts is None else now_ts
        tf = f"{aggregate}m"
        cached = self._ohlcv_cache.get(self._ohlcv_cache_key(pair_address, aggregate))
        if (
            cached
            and cached.get("last_ok")
            and (now - float(cached["fetched_at"])) < self._config.OHLCV_CACHE_SECONDS
        ):
            if not self._cache_satisfies_coverage(cached, limit):
                return None
            self._cache_hits += 1
            all_candles: list[Candle] = list(cached["candles"])
            sliced = all_candles[-limit:] if limit > 0 and len(all_candles) > limit else all_candles
            return OhlcvFetchResult(
                candles=sliced,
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
        """Fetch validated OHLCV using shared rolling rate limit, coverage-aware cache, and monotonic 429 backoff."""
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
        is_fresh_cached = bool(
            cached
            and cached.get("last_ok")
            and (now - float(cached["fetched_at"])) < self._config.OHLCV_CACHE_SECONDS
        )
        if is_fresh_cached and cached is not None and self._cache_satisfies_coverage(cached, limit):
            self._cache_hits += 1
            all_candles = list(cached["candles"])
            sliced = all_candles[-limit:] if limit > 0 and len(all_candles) > limit else all_candles
            return OhlcvFetchResult(
                candles=sliced,
                timeframe=tf,
                source="cache_fresh",
                last_status=200,
                last_ok_at=float(cached["fetched_at"]),
            )

        def _fallback_result(status: int, err: str, default_stale_src: str) -> OhlcvFetchResult:
            if cached and cached.get("candles"):
                if is_fresh_cached and not self._cache_satisfies_coverage(cached, limit):
                    return OhlcvFetchResult(
                        candles=list(cached["candles"]),
                        timeframe=tf,
                        source="insufficient_coverage",
                        last_status=status,
                        last_ok_at=float(cached["fetched_at"]),
                        error=f"insufficient_cached_coverage:{len(cached['candles'])}<{limit} ({err})",
                    )
                return OhlcvFetchResult(
                    candles=list(cached["candles"]),
                    timeframe=tf,
                    source=default_stale_src,
                    last_status=status,
                    last_ok_at=float(cached["fetched_at"]),
                    error=err,
                )
            return OhlcvFetchResult(
                candles=[],
                timeframe=tf,
                source="unavailable",
                last_status=status,
                last_ok_at=None,
                error=err,
            )

        if self.is_backoff_active(now):
            return _fallback_result(429, "global_429_backoff", "stale_backoff")

        acquired = await self._acquire_budget_slot(wait_for_budget=wait_for_budget, now_ts=now_ts)
        if not acquired:
            now_after = time.time() if now_ts is None else now_ts
            if self.is_backoff_active(now_after):
                return _fallback_result(429, "global_429_backoff", "stale_backoff")
            return _fallback_result(0, "rate_limit_budget_exhausted", "stale_rate_limited")

        url = (
            f"{self._config.GECKOTERMINAL_BASE_URL.rstrip('/')}"
            f"/networks/solana/pools/{pair_address}/ohlcv/minute"
            f"?aggregate={aggregate}&limit={limit}&currency=usd"
        )
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 429:
                await self._record_429(resp, label=f"OHLCV {pair_address[:8]} ({tf})", now_ts=now_ts)
                return _fallback_result(429, "http_429", "stale_429")
            if resp.status_code != 200:
                return _fallback_result(resp.status_code, f"http_{resp.status_code}", "stale_error")

            candles, parse_err = validate_and_parse_gecko_ohlcv(resp.json())
            if parse_err is not None or not candles:
                # Never cache empty or malformed OHLCV responses as validated historical context
                return _fallback_result(200, parse_err or "empty_ohlcv", "stale_invalid_payload")

            ok_ts = await self._record_success(now_ts=now_ts)
            # Preserve larger existing fresh candle window if a smaller limit request refreshes early
            if (
                is_fresh_cached
                and cached is not None
                and int(cached.get("requested_limit") or 0) > limit
                and len(cached.get("candles") or []) > len(candles)
            ):
                pass
            else:
                self._ohlcv_cache[cache_key] = {
                    "candles": candles,
                    "fetched_at": ok_ts,
                    "last_ok": True,
                    "aggregate": aggregate,
                    "timeframe": tf,
                    "requested_limit": limit,
                }
            sliced = candles[-limit:] if limit > 0 and len(candles) > limit else candles
            return OhlcvFetchResult(
                candles=sliced,
                timeframe=tf,
                source="network_200",
                last_status=200,
                last_ok_at=ok_ts,
            )
        except Exception as exc:
            return _fallback_result(0, str(exc), "stale_error")

    def enqueue_ohlcv_enrichment(
        self,
        pair_address: str,
        *,
        aggregate: int = 5,
        limit: int = 30,
        priority: int = 2,
        allow_1m_fallback: bool = True,
        now_ts: Optional[float] = None,
    ) -> None:
        """Queue a pool for non-blocking background OHLCV enrichment with bounded retries and expiry."""
        if not pair_address:
            return
        now = time.time() if now_ts is None else now_ts
        if self.get_cached_ohlcv(pair_address, aggregate=aggregate, limit=limit, now_ts=now) is not None:
            return

        # Prune expired items first
        for k in [k for k, v in self._enrichment_queue.items() if now >= float(v["expires_at"])]:
            self._enrichment_queue.pop(k, None)

        key = self._ohlcv_cache_key(pair_address, aggregate)
        existing = self._enrichment_queue.get(key)
        if existing is not None:
            existing["priority"] = min(int(existing["priority"]), int(priority))
            existing["limit"] = max(int(existing["limit"]), int(limit))
            existing["allow_1m_fallback"] = bool(existing["allow_1m_fallback"] or allow_1m_fallback)
            existing["expires_at"] = max(float(existing["expires_at"]), now + ENRICHMENT_ITEM_TTL_SECONDS)
            return

        max_q = max(1, int(self._config.GECKOTERMINAL_OHLCV_ENRICHMENT_QUEUE_MAX))
        if len(self._enrichment_queue) >= max_q:
            worst_key = max(
                self._enrichment_queue.keys(),
                key=lambda k: (self._enrichment_queue[k]["priority"], -self._enrichment_queue[k]["enqueued_at"]),
            )
            if self._enrichment_queue[worst_key]["priority"] <= priority:
                return
            self._enrichment_queue.pop(worst_key, None)

        self._enrichment_queue[key] = {
            "pair_address": pair_address,
            "aggregate": int(aggregate),
            "limit": int(limit),
            "priority": int(priority),
            "allow_1m_fallback": bool(allow_1m_fallback and aggregate == 5),
            "enqueued_at": now,
            "expires_at": now + ENRICHMENT_ITEM_TTL_SECONDS,
            "attempts": 0,
            "next_attempt_at": now,
        }

    async def process_enrichment_queue(
        self,
        client: httpx.AsyncClient,
        *,
        max_items: Optional[int] = None,
        now_ts: Optional[float] = None,
    ) -> int:
        """Drain ready items from the background OHLCV queue with bounded retries and 1m new-pool fallback."""
        now = time.time() if now_ts is None else now_ts
        # Evict expired items
        for k in [k for k, v in list(self._enrichment_queue.items()) if now >= float(v["expires_at"])]:
            self._enrichment_queue.pop(k, None)

        if self.is_backoff_active(now) or not self._enrichment_queue:
            return 0

        limit_n = max_items if max_items is not None else self._config.GECKOTERMINAL_BACKGROUND_ENRICH_PER_TICK
        ready = [
            (k, v)
            for k, v in self._enrichment_queue.items()
            if now >= float(v.get("next_attempt_at") or 0.0)
        ]
        ready.sort(key=lambda kv: (kv[1]["priority"], kv[1]["enqueued_at"]))

        processed = 0
        for key, item in ready:
            if processed >= max(0, int(limit_n)):
                break
            cur_now = time.time() if now_ts is None else now_ts
            if self.is_backoff_active(cur_now):
                break

            res = await self.fetch_ohlcv(
                client,
                item["pair_address"],
                aggregate=int(item["aggregate"]),
                limit=int(item["limit"]),
                now_ts=now_ts,
                wait_for_budget=False,
            )

            if res.error in ("rate_limit_budget_exhausted", "global_429_backoff"):
                # Preserve retryable item without consuming an attempt when rate-limited
                retry_ts = max(cur_now + 5.0, self._backoff_until)
                if key in self._enrichment_queue:
                    self._enrichment_queue[key]["next_attempt_at"] = retry_ts
                break

            if res.source in ("network_200", "cache_fresh"):
                self._enrichment_queue.pop(key, None)
                processed += 1
                # Asynchronous 1-minute enrichment for newly launched pools lacking 12 closed 5m bars
                if int(item["aggregate"]) == 5 and item.get("allow_1m_fallback"):
                    closed5 = normalize_and_filter_candles(res.candles, bar_seconds=300, decision_ts=cur_now)
                    if len(closed5) < MIN_CLOSED_5M_CANDLES:
                        self.enqueue_ohlcv_enrichment(
                            item["pair_address"],
                            aggregate=1,
                            limit=30,
                            priority=int(item["priority"]),
                            allow_1m_fallback=False,
                            now_ts=cur_now,
                        )
                continue

            # Transient provider failure / malformed / empty response: bounded retry with per-item backoff
            attempts = int(item.get("attempts") or 0) + 1
            if attempts >= ENRICHMENT_MAX_ATTEMPTS or cur_now >= float(item["expires_at"]):
                self._enrichment_queue.pop(key, None)
            elif key in self._enrichment_queue:
                self._enrichment_queue[key]["attempts"] = attempts
                backoff_s = min(60.0, 10.0 * (2 ** (attempts - 1)))
                self._enrichment_queue[key]["next_attempt_at"] = cur_now + backoff_s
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
