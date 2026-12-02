"""Focused tests for unified discovery, observation vs execution separation, dynamic ranking, and bounded telemetry."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from chibi.api.app import create_app
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AlphaDecision, CandidateToken
from chibi.engine.alpha import evaluate_ai_directed_gates
from chibi.engine.scanner import compute_candidate_rank_score, run_scanner_node, screen_observation_candidate
from chibi.storage.database import AgentDatabase


MINT_NEW = "MintNewPool111111111111111111111111111111111"
MINT_OLD = "MintOldSlow111111111111111111111111111111111"
MINT_TINY = "MintTinyLiq111111111111111111111111111111111"
PAIR_NEW = "5YTBAvZm1y6LEnnMZLazGRivvWPgs2R1Mo6ipjAaTftq"
PAIR_OLD = "EvsNVnUzckXUndTwga3bDmKygQLbYDARAjHz6DikQp6b"
PAIR_TINY = "3YTBAvZm1y6LEnnMZLazGRivvWPgs2R1Mo6ipjAaTftq"


def test_observation_vs_execution_separation() -> None:
    cfg = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        AI_DIRECTED_ENTRY_ENABLED=True,
        OBSERVATION_MIN_MC_USD=10_000.0,
        OBSERVATION_MAX_MC_USD=10_000_000.0,
        OBSERVATION_MIN_LIQUIDITY_USD=5_000.0,
        OBSERVATION_MIN_POOL_AGE_SECONDS=0.0,
        MIN_MC_USD=100_000.0,
        MAX_MC_USD=3_000_000.0,
        MIN_LIQUIDITY_USD=25_000.0,
        MIN_VOL_1H_USD=30_000.0,
    )
    # New emerging token: $20k MC, $8k liq, 120s old -> ADMITTED to observation, NOT yet eligible for execution
    emerging = CandidateToken(
        mint=MINT_NEW,
        symbol="NEWGEM",
        pair_address=PAIR_NEW,
        market_cap_usd=20_000.0,
        liquidity_usd=8_000.0,
        volume_1h_usd=10_000.0,
        pair_age_seconds=120.0,
    )
    obs_ok, disp, reason = screen_observation_candidate(emerging, config=cfg)
    assert obs_ok is True and disp == "ADMITTED" and reason == "OBSERVATION_ELIGIBLE"

    dec = AlphaDecision(
        mint=MINT_NEW,
        symbol="NEWGEM",
        narrative_strength=3.5,
        momentum_quality=3.5,
        is_copycat_vamp=0.2,
        action="BUY",
        action_confidence=0.80,
    )
    exec_ok, exec_reason = evaluate_ai_directed_gates(
        emerging, dec, soak_seconds=45.0, safety_passed=True, config=cfg
    )
    assert exec_ok is False
    assert "LOW_LIQUIDITY" in exec_reason


def test_dynamic_ranking_prefers_accelerating_new_mint_over_stale_high_vol() -> None:
    new_accel = CandidateToken(
        mint=MINT_NEW,
        symbol="ACCEL",
        pair_address=PAIR_NEW,
        market_cap_usd=180_000.0,
        liquidity_usd=45_000.0,
        volume_1h_usd=60_000.0,
        volume_5m_usd=25_000.0,  # 5m*12 = 300k -> 5x acceleration!
        buys_5m=45,
        sells_5m=8,
        price_change_5m_pct=14.0,
        price_change_1h_pct=40.0,
        pair_age_seconds=900.0,
        discovery_source="GECKO_NEW_POOLS",
    )
    old_flat = CandidateToken(
        mint=MINT_OLD,
        symbol="FLAT",
        pair_address=PAIR_OLD,
        market_cap_usd=900_000.0,
        liquidity_usd=60_000.0,
        volume_1h_usd=500_000.0,
        volume_5m_usd=5_000.0,  # decaying volume
        buys_5m=10,
        sells_5m=12,
        price_change_5m_pct=-3.0,
        price_change_1h_pct=2.0,
        pair_age_seconds=86400.0,
        discovery_source="DEXSCREENER",
    )
    score_new = compute_candidate_rank_score(new_accel, is_new_discovery=True)
    score_old = compute_candidate_rank_score(old_flat, is_new_discovery=False)
    assert score_new > score_old


@pytest.mark.asyncio
async def test_unified_scanner_reprioritization_bounded_telemetry_and_csv_export(tmp_path: Path) -> None:
    db = AgentDatabase(db_path=str(tmp_path / "disc.duckdb"), starting_sol=0.7)
    cfg = AgentConfig(
        _env_file=None,
        EXECUTION_MODE="paper",
        OBSERVATION_MIN_MC_USD=10_000.0,
        OBSERVATION_MAX_MC_USD=10_000_000.0,
        OBSERVATION_MIN_LIQUIDITY_USD=5_000.0,
        MAX_TRACKED_CANDIDATES=1,
        DISCOVERY_TELEMETRY_MAX_ROWS=50,
    )

    # Seed an existing stale/low-rank watchlist occupant
    db.upsert_watchlist_entry(
        {
            "mint": MINT_OLD,
            "symbol": "OLDFLAT",
            "pair_address": PAIR_OLD,
            "added_at": (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
            "candidate": {"mint": MINT_OLD, "symbol": "OLDFLAT", "liquidity_usd": 30_000.0, "market_cap_usd": 500_000.0},
        }
    )

    class _StubJup(JupiterClient):
        async def fetch_discovery_mints(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
            return [{"mint": MINT_TINY, "symbol": "TINY", "mcap": 15_000.0, "organic_score": 10.0, "is_sus": False}]

        async def enrich_mints(self, client: httpx.AsyncClient, mints: list[str], *, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
            return {}

    class _StubGecko(GeckoTerminalClient):
        async def fetch_new_pools_mints(self, client: httpx.AsyncClient) -> list[str]:
            return [MINT_NEW]

        async def fetch_trending_mints(self, client: httpx.AsyncClient) -> list[str]:
            return []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "dexscreener.com/tokens/v1/solana/" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "chainId": "solana",
                        "pairAddress": PAIR_NEW,
                        "dexId": "pumpswap",
                        "baseToken": {"address": MINT_NEW, "symbol": "NEWGEM", "name": "New Gem"},
                        "priceUsd": "0.001",
                        "priceNative": "0.000005",
                        "marketCap": 150_000,
                        "liquidity": {"usd": 45_000},
                        "volume": {"h1": 80_000, "m5": 30_000},
                        "txns": {"m5": {"buys": 40, "sells": 5}, "h1": {"buys": 120, "sells": 30}},
                        "priceChange": {"m5": 15.0, "h1": 45.0},
                        "pairCreatedAt": int((datetime.now(timezone.utc) - timedelta(minutes=15)).timestamp() * 1000),
                    },
                    {
                        "chainId": "solana",
                        "pairAddress": PAIR_OLD,
                        "dexId": "raydium",
                        "baseToken": {"address": MINT_OLD, "symbol": "OLDFLAT", "name": "Old Flat"},
                        "priceUsd": "0.002",
                        "priceNative": "0.00001",
                        "marketCap": 500_000,
                        "liquidity": {"usd": 30_000},
                        "volume": {"h1": 40_000, "m5": 500},
                        "txns": {"m5": {"buys": 2, "sells": 6}, "h1": {"buys": 20, "sells": 25}},
                        "priceChange": {"m5": -4.0, "h1": -8.0},
                        "pairCreatedAt": int((datetime.now(timezone.utc) - timedelta(hours=12)).timestamp() * 1000),
                    },
                    {
                        "chainId": "solana",
                        "pairAddress": PAIR_TINY,
                        "dexId": "raydium",
                        "baseToken": {"address": MINT_TINY, "symbol": "TINY", "name": "Tiny Liq"},
                        "priceUsd": "0.0001",
                        "marketCap": 15_000,
                        "liquidity": {"usd": 1_200},  # Below OBSERVATION_MIN_LIQUIDITY_USD (5000)
                        "volume": {"h1": 5_000, "m5": 500},
                    },
                ],
            )
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        res = await run_scanner_node(
            {},
            config=cfg,
            db=db,
            http_client=http,
            jupiter=_StubJup(cfg),
            gecko=_StubGecko(cfg),
        )

    # MAX_TRACKED_CANDIDATES=1 -> NEWGEM reprioritizes OLDFLAT out!
    wl = db.get_watchlist()
    assert len(wl) == 1
    assert wl[0]["mint"] == MINT_NEW
    assert len(res["raw_candidates"]) == 1

    # Discovery telemetry recorded TINY rejection, NEWGEM admission, and OLDFLAT reprioritization
    disc_rows = db.get_discovery_telemetry(limit=50)
    reasons = {r["reason"] for r in disc_rows}
    assert "LIQUIDITY_BELOW_MIN" in reasons
    assert "OBSERVATION_ELIGIBLE" in reasons
    assert "REPRIORITIZED_OUT" in reasons

    # Funnel stats & CSV export endpoint work
    funnel = db.get_discovery_funnel_stats()
    assert funnel["unique_mints_encountered"] == 3
    assert funnel["observation_eligible"] >= 1
    assert funnel["tracked_candidates"] == 1

    app = create_app(config=cfg, db=db)
    client = TestClient(app)
    r_csv = client.get("/api/export/discovery.csv")
    assert r_csv.status_code == 200
    assert "LIQUIDITY_BELOW_MIN" in r_csv.text
    r_tel = client.get("/api/telemetry")
    assert r_tel.status_code == 200
    assert r_tel.json()["discovery_funnel"]["unique_mints_encountered"] == 3
    db.close()
