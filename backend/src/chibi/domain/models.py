"""Core Pydantic market data and foundation health models for CHIBI Terminal."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class CandidateToken(BaseModel):
    """Normalized Solana token market snapshot across market data providers."""

    mint: str
    symbol: str
    name: str = ""
    pair_address: str = ""
    dex_id: str = ""
    price_usd: float = 0.0
    price_native: Optional[float] = None
    market_cap_usd: float = 0.0
    liquidity_usd: float = 0.0
    volume_5m_usd: float = 0.0
    volume_1h_usd: float = 0.0
    buys_5m: int = 0
    sells_5m: int = 0
    buys_1h: int = 0
    sells_1h: int = 0
    price_change_5m_pct: float = 0.0
    price_change_1h_pct: float = 0.0
    pair_age_seconds: float = 0.0
    boost_amount: float = 0.0
    discovery_source: str = "DEXSCREENER"
    jup_organic_score: Optional[float] = None
    jup_is_sus: Optional[bool] = None
    jup_meta: Optional[dict[str, Any]] = None
    token_decimals: Optional[int] = None


class SafetyReport(BaseModel):
    """Normalized token safety & structural check summary."""

    mint: str
    passed: bool
    reasons: list[str] = Field(default_factory=list)
    transient_error: bool = False
    checked_at: str = ""
    rugcheck_score: Optional[float] = None
    top10_holders_pct: Optional[float] = None
    lp_locked_pct: Optional[float] = None


class DatabaseHealth(BaseModel):
    """Isolated terminal DuckDB status snapshot."""

    status: Literal["ok", "error"]
    path: str
    schema_version: int = 1
    memory_limit: str = "256MB"
    threads: int = 2
    detail: Optional[str] = None


class ProviderStatus(BaseModel):
    """Read-only status summary for a configured market data provider."""

    name: str
    configured: bool
    requires_api_key: bool
    base_url: str
    backoff_active: bool = False
    capabilities: list[str] = Field(default_factory=list)
    telemetry: dict[str, Any] = Field(default_factory=dict)


class SystemHealthResponse(BaseModel):
    """Liveness and readiness payload returned by GET /health."""

    status: Literal["ok", "degraded"]
    service: str = "chibi-terminal"
    version: str
    phase: str = "step-1-foundation"
    uptime_seconds: float
    auth_enabled: bool
    trading_authority: Literal[False] = False
    autonomous_workers: int = 0
    rss_mb: float
    database: DatabaseHealth


class ProvidersHealthResponse(BaseModel):
    """Authenticated provider readiness payload returned by GET /api/v1/health/providers."""

    status: Literal["ok", "degraded"]
    service: str = "chibi-terminal"
    version: str
    trading_authority: Literal[False] = False
    rss_mb: float
    database: DatabaseHealth
    providers: list[ProviderStatus] = Field(default_factory=list)
