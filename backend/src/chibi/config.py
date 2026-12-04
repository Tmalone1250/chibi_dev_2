"""Unified configuration loaded from environment variables / .env."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

VALID_CHART_STRATEGIES: frozenset[str] = frozenset(
    {
        "GEMINI_AUTONOMOUS_ENTRY",
        "AI_DIRECTED_ENTRY",
        "BREAKOUT_IGNITION",
        "SWEEP_RECLAIM",
        "DISPLACEMENT_RETEST",
        "LEG2_ENTRY",
    }
)


class AgentConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Core Mode & Lanes ---
    EXECUTION_MODE: Literal["paper", "live"] = "paper"
    HUNTING_LANE: Literal["momentum_runners", "graduations"] = "momentum_runners"
    CHART_ENABLED_STRATEGIES: str = (
        "BREAKOUT_IGNITION,SWEEP_RECLAIM,DISPLACEMENT_RETEST,LEG2_ENTRY"
    )

    # --- API Keys & External Endpoints ---
    GEMINI_API_KEY: str = ""
    DECISION_MODEL: str = "gemini-decision-1"
    JUPITER_API_KEY: str = ""
    JUPITER_TOKENS_V2_BASE_URL: str = "https://api.jup.ag/tokens/v2"
    JUPITER_PRICE_V3_URL: str = "https://api.jup.ag/price/v3"
    JUPITER_SHIELD_URL: str = "https://api.jup.ag/ultra/v1/shield"
    JUPITER_SWAP_V2_BASE_URL: str = "https://api.jup.ag/swap/v2"
    DEXSCREENER_BASE_URL: str = "https://api.dexscreener.com"
    GECKOTERMINAL_BASE_URL: str = "https://api.geckoterminal.com/api/v2"
    RUGCHECK_BASE_URL: str = "https://api.rugcheck.xyz/v1"
    TWITTERAPI_IO_BASE_URL: str = "https://api.twitterapi.io"
    HELIUS_API_BASE_URL: str = "https://api.helius.xyz/v0"
    SOLANA_PRIVATE_KEY_BS58: str = ""
    SOLANA_RPC_URL: str = "https://api.mainnet-beta.solana.com"

    # --- Telemetry API & Security (standardized port 8002) ---
    TELEMETRY_HOST: str = "127.0.0.1"
    TELEMETRY_PORT: int = 8002
    TELEMETRY_API_KEY: str = ""
    OPERATOR_API_KEY: str = ""
    CORS_ALLOW_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"

    # --- Storage & Raspberry Pi Memory Guards ---
    DUCKDB_PATH: str = "data/chibi_agent.duckdb"
    DUCKDB_MEMORY_LIMIT: str = "256MB"
    DUCKDB_THREADS: int = 2

    # --- Risk & Dual-Lane Concurrency ---
    PAPER_STARTING_SOL: float = 0.7
    PAPER_TX_FEE_SOL: float = 0.001
    TRADE_SIZE_SOL: float = 0.5
    MAX_CHART_POSITIONS: int = 3
    MAX_WHALE_POSITIONS: int = 3
    MAX_OPEN_POSITIONS: int = 6
    LIVE_MIN_SOL_RESERVE: float = 0.05
    LIVE_FEE_RESERVATION_BUFFER_SOL: float = 0.01
    BALANCE_DIVERGENCE_WARN_SOL: float = 0.05

    HARD_STOP_LOSS_PCT: float = 0.10
    BREAKEVEN_ARM_PCT: float = 0.08
    BREAKEVEN_FLOOR_PCT: float = 0.02
    TRAIL_ARM_PCT: float = 0.12
    TRAIL_PULLBACK_PCT: float = 0.06
    PARTIAL_TP_TRIGGER_PCT: float = 15.0
    PARTIAL_TP_SELL_FRACTION: float = 0.50
    RUNNER_TRAIL_PULLBACK_PCT: float = 10.0

    REENTRY_CURL_PCT: float = 0.05
    REENTRY_MIN_BUY_RATIO: float = 0.58
    REENTRY_MIN_LEG2_PREDICTOR_SCORE: float = 65.0
    REENTRY_MIN_LEG2_SCORE: float = 3.5
    REENTRY_MAX_DEAD_CAT: float = 0.25
    MAX_REENTRY_CHASE_PCT: float = 0.08
    MAX_REENTRIES_PER_MINT: int = 2

    EXODUS_SELL_RATIO: float = 0.65
    EXODUS_LIQ_DROP_PCT: float = 0.10
    EXODUS_FLOW_WARMUP_SECONDS: float = 300.0
    MIN_EXODUS_TXNS_5M: int = 10
    EXODUS_CONFIRMATION_TICKS: int = 2
    WATCH_TIMEOUT_MINUTES: float = 20.0
    WATCH_MAX_BLEED_PCT: float = 0.25
    DAILY_MAX_LOSS_PCT: float = 0.20
    PAPER_DISABLE_DAILY_MAX_LOSS_HALT: bool = True

    # --- Scanner, Watchlist & Scalper ---
    MAX_WATCH_BATCH: int = 5
    MIN_WATCHLIST_SOAK_MINUTES: float = 3.0
    OHLCV_CACHE_SECONDS: float = 90.0
    OHLCV_PACING_DELAY_SECONDS: float = 6.5
    ANTI_CHASE_HIGH_BUFFER_PCT: float = 0.05
    SCALPER_MAX_RSI_5M: float = 70.0
    SCALPER_MIN_TXNS_5M: int = 15
    SCALPER_MIN_BUY_RATIO_5M: float = 0.58
    BREAKOUT_MIN_VOL_RATIO: float = 1.5
    BREAKOUT_MAX_COIL_RANGE_PCT: float = 10.0
    BREAKOUT_MIN_SCORE: int = 75

    MIN_MC_USD: float = 100_000.0
    MAX_MC_USD: float = 3_000_000.0
    MIN_AGE_MINUTES: float = 30.0
    MIN_VOL_1H_USD: float = 30_000.0
    MIN_LIQUIDITY_USD: float = 25_000.0

    # --- Unified Observation Universe & Dynamic Candidate Ranking ---
    UNIFIED_DISCOVERY_ENABLED: bool = True
    OBSERVATION_MIN_MC_USD: float = 10_000.0
    OBSERVATION_MAX_MC_USD: float = 10_000_000.0
    OBSERVATION_MIN_LIQUIDITY_USD: float = 5_000.0
    OBSERVATION_MIN_POOL_AGE_SECONDS: float = 0.0
    OBSERVATION_MIN_VOL_1H_USD: float = 0.0
    MAX_TRACKED_CANDIDATES: int = 50
    AI_CANDIDATE_BATCH_SIZE: int = 10
    DISCOVERY_TELEMETRY_MAX_ROWS: int = 5000

    MIN_BUY_CONFIDENCE: float = 0.60
    MIN_NARRATIVE_SCORE: float = 2.5
    MIN_MOMENTUM_SCORE: float = 3.0
    MAX_VAMP_ENTRY: float = 0.55

    # --- Paper-Only GEMINI_AUTONOMOUS_ENTRY ---
    GEMINI_AUTONOMOUS_ENTRY_ENABLED: bool = False
    GEMINI_AUTONOMOUS_MIN_CONFIDENCE: float = 0.65
    GEMINI_AUTONOMOUS_MIN_LIQUIDITY_USD: float = 10_000.0
    GEMINI_AUTONOMOUS_MIN_SOAK_SECONDS: float = 30.0
    GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS: float = 120.0
    GEMINI_AUTONOMOUS_REASSESS_MC_DELTA_PCT: float = 10.0
    GEMINI_AUTONOMOUS_REASSESS_LIQ_DELTA_PCT: float = 10.0
    GEMINI_AUTONOMOUS_REASSESS_VOL_DELTA_PCT: float = 25.0
    GEMINI_AUTONOMOUS_REASSESS_BUY_RATIO_DELTA: float = 0.12
    GEMINI_AUTONOMOUS_FAIR_SHARE_SLOTS: int = 4
    INTELLIGENCE_REVISION: str = "early_expansion_v1"
    EARLY_EXPANSION_DORMANT_TTL_MINUTES: float = 45.0
    TARGETED_QUOTE_ENRICHMENT_LIMIT: int = 4

    # --- Paper-Only AI_DIRECTED_ENTRY & Autonomous Position Manager ---
    AI_DIRECTED_ENTRY_ENABLED: bool = False
    AI_DIRECTED_MIN_CONFIDENCE: float = 0.65
    AI_DIRECTED_MIN_MC_USD: float = 10_000.0
    AI_DIRECTED_MAX_MC_USD: float = 10_000_000.0
    AI_DIRECTED_MIN_NARRATIVE_SCORE: float = 2.0
    AI_DIRECTED_MIN_MOMENTUM_SCORE: float = 2.5
    AI_DIRECTED_NARRATIVE_MODE: Literal["ENFORCED", "ADVISORY", "DISABLED"] = "ADVISORY"
    AI_DIRECTED_MOMENTUM_MODE: Literal["ENFORCED", "ADVISORY", "DISABLED"] = "ADVISORY"
    AI_DIRECTED_MAX_VAMP_SCORE: float = 0.55
    AI_DIRECTED_MIN_SOAK_SECONDS: float = 30.0
    AI_DIRECTED_VOLUME_MODE: Literal["ENFORCED", "ADVISORY", "DISABLED"] = "ADVISORY"
    TELEMETRY_ARCHIVE_DIR: str = "data/archive"
    AI_POSITION_MANAGER_ENABLED: bool = True
    AI_POSITION_POLL_SECONDS: float = 45.0
    AI_POSITION_MIN_REASSESS_SECONDS: float = 15.0
    AI_POSITION_MATERIAL_PNL_DELTA_PCT: float = 4.0
    AI_POSITION_MATERIAL_LIQ_DROP_PCT: float = 5.0
    AI_POSITION_MAX_AGE_SECONDS: float = 90.0
    AI_POSITION_MIN_EXIT_CONFIDENCE: float = 0.65
    AI_POSITION_PROTECT_TIGHTEN_SL_PCT: float = 0.05
    MAX_TOP10_HOLDERS_PCT: float = 20.0
    MIN_LP_LOCKED_PCT: float = 95.0
    SAFETY_CACHE_TTL_SECONDS: Optional[float] = None
    PRE_EXECUTION_SAFETY_TTL_SECONDS: Optional[float] = None

    COOLDOWN_HOURS: float = 2.0
    SAFETY_REJECT_COOLDOWN_MINUTES: float = 60.0
    VAMP_DROP_COOLDOWN_MINUTES: float = 20.0
    LOW_SCORE_COOLDOWN_MINUTES: float = 15.0
    STALE_WATCH_TIMEOUT_MINUTES: float = 15.0
    STALE_WATCH_COOLDOWN_MINUTES: float = 10.0
    VAMPIRE_ASSESSMENT_MODE: Literal["DISABLED", "ADVISORY", "ENFORCED"] = "ADVISORY"
    VAMP_EVICT_THRESHOLD: float = 0.85
    VAMP_WARN_THRESHOLD: float = 0.75

    GECKOTERMINAL_CACHE_SECONDS: float = 60.0
    GECKOTERMINAL_RATE_LIMIT_MAX_REQUESTS: int = 8
    GECKOTERMINAL_RATE_LIMIT_WINDOW_SECONDS: float = 60.0
    GECKOTERMINAL_OHLCV_ENRICHMENT_QUEUE_MAX: int = 32
    GECKOTERMINAL_BACKGROUND_ENRICH_PER_TICK: int = 2

    # --- Birdeye Market Intelligence (Early Expansion V1) ---
    BIRDEYE_ENABLED: bool = True
    BIRDEYE_API_KEY: str = ""
    BIRDEYE_BASE_URL: str = "https://public-api.birdeye.so"
    BIRDEYE_WS_URL: str = "wss://public-api.birdeye.so/socket/solana"
    BIRDEYE_WS_ENABLED: bool = False
    BIRDEYE_RATE_LIMIT_RPS: float = 10.0
    BIRDEYE_MAX_CONCURRENT_REQUESTS: int = 4
    BIRDEYE_MONTHLY_CU_BUDGET: int = 2_500_000
    BIRDEYE_CU_WARN_PCT: float = 0.80
    BIRDEYE_CU_HARD_STOP_PCT: float = 0.95
    BIRDEYE_ENRICH_QUEUE_MAX: int = 48
    BIRDEYE_ENRICH_PER_TICK: int = 1
    BIRDEYE_MAX_CU_PER_MINUTE: Optional[float] = None
    BIRDEYE_MAX_CU_PER_DAY: Optional[int] = None
    BIRDEYE_OHLCV_CACHE_SECONDS: float = 90.0
    BIRDEYE_TXS_CACHE_SECONDS: float = 45.0
    BIRDEYE_OVERVIEW_CACHE_SECONDS: float = 60.0
    BIRDEYE_HOLDER_CACHE_SECONDS: float = 600.0
    BIRDEYE_DISCOVERY_CACHE_SECONDS: float = 180.0
    PAPER_MAX_ENTRY_PRICE_IMPACT_PCT: Optional[float] = 1.5
    MARKET_SNAPSHOT_HISTORY_MAX_POINTS: int = 30
    SCAN_POLL_SECONDS: float = 15.0
    MONITOR_POLL_SECONDS: float = 5.0

    # --- Pre-Broadcast Execution Integrity (E4A / E4B) ---
    MAX_BUY_APPROVAL_AGE_SECONDS: Optional[float] = None
    MAX_APPROVAL_PRICE_AGE_SECONDS: Optional[float] = None
    MAX_QUOTE_AGE_SECONDS: Optional[float] = None
    MIN_BLOCK_HEIGHT_HEADROOM: int = 10
    MIN_RFQ_EXPIRY_HEADROOM_SECONDS: float = 5.0
    MAX_ACCEPTED_SLIPPAGE_BPS: Optional[int] = None
    MAX_ENTRY_PRICE_IMPACT_PCT: Optional[float] = None
    MAX_ENTRY_PRICE_DRIFT_PCT: Optional[float] = None
    MAX_NEGATIVE_ENTRY_DRIFT_PCT: Optional[float] = None
    MAX_WORST_CASE_ENTRY_DRIFT_PCT: Optional[float] = None
    REQUIRE_PINNED_POOL_ROUTE_IN_PAPER: bool = False

    # --- Jupiter Token v2 Discovery ---
    ENABLE_JUPITER_DISCOVERY: bool = True
    JUPITER_POLL_CACHE_SECONDS: float = 60.0
    JUPITER_REQUEST_DELAY_SECONDS: float = 0.25
    JUPITER_MIN_ORGANIC_SCORE: float = 0.0

    # --- X (TwitterAPI.io) Discovery ---
    ENABLE_X_DISCOVERY: bool = False
    TWITTERAPI_IO_KEY: str = ""
    X_LIST_IDS: str = ""
    X_SEARCH_QUERY: str = '"pump" (solana OR dexscreener) min_faves:5 -filter:retweets'
    X_POLL_INTERVAL_MINUTES: float = 30.0
    X_DAILY_TWEET_CAP: int = 1000
    X_SIGNAL_TTL_MINUTES: float = 60.0

    # --- Helius Whale Tracking ---
    ENABLE_HELIUS_WHALE_WEBHOOK: bool = False
    HELIUS_API_KEY: str = ""
    HELIUS_WEBHOOK_ID: str = ""
    HELIUS_WEBHOOK_URL: str = ""
    HELIUS_ROSTER_CACHE_SECONDS: float = 300.0
    HELIUS_AUTH_HEADER: str = ""
    HELIUS_TRACKED_WALLETS: str = ""
    WHALE_SIGNAL_TTL_MINUTES: float = 30.0
    WHALE_MIN_SOL_SPENT: float = 0.5

    # --- WHALE_SCALP Strategy ---
    WHALE_STRATEGY_ENABLED: bool = True
    WHALE_POSITION_SOL: float = 0.25
    WHALE_MIN_SOLO_BUY_SOL: float = 1.5
    WHALE_MIN_UNIQUE_WALLETS: int = 2
    WHALE_MIN_CONFLUENCE_WALLETS: int = 2
    WHALE_ENTRY_MAX_AGE_SECONDS: float = 60.0
    WHALE_MIN_MCAP_USD: float = 15_000.0
    WHALE_MAX_MCAP_USD: float = 50_000_000.0
    WHALE_MIN_LIQUIDITY_USD: float = 40_000.0
    WHALE_PARTIAL_TP_TRIGGER_PCT: float = 15.0
    WHALE_PARTIAL_TP_SELL_FRACTION: float = 0.50
    WHALE_RUNNER_TRAIL_PULLBACK_PCT: float = 10.0
    WHALE_BREAKEVEN_ARM_PCT: float = 5.0
    WHALE_BREAKEVEN_FLOOR_PCT: float = 1.0
    WHALE_TRAIL_ARM_PCT: float = 8.0
    WHALE_TRAIL_DROP_PCT: float = 3.5
    WHALE_TIGHT_TRAIL_ARM_PCT: float = 12.0
    WHALE_TIGHT_TRAIL_DROP_PCT: float = 2.5
    WHALE_HARD_STOP_PCT: float = -10.0
    WHALE_TIME_STOP_SECONDS: float = 300.0
    WHALE_TIME_STOP_MIN_PNL_PCT: float = 4.0
    WHALE_MONITOR_POLL_SECONDS: float = 2.0
    WHALE_MIN_BREAKOUT_SCORE: int = 50
    WHALE_BLOCK_EXTENDED: bool = True

    # --- Telegram Caller Lane (TELEGRAM_CALLER, opt-in paper-only) ---
    TELEGRAM_CALLER_LANE_ENABLED: bool = False
    TELEGRAM_API_ID: Optional[int] = None
    TELEGRAM_API_HASH: Optional[str] = None
    TELEGRAM_SESSION_PATH: str = "backend/data/telegram_caller.session"
    TELEGRAM_CALL_STALE_SECONDS: int = 60
    TELEGRAM_CALL_DEDUPE_COOLDOWN_SECONDS: int = 900
    TELEGRAM_CALLER_MIN_CONFIDENCE: float = 0.65

    # --- Manual Discovery Terminal & User-Authorized Conditional Protection ---
    MANUAL_ONLY_EXECUTION_AUTHORITY: bool = False
    PROTECTION_MAX_MARKET_DATA_AGE_SECONDS: float = 30.0
    PROTECTION_LOW_LIQUIDITY_WARN_USD: float = 5_000.0
    PROTECTION_PRICE_GAP_WARN_PCT: float = 15.0

    # --- Helpers ---
    def enabled_chart_strategies(self) -> set[str]:
        raw = [s.strip().upper() for s in self.CHART_ENABLED_STRATEGIES.split(",") if s.strip()]
        valid = {s for s in raw if s in VALID_CHART_STRATEGIES}
        return valid or set(VALID_CHART_STRATEGIES)

    def is_gemini_autonomous_active(self) -> bool:
        """GEMINI_AUTONOMOUS_ENTRY is strictly paper-only and requires explicit opt-in."""
        return (
            self.EXECUTION_MODE == "paper"
            and self.GEMINI_AUTONOMOUS_ENTRY_ENABLED
            and "GEMINI_AUTONOMOUS_ENTRY" in self.enabled_chart_strategies()
        )

    def gemini_autonomous_min_liquidity_usd(self) -> float:
        """Paper-only autonomous liquidity floor; live/legacy always uses MIN_LIQUIDITY_USD."""
        if self.EXECUTION_MODE != "paper":
            return self.MIN_LIQUIDITY_USD
        return self.GEMINI_AUTONOMOUS_MIN_LIQUIDITY_USD

    def gemini_autonomous_mc_bounds(self) -> tuple[float, float]:
        """Paper-only autonomous MC bounds match configured observation bounds; live uses legacy bounds."""
        if self.EXECUTION_MODE != "paper":
            return (self.MIN_MC_USD, self.MAX_MC_USD)
        return (self.OBSERVATION_MIN_MC_USD, self.OBSERVATION_MAX_MC_USD)

    def active_entry_mode(self) -> str:
        if self.is_gemini_autonomous_active():
            return "GEMINI_AUTONOMOUS_ENTRY"
        if self.is_ai_directed_active():
            return "AI_DIRECTED_ENTRY"
        return "LEGACY_DETERMINISTIC"

    def is_ai_directed_active(self) -> bool:
        """AI_DIRECTED_ENTRY is strictly paper-only and requires explicit opt-in."""
        return (
            self.EXECUTION_MODE == "paper"
            and self.AI_DIRECTED_ENTRY_ENABLED
            and "AI_DIRECTED_ENTRY" in self.enabled_chart_strategies()
        )

    def is_ai_position_manager_active(self) -> bool:
        """Autonomous AI position management is strictly paper-only."""
        return self.EXECUTION_MODE == "paper" and self.AI_POSITION_MANAGER_ENABLED

    def lane_bounds(self) -> tuple[float, float, float]:
        """Return (min_mc_usd, max_mc_usd, min_age_seconds) for the active hunting lane."""
        if self.HUNTING_LANE == "graduations":
            return (50_000.0, 150_000.0, 0.0)
        return (self.MIN_MC_USD, self.MAX_MC_USD, self.MIN_AGE_MINUTES * 60.0)

    def cors_origins_list(self) -> list[str]:
        origins = [o.strip() for o in self.CORS_ALLOW_ORIGINS.split(",") if o.strip()]
        return origins or ["http://localhost:3000", "http://127.0.0.1:3000"]

    def configured_whale_wallets(self) -> list[str]:
        """Parse HELIUS_TRACKED_WALLETS supporting plain addresses or 'address:Label' pairs."""
        wallets: list[str] = []
        for item in self.HELIUS_TRACKED_WALLETS.split(","):
            entry = item.strip()
            if not entry:
                continue
            addr = entry.split(":", 1)[0].strip()
            if addr and addr not in wallets:
                wallets.append(addr)
        return wallets

    def resolve_wallet_label(self, wallet: str) -> str:
        """Return configured label for wallet, or truncated address 'abcd...wxyz'."""
        for item in self.HELIUS_TRACKED_WALLETS.split(","):
            entry = item.strip()
            if ":" in entry:
                addr, label = entry.split(":", 1)
                if addr.strip() == wallet and label.strip():
                    return label.strip()
        if len(wallet) > 10:
            return f"{wallet[:4]}...{wallet[-4:]}"
        return wallet

    def x_list_ids_list(self) -> list[str]:
        return [x.strip() for x in self.X_LIST_IDS.split(",") if x.strip()]

    def vampire_mode(self) -> str:
        raw = str(self.VAMPIRE_ASSESSMENT_MODE or "ADVISORY").strip().upper()
        return raw if raw in ("DISABLED", "ADVISORY", "ENFORCED") else "ADVISORY"

    def ai_directed_volume_mode(self) -> str:
        """Live execution always enforces volume; paper AI_DIRECTED_ENTRY supports ENFORCED/ADVISORY/DISABLED."""
        if self.EXECUTION_MODE != "paper":
            return "ENFORCED"
        raw = str(self.AI_DIRECTED_VOLUME_MODE or "ADVISORY").strip().upper()
        return raw if raw in ("DISABLED", "ADVISORY", "ENFORCED") else "ADVISORY"

    def ai_directed_narrative_mode(self) -> str:
        """Live execution always enforces narrative threshold; paper AI_DIRECTED_ENTRY supports ENFORCED/ADVISORY/DISABLED."""
        if self.EXECUTION_MODE != "paper":
            return "ENFORCED"
        raw = str(self.AI_DIRECTED_NARRATIVE_MODE or "ADVISORY").strip().upper()
        return raw if raw in ("DISABLED", "ADVISORY", "ENFORCED") else "ADVISORY"

    def ai_directed_momentum_mode(self) -> str:
        """Live execution always enforces momentum threshold; paper AI_DIRECTED_ENTRY supports ENFORCED/ADVISORY/DISABLED."""
        if self.EXECUTION_MODE != "paper":
            return "ENFORCED"
        raw = str(self.AI_DIRECTED_MOMENTUM_MODE or "ADVISORY").strip().upper()
        return raw if raw in ("DISABLED", "ADVISORY", "ENFORCED") else "ADVISORY"

    def ai_directed_mc_bounds(self) -> tuple[float, float]:
        """Independent paper-only AI_DIRECTED_ENTRY MC bounds; live/legacy bounds remain unchanged."""
        if self.EXECUTION_MODE != "paper":
            return (self.MIN_MC_USD, self.MAX_MC_USD)
        return (self.AI_DIRECTED_MIN_MC_USD, self.AI_DIRECTED_MAX_MC_USD)

    def effective_daily_max_loss_pct(self) -> Optional[float]:
        """Temporarily disable daily max loss entry halt in paper mode when configured; always enforced in live."""
        if self.EXECUTION_MODE == "paper" and self.PAPER_DISABLE_DAILY_MAX_LOSS_HALT:
            return None
        return self.DAILY_MAX_LOSS_PCT

    def effective_max_entry_price_impact_pct(self) -> Optional[float]:
        """Use explicit MAX_ENTRY_PRICE_IMPACT_PCT if set, else paper experimental 1.5% cap in paper mode."""
        if self.MAX_ENTRY_PRICE_IMPACT_PCT is not None:
            return self.MAX_ENTRY_PRICE_IMPACT_PCT
        if self.EXECUTION_MODE == "paper":
            return self.PAPER_MAX_ENTRY_PRICE_IMPACT_PCT
        return None

    def has_e4a_thresholds(self) -> bool:
        return any(
            v is not None
            for v in (
                self.MAX_BUY_APPROVAL_AGE_SECONDS,
                self.MAX_APPROVAL_PRICE_AGE_SECONDS,
                self.MAX_QUOTE_AGE_SECONDS,
                self.MAX_ACCEPTED_SLIPPAGE_BPS,
                self.effective_max_entry_price_impact_pct(),
                self.MAX_ENTRY_PRICE_DRIFT_PCT,
                self.MAX_NEGATIVE_ENTRY_DRIFT_PCT,
                self.MAX_WORST_CASE_ENTRY_DRIFT_PCT,
            )
        )


def load_config() -> AgentConfig:
    return AgentConfig()
