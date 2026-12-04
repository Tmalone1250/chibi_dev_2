"""FastAPI application factory for CHIBI Manual Trading Terminal (Step 1 Foundation).

Exposes ONLY application and provider health endpoints with optional Bearer token
authentication and CORS. Contains zero trading endpoints, zero discovery pipelines,
and zero autonomous background workers.
"""

from __future__ import annotations

import hmac
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from chibi import __version__
from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import TerminalConfig, load_config
from chibi.domain.models import (
    DatabaseHealth,
    ProvidersHealthResponse,
    ProviderStatus,
    SystemHealthResponse,
)
from chibi.storage.database import TerminalDatabase
from chibi.storage.memory_guard import get_process_rss_mb


def create_app(
    *,
    config: Optional[TerminalConfig] = None,
    db: Optional[TerminalDatabase] = None,
    http_client: Optional[httpx.AsyncClient] = None,
    birdeye: Optional[BirdeyeClient] = None,
    gecko: Optional[GeckoTerminalClient] = None,
    helius: Optional[HeliusClient] = None,
    jupiter: Optional[JupiterClient] = None,
) -> FastAPI:
    """Construct the clean Step 1 FastAPI application."""
    cfg = config or load_config()
    owns_db = db is None
    database = db or TerminalDatabase(
        db_path=cfg.TERMINAL_DUCKDB_PATH,
        memory_limit=cfg.DUCKDB_MEMORY_LIMIT,
        threads=cfg.DUCKDB_THREADS,
    )
    owns_http = http_client is None
    shared_http: dict[str, Optional[httpx.AsyncClient]] = {"client": http_client}

    birdeye_client = birdeye or BirdeyeClient(cfg)
    gecko_client = gecko or GeckoTerminalClient(cfg)
    helius_client = helius or HeliusClient(cfg)
    jupiter_client = jupiter or JupiterClient(cfg)
    started_at = time.monotonic()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if shared_http["client"] is None or shared_http["client"].is_closed:
            shared_http["client"] = httpx.AsyncClient(
                follow_redirects=True,
                timeout=15.0,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        try:
            yield
        finally:
            if owns_http and shared_http["client"] is not None and not shared_http["client"].is_closed:
                await shared_http["client"].aclose()
            if owns_db:
                database.close()

    def verify_api_auth(authorization: Optional[str] = Header(default=None)) -> None:
        expected = cfg.TERMINAL_API_KEY.strip()
        if not expected:
            return
        provided = (authorization or "").strip()
        if provided.lower().startswith("bearer "):
            token = provided[7:].strip()
        else:
            token = provided
        if not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing terminal API key")

    app = FastAPI(
        title="CHIBI Manual Trading Terminal API",
        version=__version__,
        description="Step 1 clean application foundation (read-only health & market data provider readiness).",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list(),
        allow_credentials=False,
        allow_methods=["GET", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept"],
    )

    # Expose initialized read-only dependencies on app.state for inspection & tests
    app.state.config = cfg
    app.state.db = database
    app.state.birdeye = birdeye_client
    app.state.gecko = gecko_client
    app.state.helius = helius_client
    app.state.jupiter = jupiter_client

    @app.get("/health", response_model=SystemHealthResponse)
    def health() -> SystemHealthResponse:
        db_health = DatabaseHealth(**database.health_check())
        return SystemHealthResponse(
            status="ok" if db_health.status == "ok" else "degraded",
            version=__version__,
            uptime_seconds=round(time.monotonic() - started_at, 1),
            auth_enabled=bool(cfg.TERMINAL_API_KEY.strip()),
            trading_authority=False,
            autonomous_workers=0,
            rss_mb=get_process_rss_mb(),
            database=db_health,
        )

    @app.get(
        "/api/v1/health/providers",
        response_model=ProvidersHealthResponse,
        dependencies=[Depends(verify_api_auth)],
    )
    def providers_health() -> ProvidersHealthResponse:
        db_health = DatabaseHealth(**database.health_check())
        birdeye_snap = birdeye_client.get_telemetry_snapshot()
        gecko_snap = gecko_client.get_telemetry_snapshot()
        jupiter_snap = jupiter_client.get_telemetry_snapshot()

        providers = [
            ProviderStatus(
                name="birdeye",
                configured=birdeye_client.is_configured,
                requires_api_key=True,
                base_url=cfg.BIRDEYE_BASE_URL,
                backoff_active=birdeye_client.is_backoff_active(),
                capabilities=["ohlcv_v3", "pair_trades", "token_overview", "token_holders", "new_listings"],
                telemetry=birdeye_snap,
            ),
            ProviderStatus(
                name="dexscreener",
                configured=bool(cfg.DEXSCREENER_BASE_URL.strip()),
                requires_api_key=False,
                base_url=cfg.DEXSCREENER_BASE_URL,
                backoff_active=False,
                capabilities=["token_pairs", "pair_lookup", "boosts_profiles"],
                telemetry={},
            ),
            ProviderStatus(
                name="geckoterminal",
                configured=bool(cfg.GECKOTERMINAL_BASE_URL.strip()),
                requires_api_key=False,
                base_url=cfg.GECKOTERMINAL_BASE_URL,
                backoff_active=gecko_client.is_backoff_active(),
                capabilities=["ohlcv", "trending_pools", "new_pools"],
                telemetry=gecko_snap,
            ),
            ProviderStatus(
                name="helius",
                configured=bool(cfg.HELIUS_API_KEY.strip()),
                requires_api_key=True,
                base_url=cfg.HELIUS_API_BASE_URL,
                backoff_active=False,
                capabilities=["pool_swaps_read", "swap_parser"],
                telemetry={"cached_roster_size": len(helius_client.get_cached_roster_fast())},
            ),
            ProviderStatus(
                name="jupiter",
                configured=bool(cfg.JUPITER_API_KEY.strip()),
                requires_api_key=True,
                base_url=cfg.JUPITER_SWAP_V2_BASE_URL,
                backoff_active=bool(
                    jupiter_snap.get("price_backoff_active") or jupiter_snap.get("discovery_backoff_active")
                ),
                capabilities=["token_v2_metadata", "price_v3", "shield", "read_only_quotes"],
                telemetry=jupiter_snap,
            ),
            ProviderStatus(
                name="rugcheck",
                configured=bool(cfg.RUGCHECK_BASE_URL.strip()),
                requires_api_key=False,
                base_url=cfg.RUGCHECK_BASE_URL,
                backoff_active=False,
                capabilities=["token_safety_summary"],
                telemetry={},
            ),
        ]

        return ProvidersHealthResponse(
            status="ok" if db_health.status == "ok" else "degraded",
            version=__version__,
            trading_authority=False,
            rss_mb=get_process_rss_mb(),
            database=db_health,
            providers=providers,
        )

    return app
