"""Step 1 foundation tests: config, isolated DuckDB, auth, health, clients, and zero trading authority."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from chibi.api.app import create_app
from chibi.clients import (
    BirdeyeClient,
    GeckoTerminalClient,
    HeliusClient,
    JupiterClient,
    fetch_dexscreener_pairs_batched,
    fetch_rugcheck_summary,
)
from chibi.clients.birdeye import parse_birdeye_ohlcv_v3
from chibi.clients.geckoterminal import parse_retry_after_seconds, validate_and_parse_gecko_ohlcv
from chibi.config import TerminalConfig, load_config
from chibi.domain.pool_identity import (
    SYSTEM_PROGRAM_ID,
    USDC_MINT,
    WSOL_MINT,
    is_valid_pool_address,
    is_valid_pubkey,
    resolve_pool_identity_status,
)
from chibi.storage.database import SCHEMA_VERSION, TerminalDatabase
from chibi.storage.memory_guard import prune_timestamped_cache


def test_config_defaults_and_isolation() -> None:
    cfg = TerminalConfig(_env_file=None)  # type: ignore[call-arg]
    assert cfg.TERMINAL_HOST == "127.0.0.1"
    assert cfg.TERMINAL_PORT == 8002
    assert cfg.TERMINAL_DUCKDB_PATH == "data/chibi_terminal.duckdb"
    assert "chibi_agent.duckdb" not in cfg.TERMINAL_DUCKDB_PATH
    assert cfg.DUCKDB_MEMORY_LIMIT == "256MB"
    assert cfg.DUCKDB_THREADS == 2
    assert "http://localhost:3000" in cfg.cors_origins_list()


def test_isolated_duckdb_initialization_and_health(tmp_path: Path) -> None:
    db_file = tmp_path / "chibi_terminal_test.duckdb"
    db = TerminalDatabase(db_path=db_file, memory_limit="128MB", threads=1)
    try:
        assert db_file.exists()
        assert db.get_schema_version() == SCHEMA_VERSION
        assert db.get_metadata("foundation_phase") == "step-1-foundation"

        db.set_metadata("smoke_key", "ok")
        assert db.get_metadata("smoke_key") == "ok"

        health = db.health_check()
        assert health["status"] == "ok"
        assert health["schema_version"] == SCHEMA_VERSION
        assert health["memory_limit"] == "128MB"
        assert health["threads"] == 1
    finally:
        db.close()

    closed_health = db.health_check()
    assert closed_health["status"] == "error"


def test_pool_identity_validation_without_signing_library() -> None:
    assert is_valid_pubkey(WSOL_MINT)
    assert is_valid_pubkey(USDC_MINT)
    assert is_valid_pubkey(SYSTEM_PROGRAM_ID)
    assert not is_valid_pubkey("")
    assert not is_valid_pubkey("unknown")
    assert not is_valid_pubkey("not-a-valid-solana-key-0OIl")

    assert is_valid_pool_address(USDC_MINT, mint=WSOL_MINT)
    assert not is_valid_pool_address(SYSTEM_PROGRAM_ID, mint=WSOL_MINT)
    assert not is_valid_pool_address(WSOL_MINT, mint=WSOL_MINT)
    assert resolve_pool_identity_status(USDC_MINT, mint=WSOL_MINT) == "PINNED"
    assert resolve_pool_identity_status("invalid", mint=WSOL_MINT) == "UNKNOWN"


def test_reused_market_data_clients_import_and_have_no_execution_authority() -> None:
    cfg = TerminalConfig(_env_file=None)  # type: ignore[call-arg]
    birdeye = BirdeyeClient(cfg)
    gecko = GeckoTerminalClient(cfg)
    helius = HeliusClient(cfg)
    jupiter = JupiterClient(cfg)

    assert callable(fetch_dexscreener_pairs_batched)
    assert callable(fetch_rugcheck_summary)
    assert birdeye.is_configured is False
    assert gecko.is_backoff_active() is False
    assert helius.get_cached_roster_fast() == []

    # Verify JupiterClient is strictly read-only / quote-only (no tx submission)
    assert hasattr(jupiter, "fetch_swap_quote")
    assert not hasattr(jupiter, "execute_swap_order")
    assert not hasattr(jupiter, "fetch_swap_order")


def test_ohlcv_validation_and_cache_eviction() -> None:
    now = time.time()
    cache = {
        "expired": {"fetched_at": now - 500.0},
        "backoff": {"fetched_at": now - 500.0, "backoff_until": now + 60.0},
        "fresh_1": {"fetched_at": now - 10.0},
        "fresh_2": {"fetched_at": now - 5.0},
    }
    removed = prune_timestamped_cache(cache, max_entries=2, ttl_seconds=60.0, now=now)
    assert removed == 2
    assert "expired" not in cache
    assert "fresh_2" in cache

    assert parse_retry_after_seconds("45") == 45.0
    candles, err = validate_and_parse_gecko_ohlcv({"data": {"attributes": {"ohlcv_list": []}}})
    assert candles == []
    assert err == "empty_ohlcv"

    b_candles, b_err = parse_birdeye_ohlcv_v3(
        {"data": {"items": [{"unix_time": 1700000000, "o": 1.0, "h": 1.2, "l": 0.9, "c": 1.1, "v": 100.0}]}}
    )
    assert b_err is None
    assert len(b_candles) == 1


def test_health_and_authenticated_providers_endpoints(tmp_path: Path) -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_API_KEY="test-secret-key",
        TERMINAL_DUCKDB_PATH=str(tmp_path / "terminal.duckdb"),
    )
    app = create_app(config=cfg)
    with TestClient(app) as client:
        # Unauthenticated liveness/readiness endpoint
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["status"] == "ok"
        assert health_data["service"] == "chibi-terminal"
        assert health_data["trading_authority"] is False
        assert health_data["autonomous_workers"] == 0
        assert health_data["auth_enabled"] is True
        assert health_data["database"]["status"] == "ok"

        # Authenticated providers endpoint rejects missing/wrong token
        unauth = client.get("/api/v1/health/providers")
        assert unauth.status_code == 401
        wrong = client.get(
            "/api/v1/health/providers",
            headers={"Authorization": "Bearer wrong-key"},
        )
        assert wrong.status_code == 401

        # Valid Bearer token succeeds and lists all 6 market data providers
        ok = client.get(
            "/api/v1/health/providers",
            headers={"Authorization": "Bearer test-secret-key"},
        )
        assert ok.status_code == 200
        pdata = ok.json()
        assert pdata["status"] == "ok"
        assert pdata["trading_authority"] is False
        names = [p["name"] for p in pdata["providers"]]
        assert names == ["birdeye", "dexscreener", "geckoterminal", "helius", "jupiter", "rugcheck"]


def test_no_trading_or_autonomous_routes_exist(tmp_path: Path) -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_DUCKDB_PATH=str(tmp_path / "routes_check.duckdb"),
    )
    app = create_app(config=cfg)
    try:
        paths = {route.path for route in app.routes}
        # Only health + standard OpenAPI/docs routes
        api_paths = {p for p in paths if not p.startswith(("/openapi", "/docs", "/redoc"))}
        assert api_paths == {"/health", "/api/v1/health/providers"}

        # Ensure no POST/PUT/PATCH/DELETE methods exist on any route
        for route in app.routes:
            methods = getattr(route, "methods", set()) or set()
            assert not (methods & {"POST", "PUT", "PATCH", "DELETE"})
    finally:
        app.state.db.close()
