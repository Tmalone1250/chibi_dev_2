"""Asynchronous Birdeye Solana market-intelligence client with CU accounting, deduplication, and backoff."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.geckoterminal import (
    Candle,
    OhlcvFetchResult,
    parse_retry_after_seconds,
    prune_timestamped_cache,
)
from chibi.config import TerminalConfig

logger = logging.getLogger("chibi.clients.birdeye")

CU_COSTS: dict[str, int] = {
    "new_listing": 25,
    "ohlcv_v3": 25,
    "txs_pair": 10,
    "token_overview": 10,
    "token_holder": 30,
    "credits": 1,
}

MAX_CACHE_ENTRIES = 300
ENRICHMENT_MAX_ATTEMPTS = 3
ENRICHMENT_ITEM_TTL_SECONDS = 600.0


def _current_utc_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def parse_birdeye_ohlcv_v3(payload: Any) -> tuple[list[Candle], Optional[str]]:
    """Validate and parse Birdeye /defi/v3/ohlcv(/pair) response into ascending Candles."""
    if not isinstance(payload, dict):
        return [], "invalid_payload"
    data = payload.get("data")
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return [], "empty_ohlcv"

    parsed: list[Candle] = []
    seen_ts: set[int] = set()
    for row in items:
        if not isinstance(row, dict):
            continue
        ts_raw = row.get("unix_time") if row.get("unix_time") is not None else row.get("unixTime")
        try:
            ts = int(float(ts_raw))
        except (TypeError, ValueError):
            return [], "invalid_timestamp"
        o = _safe_float(row.get("o"), -1.0)
        h = _safe_float(row.get("h"), -1.0)
        lo = _safe_float(row.get("l"), -1.0)
        c = _safe_float(row.get("c"), -1.0)
        v = _safe_float(row.get("v") if row.get("v") is not None else row.get("v_usd"), 0.0)
        if ts <= 0 or min(o, h, lo, c) <= 0.0 or v < 0.0:
            return [], "nonpositive_price_or_ts"
        if h < max(o, c, lo) or lo > min(o, c, h):
            return [], "inconsistent_ohlc_bounds"
        if ts in seen_ts:
            return [], "duplicate_candle_timestamp"
        seen_ts.add(ts)
        parsed.append(Candle(timestamp=float(ts), open=o, high=h, low=lo, close=c, volume=v))
    if not parsed:
        return [], "empty_ohlcv"
    parsed.sort(key=lambda x: x.timestamp)
    return parsed, None


def summarize_birdeye_trades(items: list[dict[str, Any]], *, now_ts: Optional[float] = None) -> dict[str, Any]:
    """Compute real swap flow, distinct wallet participation, and large-sell metrics from Birdeye /defi/txs/pair."""
    now = time.time() if now_ts is None else now_ts
    buys_count = 0
    sells_count = 0
    buy_vol_usd = 0.0
    sell_vol_usd = 0.0
    buyers: set[str] = set()
    sellers: set[str] = set()
    buy_sizes: list[float] = []
    sell_sizes: list[float] = []
    large_sell_count = 0
    large_sell_usd = 0.0
    latest_tx_ts = 0

    for tx in items:
        if not isinstance(tx, dict):
            continue
        side = str(tx.get("side") or tx.get("txType") or "").lower()
        if side not in ("buy", "sell"):
            continue
        owner = str(tx.get("owner") or "").strip()
        ts = int(_safe_float(tx.get("blockUnixTime"), 0.0))
        if ts > latest_tx_ts:
            latest_tx_ts = ts

        usd_val = _safe_float(tx.get("volumeUSD"), 0.0)
        if usd_val <= 0.0:
            # Derive from base/quote uiAmount * nearestPrice if volumeUSD is absent
            base = tx.get("base") or {}
            quote = tx.get("quote") or {}
            b_amt = abs(_safe_float(base.get("uiAmount"), 0.0))
            b_px = _safe_float(base.get("nearestPrice"), 0.0)
            q_amt = abs(_safe_float(quote.get("uiAmount"), 0.0))
            q_px = _safe_float(quote.get("nearestPrice"), 0.0)
            usd_val = max(b_amt * b_px, q_amt * q_px)

        if side == "buy":
            buys_count += 1
            buy_vol_usd += usd_val
            if owner:
                buyers.add(owner)
            if usd_val > 0:
                buy_sizes.append(usd_val)
        else:
            sells_count += 1
            sell_vol_usd += usd_val
            if owner:
                sellers.add(owner)
            if usd_val > 0:
                sell_sizes.append(usd_val)
            if usd_val >= 500.0:
                large_sell_count += 1
                large_sell_usd += usd_val

    total_vol = buy_vol_usd + sell_vol_usd
    total_cnt = buys_count + sells_count
    all_sizes = buy_sizes + sell_sizes
    half = len(all_sizes) // 2
    avg_recent = sum(all_sizes[:half]) / half if half > 0 else (sum(all_sizes) / len(all_sizes) if all_sizes else 0.0)
    avg_older = sum(all_sizes[half:]) / max(1, len(all_sizes) - half) if half > 0 else avg_recent
    avg_size_chg_pct = round(((avg_recent - avg_older) / avg_older) * 100.0, 2) if avg_older > 0 else None

    return {
        "source": "birdeye_txs_pair",
        "tx_count": total_cnt,
        "buys_count": buys_count,
        "sells_count": sells_count,
        "buy_volume_usd": round(buy_vol_usd, 2),
        "sell_volume_usd": round(sell_vol_usd, 2),
        "net_flow_usd": round(buy_vol_usd - sell_vol_usd, 2),
        "buy_sell_imbalance": round((buy_vol_usd - sell_vol_usd) / total_vol, 4) if total_vol > 0 else None,
        "distinct_buyers": len(buyers),
        "distinct_sellers": len(sellers),
        "avg_buy_usd": round(buy_vol_usd / buys_count, 2) if buys_count > 0 else None,
        "avg_sell_usd": round(sell_vol_usd / sells_count, 2) if sells_count > 0 else None,
        "avg_tx_size_usd": round(total_vol / total_cnt, 2) if total_cnt > 0 else None,
        "avg_tx_size_change_pct": avg_size_chg_pct,
        "large_sell_count": large_sell_count,
        "large_sell_usd": round(large_sell_usd, 2),
        "latest_tx_at": datetime.fromtimestamp(latest_tx_ts, tz=timezone.utc).isoformat() if latest_tx_ts > 0 else None,
        "fetched_at": now,
    }


class BirdeyeClient:
    """Async Birdeye Data Services client with CU ceiling, RPS limiter, dedup, caching, and optional WS."""

    def __init__(self, config: TerminalConfig) -> None:
        self._config = config
        self._lock: Optional[asyncio.Lock] = None
        self._lock_loop_id: Optional[int] = None
        self._sem: Optional[asyncio.Semaphore] = None
        self._sem_loop_id: Optional[int] = None

        self._request_timestamps: deque[float] = deque()
        self._inflight: dict[str, asyncio.Task[Any]] = {}

        # Caches
        self._discovery_cache: tuple[float, list[str]] = (0.0, [])
        self._ohlcv_cache: dict[str, dict[str, Any]] = {}
        self._txs_cache: dict[str, dict[str, Any]] = {}
        self._overview_cache: dict[str, dict[str, Any]] = {}
        self._holder_cache: dict[str, dict[str, Any]] = {}

        # Backoff & CU accounting
        self._backoff_until: float = 0.0
        self._consecutive_429: int = 0
        self._http_429_count: int = 0
        self._requests_total: int = 0
        self._successful_requests: int = 0
        self._cache_hits: int = 0
        self._dedup_hits: int = 0
        self._cu_month: str = _current_utc_month()
        self._cu_day: str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._cu_used_month: int = 0
        self._cu_used_day: int = 0
        self._cu_window_events: deque[tuple[float, int]] = deque()
        self._cu_by_endpoint: dict[str, int] = {}
        self._cu_hard_stopped: bool = False
        self._account_usage_total: Optional[int] = None
        self._account_remaining_total: Optional[int] = None
        self._account_end_time: Optional[int] = None
        self._last_credits_sync_at: float = 0.0
        self._last_ok_at: Optional[float] = None
        self._last_error: Optional[str] = None

        # Background enrichment queue
        self._enrichment_queue: dict[str, dict[str, Any]] = {}

        # Optional WebSocket state
        self._ws_connected: bool = False
        self._ws_entitled: Optional[bool] = None
        self._ws_status: str = "disabled"
        self._ws_subscriptions: set[str] = set()
        self._ws_task: Optional[asyncio.Task[None]] = None

    @property
    def is_configured(self) -> bool:
        key = (self._config.BIRDEYE_API_KEY or "").strip()
        return bool(self._config.BIRDEYE_ENABLED and key and key != "your_birdeye_api_key_here")

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-KEY": (self._config.BIRDEYE_API_KEY or "").strip(),
            "x-chain": "solana",
            "Accept": "application/json",
        }

    def _get_lock(self) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        if self._lock is None or self._lock_loop_id != loop_id:
            self._lock = asyncio.Lock()
            self._lock_loop_id = loop_id
        return self._lock

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop_id = id(asyncio.get_running_loop())
        if self._sem is None or self._sem_loop_id != loop_id:
            self._sem = asyncio.Semaphore(max(1, int(self._config.BIRDEYE_MAX_CONCURRENT_REQUESTS)))
            self._sem_loop_id = loop_id
        return self._sem

    def _roll_month_if_needed(self) -> None:
        now_dt = datetime.now(timezone.utc)
        cur = now_dt.strftime("%Y-%m")
        if cur != self._cu_month:
            self._cu_month = cur
            self._cu_used_month = 0
            self._cu_by_endpoint.clear()
            self._cu_hard_stopped = False
        cur_day = now_dt.strftime("%Y-%m-%d")
        if cur_day != self._cu_day:
            self._cu_day = cur_day
            self._cu_used_day = 0

    def _cu_ceiling(self) -> int:
        budget = max(0, int(self._config.BIRDEYE_MONTHLY_CU_BUDGET))
        pct = max(0.1, min(1.0, float(self._config.BIRDEYE_CU_HARD_STOP_PCT)))
        return int(budget * pct)

    def _daily_cu_cap(self) -> int:
        if self._config.BIRDEYE_MAX_CU_PER_DAY is not None:
            return max(0, int(self._config.BIRDEYE_MAX_CU_PER_DAY))
        # Sustainable 30-day budget reserving 20% headroom (66,667 CU/day on 2.5M Lite)
        return max(1, int((int(self._config.BIRDEYE_MONTHLY_CU_BUDGET) * 0.80) / 30.0))

    def _minute_cu_cap(self) -> float:
        if self._config.BIRDEYE_MAX_CU_PER_MINUTE is not None:
            return max(1.0, float(self._config.BIRDEYE_MAX_CU_PER_MINUTE))
        # 24h average pace for 80% of monthly budget (46.3 CU/min on 2.5M Lite)
        return max(10.0, self._daily_cu_cap() / 1440.0)

    def _prune_cu_window(self, now: float) -> int:
        cutoff = now - 60.0
        while self._cu_window_events and self._cu_window_events[0][0] <= cutoff:
            self._cu_window_events.popleft()
        return sum(c for _, c in self._cu_window_events)

    def _can_spend_cu(self, endpoint_key: str) -> bool:
        self._roll_month_if_needed()
        cost = CU_COSTS.get(endpoint_key, 20)
        ceiling = self._cu_ceiling()
        if ceiling <= 0 or (self._cu_used_month + cost) > ceiling:
            self._cu_hard_stopped = True
            return False
        if self._account_remaining_total is not None and self._account_remaining_total < cost:
            self._cu_hard_stopped = True
            return False
        if endpoint_key != "credits":
            if self._cu_used_day + cost > self._daily_cu_cap():
                return False
            if self._prune_cu_window(time.time()) + cost > self._minute_cu_cap():
                return False
        return True

    def _record_cu(self, endpoint_key: str) -> None:
        self._roll_month_if_needed()
        cost = CU_COSTS.get(endpoint_key, 20)
        self._cu_used_month += cost
        self._cu_used_day += cost
        self._cu_window_events.append((time.time(), cost))
        self._cu_by_endpoint[endpoint_key] = self._cu_by_endpoint.get(endpoint_key, 0) + cost
        if self._cu_used_month >= self._cu_ceiling():
            self._cu_hard_stopped = True

    def is_backoff_active(self, now_ts: Optional[float] = None) -> bool:
        now = time.time() if now_ts is None else now_ts
        return now < self._backoff_until

    async def _acquire_budget_slot(self, *, endpoint_key: str, wait_for_budget: bool) -> bool:
        rps = max(0.5, float(self._config.BIRDEYE_RATE_LIMIT_RPS))
        while True:
            wait_sec = 0.0
            async with self._get_lock():
                now = time.time()
                if now < self._backoff_until:
                    return False
                if not self._can_spend_cu(endpoint_key):
                    return False
                cutoff = now - 1.0
                while self._request_timestamps and self._request_timestamps[0] <= cutoff:
                    self._request_timestamps.popleft()
                if len(self._request_timestamps) < int(math.ceil(rps)):
                    self._request_timestamps.append(now)
                    self._requests_total += 1
                    self._record_cu(endpoint_key)
                    return True
                if not wait_for_budget:
                    return False
                wait_sec = max(0.05, (self._request_timestamps[0] + 1.0) - now)
            await asyncio.sleep(wait_sec)

    async def _record_429(self, resp: httpx.Response, *, label: str) -> None:
        async with self._get_lock():
            now = time.time()
            self._http_429_count += 1
            self._consecutive_429 += 1
            ra = parse_retry_after_seconds(resp.headers.get("Retry-After"), now_epoch=now)
            if ra is not None:
                backoff = ra + random.uniform(0.25, 1.0)
            else:
                backoff = min(120.0, 15.0 * (2 ** max(0, self._consecutive_429 - 1))) + random.uniform(0.5, 2.5)
            self._backoff_until = max(self._backoff_until, now + backoff)
            self._last_error = f"http_429:{label}"
        logger.warning("[Birdeye] HTTP 429 on %s — backing off %.1fs", label, max(0.0, self._backoff_until - time.time()))

    async def _record_success(self) -> float:
        async with self._get_lock():
            now = time.time()
            self._successful_requests += 1
            self._last_ok_at = now
            self._last_error = None
            if now >= self._backoff_until:
                self._consecutive_429 = 0
                self._backoff_until = 0.0
            return now

    async def _dedup_call(self, dedup_key: str, coro_fn: Any) -> Any:
        existing = self._inflight.get(dedup_key)
        if existing is not None and not existing.done():
            self._dedup_hits += 1
            return await existing
        task = asyncio.create_task(coro_fn())
        self._inflight[dedup_key] = task
        try:
            return await task
        finally:
            if self._inflight.get(dedup_key) is task:
                self._inflight.pop(dedup_key, None)

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        endpoint_key: str,
        label: str,
        wait_for_budget: bool = True,
    ) -> tuple[int, Optional[dict[str, Any]], Optional[str]]:
        if not self.is_configured:
            return 0, None, "birdeye_unconfigured"
        acquired = await self._acquire_budget_slot(endpoint_key=endpoint_key, wait_for_budget=wait_for_budget)
        if not acquired:
            return 0, None, "cu_budget_exhausted" if self._cu_hard_stopped else "rate_limit_or_backoff"

        url = f"{self._config.BIRDEYE_BASE_URL.rstrip('/')}{path}"
        async with self._get_semaphore():
            try:
                resp = await client.get(url, params=params, headers=self._headers(), timeout=10.0)
                if resp.status_code == 429:
                    await self._record_429(resp, label=label)
                    return 429, None, "http_429"
                if resp.status_code in (401, 403):
                    self._last_error = f"http_{resp.status_code}:{label}"
                    return resp.status_code, None, f"http_{resp.status_code}_auth_or_tier"
                if resp.status_code != 200:
                    self._last_error = f"http_{resp.status_code}:{label}"
                    return resp.status_code, None, f"http_{resp.status_code}"
                await self._record_success()
                return 200, resp.json(), None
            except Exception as exc:
                self._last_error = str(exc)[:120]
                return 0, None, str(exc)[:120]

    async def fetch_new_listings(
        self,
        client: httpx.AsyncClient,
        *,
        limit: int = 20,
        min_liquidity: float = 5000.0,
    ) -> list[str]:
        """Discover newly listed Solana tokens via Birdeye /defi/v2/tokens/new_listing."""
        if not self.is_configured:
            return []
        now = time.time()
        ts, cached = self._discovery_cache
        if cached and (now - ts) < self._config.BIRDEYE_DISCOVERY_CACHE_SECONDS:
            self._cache_hits += 1
            return list(cached)

        async def _run() -> list[str]:
            status, data, _ = await self._get_json(
                client,
                "/defi/v2/tokens/new_listing",
                params={"limit": min(20, max(1, limit)), "meme_platform_enabled": "true", "min_liquidity": int(min_liquidity)},
                endpoint_key="new_listing",
                label="new_listing",
                wait_for_budget=False,
            )
            if status != 200 or not isinstance(data, dict):
                return []
            items = (data.get("data") or {}).get("items") or []
            mints = [str(it.get("address") or "").strip() for it in items if isinstance(it, dict) and it.get("address")]
            if mints:
                self._discovery_cache = (time.time(), mints)
            return mints

        return await self._dedup_call("new_listing", _run)

    def get_cached_ohlcv(self, address: str, *, interval: str = "1m", limit: int = 60, now_ts: Optional[float] = None) -> Optional[OhlcvFetchResult]:
        if not address:
            return None
        now = time.time() if now_ts is None else now_ts
        cached = self._ohlcv_cache.get(f"{address}:{interval}")
        if cached and (now - float(cached["fetched_at"])) < self._config.BIRDEYE_OHLCV_CACHE_SECONDS:
            candles: list[Candle] = list(cached["candles"])
            if int(cached.get("requested_limit") or 0) >= limit or len(candles) >= limit:
                self._cache_hits += 1
                return OhlcvFetchResult(
                    candles=candles[-limit:] if len(candles) > limit else candles,
                    timeframe=interval,
                    source="birdeye_cache",
                    last_status=200,
                    last_ok_at=float(cached["fetched_at"]),
                )
        return None

    async def fetch_ohlcv_v3(
        self,
        client: httpx.AsyncClient,
        address: str,
        *,
        is_pair: bool = True,
        interval: str = "1m",
        limit: int = 60,
        wait_for_budget: bool = False,
    ) -> OhlcvFetchResult:
        """Fetch historical 1m (or 15s/30s) candles via Birdeye /defi/v3/ohlcv(/pair)."""
        if not address or not self.is_configured:
            return OhlcvFetchResult(candles=[], timeframe=interval, source="unavailable", error="unconfigured")
        cached = self.get_cached_ohlcv(address, interval=interval, limit=limit)
        if cached is not None:
            return cached

        key = f"ohlcv:{address}:{interval}:{limit}"

        async def _run() -> OhlcvFetchResult:
            prune_timestamped_cache(self._ohlcv_cache, max_entries=MAX_CACHE_ENTRIES, ttl_seconds=600.0)
            now_s = int(time.time())
            step_s = {"1s": 1, "15s": 15, "30s": 30, "1m": 60, "5m": 300}.get(interval, 60)
            path = "/defi/v3/ohlcv/pair" if is_pair else "/defi/v3/ohlcv"
            status, data, err = await self._get_json(
                client,
                path,
                params={
                    "address": address,
                    "type": interval,
                    "time_from": max(1, now_s - (limit + 2) * step_s),
                    "time_to": now_s,
                },
                endpoint_key="ohlcv_v3",
                label=f"ohlcv_v3:{address[:8]}:{interval}",
                wait_for_budget=wait_for_budget,
            )
            if status != 200 or data is None:
                return OhlcvFetchResult(candles=[], timeframe=interval, source="unavailable", last_status=status, error=err)
            candles, parse_err = parse_birdeye_ohlcv_v3(data)
            if parse_err or not candles:
                return OhlcvFetchResult(candles=[], timeframe=interval, source="unavailable", last_status=200, error=parse_err)
            ok_ts = time.time()
            self._ohlcv_cache[f"{address}:{interval}"] = {
                "candles": candles,
                "fetched_at": ok_ts,
                "requested_limit": limit,
            }
            return OhlcvFetchResult(
                candles=candles[-limit:] if len(candles) > limit else candles,
                timeframe=interval,
                source="birdeye_200",
                last_status=200,
                last_ok_at=ok_ts,
            )

        return await self._dedup_call(key, _run)

    def get_cached_pair_trades(self, pair_address: str, *, now_ts: Optional[float] = None) -> Optional[dict[str, Any]]:
        if not pair_address:
            return None
        now = time.time() if now_ts is None else now_ts
        cached = self._txs_cache.get(pair_address)
        if cached and (now - float(cached.get("fetched_at") or 0.0)) < self._config.BIRDEYE_TXS_CACHE_SECONDS:
            self._cache_hits += 1
            return cached
        return None

    async def fetch_pair_trades(
        self,
        client: httpx.AsyncClient,
        pair_address: str,
        *,
        limit: int = 50,
        wait_for_budget: bool = False,
    ) -> Optional[dict[str, Any]]:
        if not pair_address or not self.is_configured:
            return None
        cached = self.get_cached_pair_trades(pair_address)
        if cached is not None:
            return cached

        async def _run() -> Optional[dict[str, Any]]:
            prune_timestamped_cache(self._txs_cache, max_entries=MAX_CACHE_ENTRIES, ttl_seconds=600.0)
            status, data, _ = await self._get_json(
                client,
                "/defi/txs/pair",
                params={
                    "address": pair_address,
                    "tx_type": "swap",
                    "sort_type": "desc",
                    "limit": min(50, max(10, limit)),
                    "ui_amount_mode": "scaled",
                },
                endpoint_key="txs_pair",
                label=f"txs_pair:{pair_address[:8]}",
                wait_for_budget=wait_for_budget,
            )
            if status != 200 or not isinstance(data, dict):
                return None
            items = (data.get("data") or {}).get("items") or []
            if not isinstance(items, list):
                return None
            summary = summarize_birdeye_trades(items)
            self._txs_cache[pair_address] = summary
            return summary

        return await self._dedup_call(f"txs:{pair_address}", _run)

    def get_cached_token_holders(self, mint: str, *, now_ts: Optional[float] = None) -> Optional[dict[str, Any]]:
        if not mint:
            return None
        now = time.time() if now_ts is None else now_ts
        cached = self._holder_cache.get(mint)
        if cached and (now - float(cached.get("fetched_at") or 0.0)) < self._config.BIRDEYE_HOLDER_CACHE_SECONDS:
            self._cache_hits += 1
            return cached
        return None

    async def fetch_token_holders(
        self,
        client: httpx.AsyncClient,
        mint: str,
        *,
        limit: int = 10,
        wait_for_budget: bool = False,
    ) -> Optional[dict[str, Any]]:
        if not mint or not self.is_configured:
            return None
        cached = self.get_cached_token_holders(mint)
        if cached is not None:
            return cached

        async def _run() -> Optional[dict[str, Any]]:
            prune_timestamped_cache(self._holder_cache, max_entries=MAX_CACHE_ENTRIES, ttl_seconds=900.0)
            status, data, _ = await self._get_json(
                client,
                "/defi/v3/token/holder",
                params={"address": mint, "limit": min(20, max(1, limit)), "offset": 0},
                endpoint_key="token_holder",
                label=f"holder:{mint[:8]}",
                wait_for_budget=wait_for_budget,
            )
            if status != 200 or not isinstance(data, dict):
                return None
            data_obj = data.get("data") or {}
            items = data_obj.get("items") or []
            if not isinstance(items, list):
                return None
            pcts = [
                _safe_float(it.get("percentage") if it.get("percentage") is not None else it.get("uiAmountPct"), 0.0)
                for it in items[:10]
                if isinstance(it, dict)
            ]
            if pcts and max(pcts) <= 1.0:
                pcts = [p * 100.0 for p in pcts]
            top10_direct = data_obj.get("top10_hold_percent")
            top10_pct = round(_safe_float(top10_direct, 0.0), 2) if top10_direct is not None else (round(sum(pcts), 2) if pcts else None)
            summary = {
                "source": "birdeye_token_holder",
                "top10_holder_pct": top10_pct,
                "top1_holder_pct": round(pcts[0], 2) if pcts else None,
                "holder_sample_count": int(data_obj.get("holder") or len(items)),
                "fetched_at": time.time(),
            }
            self._holder_cache[mint] = summary
            return summary

        return await self._dedup_call(f"holder:{mint}", _run)

    async def fetch_token_overview(self, client: httpx.AsyncClient, mint: str) -> Optional[dict[str, Any]]:
        if not mint or not self.is_configured:
            return None
        now = time.time()
        cached = self._overview_cache.get(mint)
        if cached and (now - float(cached.get("fetched_at") or 0.0)) < self._config.BIRDEYE_OVERVIEW_CACHE_SECONDS:
            self._cache_hits += 1
            return cached

        async def _run() -> Optional[dict[str, Any]]:
            prune_timestamped_cache(self._overview_cache, max_entries=MAX_CACHE_ENTRIES, ttl_seconds=600.0)
            status, data, _ = await self._get_json(
                client,
                "/defi/token_overview",
                params={"address": mint},
                endpoint_key="token_overview",
                label=f"overview:{mint[:8]}",
                wait_for_budget=False,
            )
            if status != 200 or not isinstance(data, dict):
                return None
            d = data.get("data")
            if not isinstance(d, dict):
                return None
            out = {**d, "fetched_at": time.time()}
            self._overview_cache[mint] = out
            return out

        return await self._dedup_call(f"overview:{mint}", _run)

    def enqueue_enrichment(
        self,
        mint: str,
        pair_address: str,
        *,
        priority: int = 2,
        now_ts: Optional[float] = None,
    ) -> None:
        if not self.is_configured or not mint or not pair_address:
            return
        now = time.time() if now_ts is None else now_ts
        key = f"{mint}:{pair_address}"
        existing = self._enrichment_queue.get(key)
        if existing is not None:
            existing["priority"] = min(int(existing["priority"]), int(priority))
            return
        if len(self._enrichment_queue) >= int(self._config.BIRDEYE_ENRICH_QUEUE_MAX):
            worst_k = max(self._enrichment_queue, key=lambda k: (self._enrichment_queue[k]["priority"], -self._enrichment_queue[k]["enqueued_at"]))
            self._enrichment_queue.pop(worst_k, None)
        self._enrichment_queue[key] = {
            "mint": mint,
            "pair_address": pair_address,
            "priority": int(priority),
            "enqueued_at": now,
            "expires_at": now + ENRICHMENT_ITEM_TTL_SECONDS,
            "attempts": 0,
            "next_attempt_at": 0.0,
        }

    async def process_enrichment_queue(
        self,
        client: httpx.AsyncClient,
        snapshots: Any = None,
        *,
        max_items: Optional[int] = None,
        now_ts: Optional[float] = None,
    ) -> int:
        if not self.is_configured:
            return 0
        now = time.time() if now_ts is None else now_ts
        for k in [k for k, v in list(self._enrichment_queue.items()) if now >= float(v["expires_at"])]:
            self._enrichment_queue.pop(k, None)
        if self.is_backoff_active(now) or self._cu_hard_stopped or not self._enrichment_queue:
            return 0

        limit_n = max_items if max_items is not None else self._config.BIRDEYE_ENRICH_PER_TICK
        ready = [
            (k, v)
            for k, v in self._enrichment_queue.items()
            if now >= float(v.get("next_attempt_at") or 0.0)
        ]
        ready.sort(key=lambda kv: (kv[1]["priority"], kv[1]["enqueued_at"]))

        processed = 0
        for key, item in ready[: max(0, int(limit_n))]:
            if self.is_backoff_active() or self._cu_hard_stopped:
                break
            mint = item["mint"]
            pair = item["pair_address"]
            ohlcv_res = await self.fetch_ohlcv_v3(client, pair, is_pair=True, interval="1m", limit=60)
            trades = await self.fetch_pair_trades(client, pair, limit=50)
            holders = await self.fetch_token_holders(client, mint, limit=10) if int(item.get("priority", 2)) <= 1 else None
            if snapshots is not None:
                if ohlcv_res.candles:
                    snapshots.record_ohlcv_summary(mint, pair_address=pair, candles_1m=ohlcv_res.candles, now_ts=ohlcv_res.last_ok_at)
                if trades is not None:
                    snapshots.record_birdeye_trades(mint, pair_address=pair, trade_summary=trades)
                if holders is not None:
                    snapshots.record_birdeye_holders(mint, holder_summary=holders)

            if ohlcv_res.candles or trades is not None:
                self._enrichment_queue.pop(key, None)
            else:
                attempts = int(item.get("attempts") or 0) + 1
                if attempts >= ENRICHMENT_MAX_ATTEMPTS:
                    self._enrichment_queue.pop(key, None)
                else:
                    item["attempts"] = attempts
                    item["next_attempt_at"] = time.time() + min(60.0, 10.0 * (2 ** (attempts - 1)))
            processed += 1
        return processed

    async def reconcile_credits(self, client: httpx.AsyncClient, *, force: bool = False) -> None:
        """Query /utils/v1/credits to reconcile actual account CU usage and remaining allowance."""
        if not self.is_configured:
            return
        now = time.time()
        if not force and (now - self._last_credits_sync_at) < 900.0:
            return
        self._last_credits_sync_at = now
        status, data, _ = await self._get_json(
            client, "/utils/v1/credits", endpoint_key="credits", label="credits", wait_for_budget=False
        )
        if status == 200 and isinstance(data, dict):
            d = data.get("data") or {}
            usage = d.get("usage") or {}
            rem = d.get("remaining") or {}
            if usage.get("total") is not None:
                self._account_usage_total = int(usage["total"])
            if rem.get("total") is not None:
                self._account_remaining_total = int(rem["total"])
            if d.get("end_time") is not None:
                self._account_end_time = int(d["end_time"])

    def get_telemetry_snapshot(self, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        self._roll_month_if_needed()
        budget = max(1, int(self._config.BIRDEYE_MONTHLY_CU_BUDGET))
        used_eff = self._account_usage_total if self._account_usage_total is not None else self._cu_used_month
        rem = max(0.0, self._backoff_until - now)
        ws_status = self._ws_status if self._config.BIRDEYE_WS_ENABLED else "disabled_by_config"
        return {
            "enabled": bool(self._config.BIRDEYE_ENABLED),
            "configured": self.is_configured,
            "requests_total": self._requests_total,
            "successful_requests": self._successful_requests,
            "cache_hits": self._cache_hits,
            "dedup_hits": self._dedup_hits,
            "http_429_count": self._http_429_count,
            "active_backoff": rem > 0.0,
            "backoff_remaining_seconds": round(rem, 1),
            "cu_month": self._cu_month,
            "cu_used_month": used_eff,
            "cu_used_day": self._cu_used_day,
            "cu_daily_cap": self._daily_cu_cap(),
            "cu_minute_cap": round(self._minute_cu_cap(), 1),
            "cu_remaining_account": self._account_remaining_total,
            "cu_monthly_budget": int(self._config.BIRDEYE_MONTHLY_CU_BUDGET),
            "cu_budget_pct": round((used_eff / budget) * 100.0, 3),
            "cu_hard_stopped": self._cu_hard_stopped,
            "cu_by_endpoint": dict(self._cu_by_endpoint),
            "enrichment_queue_depth": len(self._enrichment_queue),
            "ws_enabled": bool(self._config.BIRDEYE_WS_ENABLED),
            "ws_connected": self._ws_connected,
            "ws_entitled": self._ws_entitled,
            "ws_status": ws_status,
            "last_ok_at": self._last_ok_at,
            "last_error": self._last_error,
        }
