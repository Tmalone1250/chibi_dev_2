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
    snapshots.record(mint, price_usd=0.00004, market_cap_usd=32_000.0, liquidity_usd=11_000.0, volume_1h_usd=500.0, volume_5m_usd=200.0, buys_5m=10, sells_5m=2, ts=now_ts - 60.0)
    snapshots.record(mint, price_usd=0.00005, market_cap_usd=42_000.0, liquidity_usd=13_500.0, volume_1h_usd=4_500.0, volume_5m_usd=1_200.0, buys_5m=24, sells_5m=6, ts=now_ts)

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
