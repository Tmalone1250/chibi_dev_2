"""Minimal Pydantic settings configuration for the CHIBI Manual Trading Terminal.

Step 1 foundation configuration:
- Server, Bearer API authentication, and CORS.
- Isolated terminal DuckDB path and Raspberry Pi-safe memory/thread limits.
- Read-only / quote-only market data provider configuration, rate limits, and cache TTLs.
- Contains zero autonomous trading, AI orchestration, or wallet-signing settings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class TerminalConfig(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Server & Security ---
    TERMINAL_HOST: str = "127.0.0.1"
    TERMINAL_PORT: int = Field(default=8002, ge=1, le=65535)
    TERMINAL_API_KEY: str = ""
    CORS_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"

    # --- Isolated Terminal DuckDB Storage ---
    TERMINAL_DUCKDB_PATH: str = "data/chibi_terminal.duckdb"
    DUCKDB_MEMORY_LIMIT: str = "256MB"
    DUCKDB_THREADS: int = Field(default=2, ge=1, le=16)

    # --- Birdeye ---
    BIRDEYE_ENABLED: bool = True
    BIRDEYE_API_KEY: str = ""
    BIRDEYE_BASE_URL: str = "https://public-api.birdeye.so"
    BIRDEYE_WS_ENABLED: bool = False
    BIRDEYE_RATE_LIMIT_RPS: float = Field(default=10.0, gt=0.0)
    BIRDEYE_MAX_CONCURRENT_REQUESTS: int = Field(default=3, ge=1, le=16)
    BIRDEYE_MONTHLY_CU_BUDGET: int = Field(default=3_000_000, ge=1)
    BIRDEYE_CU_HARD_STOP_PCT: float = Field(default=0.90, gt=0.0, le=1.0)
    BIRDEYE_MAX_CU_PER_DAY: int = Field(default=100_000, ge=1)
    BIRDEYE_MAX_CU_PER_MINUTE: int = Field(default=1_500, ge=1)
    BIRDEYE_OHLCV_CACHE_SECONDS: float = Field(default=60.0, ge=1.0)
    BIRDEYE_TXS_CACHE_SECONDS: float = Field(default=45.0, ge=1.0)
    BIRDEYE_OVERVIEW_CACHE_SECONDS: float = Field(default=60.0, ge=1.0)
    BIRDEYE_HOLDER_CACHE_SECONDS: float = Field(default=180.0, ge=1.0)
    BIRDEYE_DISCOVERY_CACHE_SECONDS: float = Field(default=45.0, ge=1.0)
    BIRDEYE_ENRICH_PER_TICK: int = Field(default=2, ge=1, le=20)
    BIRDEYE_ENRICH_QUEUE_MAX: int = Field(default=32, ge=1, le=256)

    # --- DexScreener ---
    DEXSCREENER_BASE_URL: str = "https://api.dexscreener.com"

    # --- GeckoTerminal ---
    GECKOTERMINAL_BASE_URL: str = "https://api.geckoterminal.com/api/v2"
    GECKOTERMINAL_CACHE_SECONDS: float = Field(default=30.0, ge=1.0)
    OHLCV_CACHE_SECONDS: float = Field(default=60.0, ge=1.0)
    GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS: int = Field(default=20, ge=1, le=120)
    GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS: float = Field(default=60.0, ge=1.0)
    GECKOTERMINAL_OHLCV_ENRICHMENT_QUEUE_MAX: int = Field(default=32, ge=1, le=256)
    GECKOTERMINAL_BACKGROUND_ENRICH_PER_TICK: int = Field(default=2, ge=1, le=20)

    # --- Helius (read-only market/pool queries) ---
    HELIUS_API_KEY: str = ""
    HELIUS_API_BASE_URL: str = "https://api-mainnet.helius-rpc.com/v0"
    HELIUS_AUTH_HEADER: str = ""
    HELIUS_WEBHOOK_ID: str = ""
    HELIUS_WEBHOOK_URL: str = ""
    HELIUS_ROSTER_CACHE_SECONDS: float = Field(default=600.0, ge=10.0)

    # --- Jupiter (market data, shield, and quotes only) ---
    JUPITER_API_KEY: str = ""
    JUPITER_TOKENS_V2_BASE_URL: str = "https://api.jup.ag/tokens/v2"
    JUPITER_PRICE_V3_URL: str = "https://api.jup.ag/price/v3"
    JUPITER_SHIELD_URL: str = "https://api.jup.ag/ultra/v1/shield"
    JUPITER_SWAP_V2_BASE_URL: str = "https://api.jup.ag/ultra/v1"
    JUPITER_POLL_CACHE_SECONDS: float = Field(default=30.0, ge=1.0)
    JUPITER_REQUEST_DELAY_SECONDS: float = Field(default=0.5, ge=0.0)
    JUPITER_MIN_ORGANIC_SCORE: float = Field(default=0.0, ge=0.0)
    JUPITER_MAX_MC_USD: float = Field(default=50_000_000.0, gt=0.0)

    # --- RugCheck ---
    RUGCHECK_BASE_URL: str = "https://api.rugcheck.xyz/v1"

    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a deduplicated list."""
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    def resolved_duckdb_path(self) -> Path:
        """Return resolved Path for the isolated terminal DuckDB database."""
        return Path(self.TERMINAL_DUCKDB_PATH)


def load_config(env_file: Optional[str] = None) -> TerminalConfig:
    """Load TerminalConfig from environment and optional env_file."""
    if env_file:
        return TerminalConfig(_env_file=env_file)  # type: ignore[call-arg]
    return TerminalConfig()
