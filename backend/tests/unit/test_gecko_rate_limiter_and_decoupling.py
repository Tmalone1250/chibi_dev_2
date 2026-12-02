"""Regression tests for shared GeckoTerminal rate limiter, backoff, cache, snapshots, and non-blocking alpha."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken
from chibi.engine.alpha import run_alpha_node
from chibi.storage.database import AgentDatabase
from chibi.storage.market_snapshots import MarketSnapshotStore


def _cfg(**overrides) -> AgentConfig:
    defaults = dict(
        _env_file=None,
        EXECUTION_MODE="paper",
        CHART_ENABLED_STRATEGIES="GEMINI_AUTONOMOUS_ENTRY",
        GEMINI_AUTONOMOUS_ENTRY_ENABLED=True,
        GEMINI_AUTONOMOUS_MIN_CONFIDENCE=0.65,
        GEMINI_AUTONOMOUS_MIN_LIQUIDITY_USD=10_000.0,
        GEMINI_AUTONOMOUS_MIN_SOAK_SECONDS=30.0,
        GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS=8,
        GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS=60.0,
        OHLCV_CACHE_SECONDS=90.0,
    )
    defaults.update(overrides)
    return AgentConfig(**defaults)


@pytest.mark.asyncio
async def test_shared_rate_limiter_enforces_8_per_60s_across_concurrent_consumers() -> None:
    cfg = _cfg(GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS=8, GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS=60.0)
    gecko = GeckoTerminalClient(cfg)
    network_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        url = str(req.url)
        if "new_pools" in url or "trending_pools" in url:
            return httpx.Response(200, json={"included": [{"attributes": {"address": "Mint1"}}]})
        return httpx.Response(200, json={"data": {"attributes": {"ohlcv_list": [[time.time() - 600, 1, 2, 1, 1.5, 100]]}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # Fire 12 concurrent requests (discovery + 10 distinct OHLCV pools with wait_for_budget=False)
        tasks = [
            gecko.fetch_new_pools_mints(http),
            gecko.fetch_trending_mints(http),
            *[
                gecko.fetch_ohlcv(http, f"PoolAddress{i:032d}", aggregate=5, wait_for_budget=False)
                for i in range(10)
            ],
        ]
        results = await asyncio.gather(*tasks)

    assert network_calls == 8
    snap = gecko.get_telemetry_snapshot()
    assert snap["requests_last_60s"] == 8
    assert snap["successful_requests"] == 8
    # At least 4 OHLCV calls were rejected cleanly by the shared budget without hitting the network
    rejected = [r for r in results[2:] if r.error == "rate_limit_budget_exhausted"]
    assert len(rejected) == 4


@pytest.mark.asyncio
async def test_retry_after_and_global_backoff_block_all_consumers_plus_cache_reuse() -> None:
    cfg = _cfg(GECKOTERMINAL_CACHE_SECONDS=60.0, OHLCV_CACHE_SECONDS=90.0)
    gecko = GeckoTerminalClient(cfg)
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={"data": {"attributes": {"ohlcv_list": [[time.time() - 600, 1, 2, 1, 1.5, 100]]}}},
            )
        if calls == 2:
            return httpx.Response(429, headers={"Retry-After": "45"})
        return httpx.Response(200, json={"included": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # 1. Successful OHLCV fetch populates cache
        r1 = await gecko.fetch_ohlcv(http, "PoolA1111111111111111111111111111111", aggregate=5)
        assert r1.source == "network_200" and calls == 1

        # 2. Immediate repeat for same pool+aggregate hits cache (0 network calls)
        r_cache = await gecko.fetch_ohlcv(http, "PoolA1111111111111111111111111111111", aggregate=5)
        assert r_cache.source == "cache_fresh" and calls == 1

        # 3. Different pool hits 429 with Retry-After: 45 -> activates global backoff
        r2 = await gecko.fetch_ohlcv(http, "PoolB2222222222222222222222222222222", aggregate=5)
        assert r2.last_status == 429 and gecko.is_backoff_active() is True
        snap = gecko.get_telemetry_snapshot()
        assert snap["http_429_count"] == 1
        assert snap["active_backoff"] is True
        assert snap["backoff_remaining_seconds"] >= 40.0

        # 4. Discovery consumers respect global backoff and make 0 network calls
        mints = await gecko.fetch_new_pools_mints(http)
        assert mints == [] and calls == 2


@pytest.mark.asyncio
async def test_alpha_autonomous_decouples_ohlcv_and_uses_sampled_snapshots() -> None:
    cfg = _cfg()
    db = AgentDatabase(":memory:")
    gecko = GeckoTerminalClient(cfg)
    snapshots = MarketSnapshotStore(max_points_per_mint=10)
    mint = "9dAgTkaZueD6FvNebDPSJEzG3dUSLcYLoKUgPKJVpump"
    pool = "6dEGdEztFfRQyYahJapnNkMyVyn98ePED8U4mSRY8pDE"

    now_ts = time.time()
    snapshots.record(mint, pair_address=pool, price_usd=0.00004, market_cap_usd=32_000.0, liquidity_usd=11_000.0, volume_1h_usd=500.0, volume_5m_usd=200.0, buys_5m=10, sells_5m=2, ts=now_ts - 60.0)
    snapshots.record(mint, pair_address=pool, price_usd=0.00005, market_cap_usd=42_000.0, liquidity_usd=13_500.0, volume_1h_usd=4_500.0, volume_5m_usd=1_200.0, buys_5m=24, sells_5m=6, ts=now_ts)

    cand = CandidateToken(
        mint=mint,
        symbol="R.I.P-Buffett",
        pair_address=pool,
        dex_id="pumpswap",
        price_usd=0.00005,
        price_native=0.00000025,
        market_cap_usd=42_000.0,
        liquidity_usd=13_500.0,
        volume_5m_usd=1_200.0,
        volume_1h_usd=4_500.0,
        buys_5m=24,
        sells_5m=6,
    )
    db.upsert_watchlist_entry(
        {
            "mint": mint,
            "symbol": "R.I.P-Buffett",
            "pair_address": pool,
            "added_at": (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(),
            "safety_passed": True,
            "candidate": cand.model_dump(),
        }
    )

    captured_history: dict = {}

    class _StubClient(GeminiDecisionClient):
        async def evaluate_autonomous_batch(self, candidates, *, config, history_by_mint=None, comparison_tokens_by_mint=None):
            captured_history.update(history_by_mint or {})
            self._last_latency_ms = 142.0
            self._latencies_ms.append(142.0)
            return {
                mint: AlphaDecision(
                    mint=mint,
                    symbol="R.I.P-Buffett",
                    action="BUY",
                    action_confidence=0.72,
                    assessment_source="gemini_live",
                    model_id="gemini-decision-1",
                    assessment_id="gaut-fast01",
                    assessed_at=datetime.now(timezone.utc).isoformat(),
                )
            }

    gecko_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal gecko_calls
        url = str(req.url)
        if "geckoterminal" in url:
            gecko_calls += 1
        if "/tokens/v1/solana/" in url:
            return httpx.Response(200, json=[{"chainId": "solana", "pairAddress": pool, "baseToken": {"address": mint}, "priceNative": "0.00000025"}])
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        t0 = time.monotonic()
        res = await run_alpha_node(
            {"safe_candidates": [cand.model_dump()]},
            config=cfg,
            db=db,
            http_client=http,
            decision_client=_StubClient(api_key="test"),
            jupiter=JupiterClient(cfg),
            gecko=gecko,
            snapshots=snapshots,
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0

    # Alpha never blocked on GeckoTerminal OHLCV; completed immediately and queued pool for background enrichment
    assert gecko_calls == 0
    assert elapsed_ms < 500.0
    assert res["pending_order"] is not None
    assert gecko.get_telemetry_snapshot()["enrichment_queue_depth"] == 1
    assert captured_history[mint]["ohlcv_status"] == "unavailable_queued"
    assert captured_history[mint]["sampled_observations"]["is_ohlcv_candles"] is False
    assert captured_history[mint]["sampled_observations"]["sampled_mc_change_pct"] == pytest.approx(31.25)
    db.close()


# ---------------------------------------------------------------------------
# Corrective-pass regression tests
# ---------------------------------------------------------------------------
import ast
import email.utils
import inspect
import math
from pathlib import Path

from chibi.clients.geckoterminal import (
    parse_retry_after_seconds,
    validate_and_parse_gecko_ohlcv,
)

POOL_A = "PoolA1111111111111111111111111111111"
POOL_B = "PoolB2222222222222222222222222222222"


def _ohlcv_payload(n: int, *, step: int = 300, start_offset: int = 7200) -> dict:
    base = int(time.time()) - start_offset
    return {
        "data": {
            "attributes": {
                "ohlcv_list": [[base + i * step, 1.0, 1.2, 0.9, 1.1, 10.0] for i in range(n)]
            }
        }
    }


@pytest.mark.asyncio
async def test_whale_loop_wiring_runs_without_nameerror(monkeypatch) -> None:
    import chibi.main as cmain

    real_sig = inspect.signature(cmain.run_whale_lane_tick)
    calls: list[set] = []

    async def _stub(**kwargs):
        real_sig.bind(**kwargs)  # raises TypeError on any unexpected kwarg
        calls.append(set(kwargs))
        return {"whale_positions": []}

    monkeypatch.setattr(cmain, "run_whale_lane_tick", _stub)
    task = asyncio.create_task(
        cmain.run_whale_loop(
            config=_cfg(WHALE_STRATEGY_ENABLED=True),
            db=None, ledger=None, http_client=None, jupiter=None, gecko=None, safety_gate=None,
        )
    )
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert calls and "decision_client" not in calls[0] and "snapshots" not in calls[0]


def test_main_has_no_undefined_names_in_whale_loop_and_no_inline_enrichment() -> None:
    src = Path(cmain_path := inspect.getsourcefile(__import__("chibi.main", fromlist=["x"]))).read_text()
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)}
    whale_names = {n.id for n in ast.walk(fns["run_whale_loop"]) if isinstance(n, ast.Name)}
    assert "decision_client" not in whale_names and "snapshots" not in whale_names
    auto = ast.get_source_segment(src, fns["run_autonomous_loop"])
    assert "process_enrichment_queue" not in auto
    assert "run_gecko_enrichment_worker" in fns


@pytest.mark.asyncio
async def test_concurrent_200_does_not_clear_active_429_backoff() -> None:
    gecko = GeckoTerminalClient(_cfg())
    now = time.time()
    resp429 = httpx.Response(429, headers={"Retry-After": "60"})
    await gecko._record_429(resp429, label="t", now_ts=now)
    deadline = gecko._backoff_until
    assert deadline > now + 55
    await gecko._record_success(now_ts=now + 1)  # in-flight 200 landing during backoff
    assert gecko._backoff_until == deadline
    assert gecko._consecutive_429 == 1
    # shorter later 429 never shortens deadline
    await gecko._record_429(httpx.Response(429, headers={"Retry-After": "1"}), label="t", now_ts=now + 2)
    assert gecko._backoff_until >= deadline


@pytest.mark.asyncio
async def test_no_wait_consumer_not_blocked_by_waiting_consumer() -> None:
    gecko = GeckoTerminalClient(_cfg(GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS=1, GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS=60.0))
    assert await gecko._acquire_budget_slot(wait_for_budget=False) is True  # exhaust budget
    waiter = asyncio.create_task(gecko._acquire_budget_slot(wait_for_budget=True))
    await asyncio.sleep(0.1)
    t0 = time.monotonic()
    assert await gecko._acquire_budget_slot(wait_for_budget=False) is False
    assert (time.monotonic() - t0) < 0.05
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


def test_retry_after_numeric_and_http_date() -> None:
    now = 1_800_000_000.0
    assert parse_retry_after_seconds("45", now_epoch=now) == pytest.approx(45.0)
    when = datetime.fromtimestamp(now + 95, tz=timezone.utc)
    hdr = email.utils.format_datetime(when, usegmt=True)
    val = parse_retry_after_seconds(hdr, now_epoch=now)
    assert val is not None and 93.0 <= val <= 96.0
    assert parse_retry_after_seconds("garbage", now_epoch=now) is None


@pytest.mark.asyncio
async def test_cache_coverage_30_does_not_satisfy_60() -> None:
    gecko = GeckoTerminalClient(_cfg())
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        n = 60 if "limit=60" in str(req.url) else 30
        return httpx.Response(200, json=_ohlcv_payload(n))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        r30 = await gecko.fetch_ohlcv(http, POOL_A, aggregate=5, limit=30)
        assert len(r30.candles) == 30 and len(calls) == 1
        assert gecko.get_cached_ohlcv(POOL_A, aggregate=5, limit=60) is None
        r60 = await gecko.fetch_ohlcv(http, POOL_A, aggregate=5, limit=60)
        assert r60.source == "network_200" and len(r60.candles) == 60 and len(calls) == 2
        # smaller request now served from the larger cached window
        assert gecko.get_cached_ohlcv(POOL_A, aggregate=5, limit=30) is not None

        # blocked refresh must report insufficient coverage, not satisfy request
        g2 = GeckoTerminalClient(_cfg())
        await g2.fetch_ohlcv(http, POOL_B, aggregate=5, limit=30)
        await g2._record_429(httpx.Response(429, headers={"Retry-After": "60"}), label="t")
        r = await g2.fetch_ohlcv(http, POOL_B, aggregate=5, limit=60)
        assert r.source == "insufficient_coverage"


def test_malformed_and_empty_candles_rejected() -> None:
    ts = int(time.time()) - 3600
    bad = {
        "negative_price": [[ts, -1, 2, 1, 1, 1]],
        "high_lt_low": [[ts, 1, 0.5, 1, 1, 1]],
        "nan": [[ts, float("nan"), 2, 1, 1, 1]],
        "dup_ts": [[ts, 1, 2, 1, 1, 1], [ts, 1, 2, 1, 1, 1]],
        "neg_volume": [[ts, 1, 2, 1, 1, -5]],
        "zero_ts": [[0, 1, 2, 1, 1, 1]],
        "empty": [],
    }
    for name, rows in bad.items():
        candles, err = validate_and_parse_gecko_ohlcv({"data": {"attributes": {"ohlcv_list": rows}}})
        assert err is not None or not candles, name


@pytest.mark.asyncio
async def test_malformed_response_never_cached_as_valid() -> None:
    gecko = GeckoTerminalClient(_cfg())
    ts = int(time.time()) - 3600

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"attributes": {"ohlcv_list": [[ts, 1, 0.5, 1, 1, 1]]}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        r = await gecko.fetch_ohlcv(http, POOL_A, aggregate=5)
    assert not r.candles and r.source != "network_200"
    assert gecko.get_cached_ohlcv(POOL_A, aggregate=5) is None


@pytest.mark.asyncio
async def test_enrichment_worker_lifecycle_and_clean_cancellation() -> None:
    import chibi.main as cmain

    cfg = _cfg(GECKOTERMINAL_BACKGROUND_ENRICH_PER_TICK=2)
    gecko = GeckoTerminalClient(cfg)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ohlcv_payload(30))

    gecko.enqueue_ohlcv_enrichment(POOL_A, aggregate=5, limit=30, allow_1m_fallback=False)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    task = asyncio.create_task(
        cmain.run_gecko_enrichment_worker(config=cfg, gecko=gecko, http_client=http, poll_seconds=0.05)
    )
    for _ in range(40):
        if gecko.get_cached_ohlcv(POOL_A, aggregate=5) is not None:
            break
        await asyncio.sleep(0.05)
    assert gecko.get_cached_ohlcv(POOL_A, aggregate=5) is not None
    task.cancel()
    res = await asyncio.gather(task, return_exceptions=True)
    assert task.done() and isinstance(res[0], asyncio.CancelledError)
    await http.aclose()


@pytest.mark.asyncio
async def test_transient_failure_retained_with_bounded_retries() -> None:
    gecko = GeckoTerminalClient(_cfg())

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    gecko.enqueue_ohlcv_enrichment(POOL_A, aggregate=5, limit=30, allow_1m_fallback=False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        t = time.time()
        await gecko.process_enrichment_queue(http, now_ts=t)
        assert len(gecko._enrichment_queue) == 1  # retained with backoff
        item = next(iter(gecko._enrichment_queue.values()))
        assert item["attempts"] == 1 and item["next_attempt_at"] > t
        await gecko.process_enrichment_queue(http, now_ts=t + 1)  # not yet ready
        assert next(iter(gecko._enrichment_queue.values()))["attempts"] == 1
        await gecko.process_enrichment_queue(http, now_ts=t + 15)
        await gecko.process_enrichment_queue(http, now_ts=t + 60)
        assert len(gecko._enrichment_queue) == 0  # dropped after max attempts


@pytest.mark.asyncio
async def test_new_pool_1m_enrichment_queued_and_consumed_by_alpha() -> None:
    cfg = _cfg()
    gecko = GeckoTerminalClient(cfg)
    base = int(time.time()) - 3600

    def handler(req: httpx.Request) -> httpx.Response:
        if "aggregate=1&" in str(req.url):
            rows = [[base + i * 60, 1.0, 1.2, 0.9, 1.1, 10.0] for i in range(30)]
        else:
            rows = [[base + i * 300, 1.0, 1.2, 0.9, 1.1, 10.0] for i in range(4)]  # < 12 closed 5m bars
        return httpx.Response(200, json={"data": {"attributes": {"ohlcv_list": rows}}})

    gecko.enqueue_ohlcv_enrichment(POOL_A, aggregate=5, limit=30, allow_1m_fallback=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await gecko.process_enrichment_queue(http)
        assert gecko.get_telemetry_snapshot()["enrichment_queue_depth"] == 1  # 1m queued
        await gecko.process_enrichment_queue(http)
    res1 = gecko.get_cached_ohlcv(POOL_A, aggregate=1)
    assert res1 is not None and len(res1.candles) == 30


def test_snapshot_store_pool_bound_provenance() -> None:
    store = MarketSnapshotStore(max_points_per_mint=10)
    now = time.time()
    kw = dict(price_usd=1.0, volume_1h_usd=100.0, volume_5m_usd=10.0, buys_5m=1, sells_5m=1)
    store.record("M", pair_address=POOL_A, market_cap_usd=100_000.0, liquidity_usd=20_000.0, ts=now - 100, **kw)
    store.record("M", pair_address=POOL_A, market_cap_usd=120_000.0, liquidity_usd=30_000.0, ts=now - 50, **kw)
    store.record("M", pair_address=POOL_B, market_cap_usd=500_000.0, liquidity_usd=900_000.0, ts=now - 40, **kw)
    assert store.summarize("M", pair_address=POOL_B, now_ts=now) is None  # single sample on B, not mixed
    s = store.summarize("M", pair_address=POOL_A, now_ts=now)
    assert s["sampled_liq_change_pct"] == pytest.approx(50.0)
    assert s["pair_address"] == POOL_A and s["market_data_source"] == "dexscreener_pinned_pair"
    assert s["snapshot_count"] == 2 and s["coverage_status"] == "sufficient"
    assert s["latest_sample_age_seconds"] == pytest.approx(50.0, abs=0.5)
    assert s["first_observed_at"] < s["last_observed_at"]
    stale = store.summarize("M", pair_address=POOL_A, now_ts=now + 1000)
    assert stale["coverage_status"] == "stale_samples"
