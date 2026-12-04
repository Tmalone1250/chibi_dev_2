"""Core Pydantic domain models and LangGraph state schema."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional, TypedDict

from pydantic import BaseModel, Field


class FocusState(str, Enum):
    SCANNING = "SCANNING"
    IN_POSITION = "IN_POSITION"
    WATCHING_REENTRY = "WATCHING_REENTRY"


class BreakoutTelemetry(BaseModel):
    score: int = 0
    state: Literal["IGNITION", "COILING", "FORMING", "EXTENDED"] = "FORMING"
    timeframe: str = "5m"
    vol_ratio: float = 0.0
    coil_range_pct: Optional[float] = None
    ema_ext_pct: float = 0.0
    vwap_ext_pct: float = 0.0
    passed_gates: list[str] = Field(default_factory=list)
    failed_gates: list[str] = Field(default_factory=list)
    detected: bool = False


class ScalperSignal(BaseModel):
    eligible: bool = False
    setup_type: str = "NONE"
    rsi_5m: Optional[float] = None
    dist_from_1h_high_pct: Optional[float] = None
    reason: str = ""
    breakout_telemetry: Optional[BreakoutTelemetry] = None


class Leg2Score(BaseModel):
    score: float = 0.0
    buy_absorption_pts: float = 0.0
    volume_accel_pts: float = 0.0
    bounce_structure_pts: float = 0.0
    liquidity_pts: float = 0.0


class CandidateToken(BaseModel):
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
    mint: str
    passed: bool
    reasons: list[str] = Field(default_factory=list)
    transient_error: bool = False
    checked_at: str = ""
    rugcheck_score: Optional[float] = None
    top10_holders_pct: Optional[float] = None
    lp_locked_pct: Optional[float] = None


class EligibilityGateResult(BaseModel):
    gate: str
    category: Literal["MANDATORY", "DISCRETIONARY"]
    mode: Literal["ENFORCED", "ADVISORY", "DISABLED"] = "ENFORCED"
    observed: Any = None
    threshold: Any = None
    status: Literal["PASS", "FAIL", "ADVISORY", "SKIPPED"]
    detail: str = ""


class AlphaDecision(BaseModel):
    mint: str
    symbol: str
    narrative_strength: float = 0.0
    momentum_quality: float = 0.0
    is_copycat_vamp: float = 0.0
    continuation_quality: float = 0.0
    entry_timing_quality: float = 0.0
    exhaustion_risk: float = 0.0
    market_state: Optional[str] = None
    intelligence_revision: Optional[str] = None
    estimated_friction_pct: Optional[float] = None
    action: Literal["BUY", "WATCH", "REJECT"] = "WATCH"
    action_confidence: float = 0.0
    rationale: str = ""
    local_rationale_summary: str = ""
    approved: bool = False
    entry_eligible: bool = False
    entry_reason: str = ""
    from_narrative_cache: bool = False
    assessment_source: Literal[
        "gemini_live", "narrative_cache", "deterministic_fallback", "decision_api_error"
    ] = "gemini_live"
    model_id: Optional[str] = None
    cache_age_seconds: Optional[float] = None
    cache_origin_assessment_id: Optional[str] = None
    assessment_id: Optional[str] = None
    assessed_at: Optional[str] = None
    submitted_questions: Optional[dict[str, Any]] = None
    supplied_context: Optional[dict[str, Any]] = None
    returned_scores: Optional[dict[str, Any]] = None
    eligibility_gates: list[EligibilityGateResult] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    advisory_flags: list[str] = Field(default_factory=list)
    execution_attempted: bool = False
    execution_outcome: str = "NOT_ATTEMPTED"
    local_opportunity_signal: Optional[dict[str, Any]] = None
    reassessment_reason: Optional[str] = None
    vamp_mode: Literal["DISABLED", "ADVISORY", "ENFORCED"] = "ADVISORY"
    vamp_classification: Literal["DISABLED", "CLEAR", "UNVERIFIED_SUSPICION", "SUBSTANTIATED_VAMP"] = "CLEAR"
    vamp_evidence_status: Literal["DISABLED", "NO_COMPARATIVE_EVIDENCE", "SUBSTANTIATED"] = "NO_COMPARATIVE_EVIDENCE"
    vamp_comparison_tokens: list[dict[str, Any]] = Field(default_factory=list)
    low_volume_advisory: bool = False
    setup_type: str = "NONE"
    leg2_score: float = 0.0
    breakout_telemetry: Optional[dict[str, Any]] = None


class ReentryDecision(BaseModel):
    mint: str
    leg_2_momentum: float = 0.0
    is_dead_cat_bounce: float = 1.0
    approved: bool = False
    rationale: str = ""


class PositionAssessment(BaseModel):
    mint: str
    opened_at: str
    symbol: str
    action: Literal["HOLD", "PROTECT", "EXIT", "INSUFFICIENT_EVIDENCE"] = "INSUFFICIENT_EVIDENCE"
    confidence: float = 0.0
    rationale: str = ""
    source: Literal["gemini_live", "deterministic_fallback", "error"] = "error"
    assessed_at: str = ""
    observed_pnl_pct: float = 0.0
    observed_liquidity_usd: Optional[float] = None


class PendingOrder(BaseModel):
    lane: Literal["chart_slot", "whale_slot"] = "chart_slot"
    side: Literal["BUY", "PARTIAL_SELL", "SELL"]
    mint: str
    symbol: str
    pair_address: Optional[str] = None
    dex_id: Optional[str] = None
    amount_atomic: int
    token_decimals: Optional[int] = None
    strategy: str = "SCALPER"
    caller_id: Optional[str] = None
    caller_name: Optional[str] = None
    reason: str = ""
    rationale: str = ""
    entry_confidence: Optional[float] = None
    entry_assessment_source: Optional[str] = None
    entry_assessed_at: Optional[str] = None
    assessment_id: Optional[str] = None
    entry_origin: Literal["AI", "MANUAL"] = "AI"
    exit_origin: Literal["AI", "MANUAL", "PROTECTIVE"] = "AI"
    authorization_origin: Literal[
        "MANUAL_USER", "USER_CONDITIONAL_PROTECTION", "AUTONOMOUS"
    ] = "AUTONOMOUS"
    authorized_protection_id: Optional[str] = None
    authorized_config_version: Optional[int] = None
    management_ownership: Literal["AI_MANAGED", "OPERATOR_MANAGED"] = "AI_MANAGED"
    entry_price_usd: Optional[float] = None
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    trailing_stop_pct: Optional[float] = None
    stop_loss_price_usd: Optional[float] = None
    take_profit_price_usd: Optional[float] = None
    override_strategy_cooldown: bool = False
    cooldown_overridden_reason: Optional[str] = None
    low_volume_advisory: bool = False
    volume_1h_at_entry_usd: Optional[float] = None
    target_state: str = FocusState.IN_POSITION.value
    apply_cooldown: bool = False
    triggering_wallets: list[str] = Field(default_factory=list)
    opened_at: Optional[str] = None
    is_reentry_same_mint: bool = False
    entry_liquidity_usd: float = 0.0
    # E4A approval provenance
    approved_at: Optional[str] = None
    approval_price_native: Optional[float] = None
    approval_price_observed_at: Optional[str] = None
    approval_price_source: Optional[str] = None
    approval_pair_address: Optional[str] = None
    # Monitor valuation & protective timing provenance for exits
    monitor_tick_id: Optional[str] = None
    monitor_sol_value: Optional[float] = None
    price_source: Optional[str] = None
    breach_observed_at: Optional[str] = None
    decision_at: Optional[str] = None
    queued_at: Optional[str] = None


class ActivePosition(BaseModel):
    slot: Literal["chart_slot", "whale_slot"] = "chart_slot"
    mint: str
    symbol: str
    pair_address: Optional[str] = None
    dex_id: Optional[str] = None
    pool_identity_status: Literal["PINNED", "UNKNOWN"] = "UNKNOWN"
    strategy: str = "SCALPER"
    caller_id: Optional[str] = None
    caller_name: Optional[str] = None
    triggering_wallets: list[str] = Field(default_factory=list)
    opened_at: str
    token_amount: int = 0
    reference_token_amount: int = 0
    token_decimals: int = 6
    entry_sol: float = 0.0
    initial_entry_sol: float = 0.0
    remaining_cost_basis_sol: float = 0.0
    entry_fee_sol: Optional[float] = None
    accumulated_fees_sol: float = 0.0
    fee_accounting_status: Literal["PAPER_ASSUMED", "OBSERVED", "UNKNOWN"] = "UNKNOWN"
    partial_tp_taken: bool = False
    realized_partial_pnl_sol: float = 0.0
    current_sol_value: float = 0.0
    peak_sol_value: float = 0.0
    mfe_pct: float = 0.0
    mae_pct: float = 0.0
    breakeven_armed: bool = False
    trail_armed: bool = False
    effective_hard_stop_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    trailing_stop_pct: Optional[float] = None
    stop_loss_price_usd: Optional[float] = None
    take_profit_price_usd: Optional[float] = None
    entry_price_usd: Optional[float] = None
    current_price_usd: Optional[float] = None
    entry_origin: Literal["AI", "MANUAL"] = "AI"
    management_ownership: Literal["AI_MANAGED", "OPERATOR_MANAGED"] = "AI_MANAGED"
    ownership_version: int = 1
    entry_rationale: str = ""
    entry_confidence: Optional[float] = None
    entry_assessment_source: Optional[str] = None
    entry_assessed_at: Optional[str] = None
    assessment_id: Optional[str] = None
    confidence_band: Optional[str] = None
    pending_exit_reason: Optional[str] = None
    last_ai_assessment: Optional[dict[str, Any]] = None
    entry_liquidity_usd: float = 0.0
    last_liquidity_usd: Optional[float] = None
    last_5m_buy_ratio: Optional[float] = None
    last_5m_sell_ratio: Optional[float] = None
    exodus_confirm_ticks: int = 0
    exodus_last_tick_ts: Optional[float] = None
    whale_shadow_exit_flag: bool = False
    # Re-entry watch fields
    reentry_count: int = 0
    retrace_low_sol: Optional[float] = None
    run_peak_sol: Optional[float] = None
    watch_started_at: Optional[str] = None


class WatchlistEntry(BaseModel):
    mint: str
    symbol: str
    pair_address: str = ""
    dex_id: Optional[str] = None
    added_at: str
    safety_passed: bool = False
    safety_checked_at: Optional[str] = None
    entry_liquidity_usd: float = 0.0
    peak_mc: float = 0.0
    low_mc: float = 0.0
    leg2_score: float = 0.0
    leg2_breakdown: Optional[dict[str, Any]] = None
    vamp_strikes: int = 0
    rsi_5m: Optional[float] = None
    setup_type: str = "NONE"
    scalper_eligible: bool = False
    dist_from_1h_high_pct: Optional[float] = None
    discovery_source: str = "DEXSCREENER"
    jup_organic_score: Optional[float] = None
    jup_meta: Optional[dict[str, Any]] = None
    last_evaluated_at: Optional[str] = None
    latest_scores: Optional[dict[str, Any]] = None
    candidate: dict[str, Any] = Field(default_factory=dict)


class AgentGraphState(TypedDict, total=False):
    focus_state: str
    sol_balance: float
    daily_start_sol: float
    daily_pnl_sol: float
    active_position: Optional[dict[str, Any]]
    whale_position: Optional[dict[str, Any]]
    chart_positions: list[dict[str, Any]]
    whale_positions: list[dict[str, Any]]
    raw_candidates: list[dict[str, Any]]
    safe_candidates: list[dict[str, Any]]
    pending_order: Optional[dict[str, Any]]
    last_decision_rationale: str
    halted_daily_loss: bool
    _hard_stop_already_executed: bool
    monitor_tick_id: str
    monitor_scheduled_at: str
    monitor_started_at: str
    monitor_inter_tick_interval_s: Optional[float]
    monitor_scheduling_drift_s: Optional[float]
    defer_ai_assessment: bool
    due_ai_contexts: list[Any]
