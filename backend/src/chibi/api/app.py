"""FastAPI application factory with Bearer auth, CORS, and /health."""

from __future__ import annotations

import hmac
import time
from typing import Any, Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from chibi import __version__
from chibi.api.exports import build_exports_router
from chibi.api.telegram_calls import build_telegram_calls_router
from chibi.api.telemetry import build_telemetry_router
from chibi.api.terminal import build_terminal_router
from chibi.api.webhooks import build_webhooks_router
from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig, load_config
from chibi.lanes.outcome_tracker import OutcomeTracker
from chibi.lanes.telegram_caller_lane import TelegramCallerLane
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.strategies.safety_gate import SafetyGate


def create_app(
    *,
    config: Optional[AgentConfig] = None,
    db: Optional[AgentDatabase] = None,
    ledger: Optional[StateLedger] = None,
    http_client: Optional[httpx.AsyncClient] = None,
    jupiter: Optional[JupiterClient] = None,
    helius: Optional[HeliusClient] = None,
    gecko: Optional[GeckoTerminalClient] = None,
    birdeye: Optional[BirdeyeClient] = None,
    safety_gate: Optional[SafetyGate] = None,
    outcome_tracker: Optional[OutcomeTracker] = None,
    decision_client: Optional[GeminiDecisionClient] = None,
    telegram_caller_lane: Optional[TelegramCallerLane] = None,
) -> FastAPI:
    cfg = config or load_config()
    database = db or AgentDatabase(
        db_path=cfg.DUCKDB_PATH,
        starting_sol=cfg.PAPER_STARTING_SOL,
        memory_limit=cfg.DUCKDB_MEMORY_LIMIT,
        threads=cfg.DUCKDB_THREADS,
    )
    state_ledger = ledger or StateLedger(database)
    jupiter_client = jupiter or JupiterClient(cfg)
    helius_client = helius or HeliusClient(cfg)
    gecko_client = gecko or GeckoTerminalClient(cfg)
    safety = safety_gate or SafetyGate(cfg, jupiter_client)
    tracker = outcome_tracker or OutcomeTracker(database)
    shared_http: dict[str, Optional[httpx.AsyncClient]] = {"client": http_client}
    started_at = time.monotonic()

    def get_http_client() -> httpx.AsyncClient:
        if shared_http["client"] is None or shared_http["client"].is_closed:
            shared_http["client"] = httpx.AsyncClient(
                follow_redirects=True,
                timeout=15.0,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return shared_http["client"]

    def verify_telemetry_auth(authorization: Optional[str] = Header(default=None)) -> None:
        expected = cfg.TELEMETRY_API_KEY.strip()
        if not expected:
            return
        provided = (authorization or "").strip()
        if provided.lower().startswith("bearer "):
            token = provided[7:].strip()
        else:
            token = provided
        if not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing telemetry API key")

    app = FastAPI(
        title="Chibi Solana Trading Agent API",
        version=__version__,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "execution_mode": cfg.EXECUTION_MODE,
            "hunting_lane": cfg.HUNTING_LANE,
            "uptime_seconds": round(time.monotonic() - started_at, 1),
            "auth_enabled": bool(cfg.TELEMETRY_API_KEY.strip()),
        }

    auth_dep = [Depends(verify_telemetry_auth)]
    app.include_router(
        build_telemetry_router(cfg, database, helius_client, gecko_client, birdeye=birdeye, decision_client=decision_client),
        dependencies=auth_dep,
    )
    app.include_router(
        build_exports_router(database),
        dependencies=auth_dep,
    )
    app.include_router(
        build_webhooks_router(cfg, database, helius_client, tracker, get_http_client, verify_telemetry_auth),
    )
    app.include_router(
        build_terminal_router(cfg, database, state_ledger, jupiter_client, gecko_client, safety, get_http_client),
    )
    app.include_router(
        build_telegram_calls_router(cfg, database, birdeye=birdeye, caller_lane=telegram_caller_lane),
        dependencies=auth_dep,
    )
    return app
