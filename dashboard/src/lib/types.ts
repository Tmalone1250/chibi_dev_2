export type FocusState = "SCANNING" | "IN_POSITION" | "WATCHING_REENTRY" | string;

export interface BreakoutTelemetry {
  score: number;
  state: "IGNITION" | "COILING" | "FORMING" | "EXTENDED" | string;
  timeframe: string;
  vol_ratio: number;
  coil_range_pct: number | null;
  ema_ext_pct: number;
  vwap_ext_pct: number;
  passed_gates: string[];
  failed_gates: string[];
  detected: boolean;
}

export interface PositionAssessmentSnapshot {
  mint: string;
  opened_at: string;
  symbol: string;
  action: "HOLD" | "PROTECT" | "EXIT" | "INSUFFICIENT_EVIDENCE" | string;
  confidence: number;
  rationale: string;
  source: "gemini_live" | "deterministic_fallback" | "error" | string;
  assessed_at: string;
  observed_pnl_pct: number;
  observed_liquidity_usd: number | null;
}

export interface LiveJupiterPnl {
  lifecycle_id?: string | null;
  opened_at?: string | null;
  pair_address?: string | null;
  dex_id?: string | null;
  slot: "chart_slot" | "whale_slot" | string;
  mint: string;
  symbol: string;
  strategy: string;
  triggering_wallets: string[];
  entry_sol: number;
  initial_entry_sol: number;
  remaining_cost_basis_sol: number;
  partial_tp_taken: boolean;
  realized_partial_pnl_sol: number;
  current_sol_value: number;
  peak_sol_value: number;
  pnl_sol: number;
  pnl_pct: number;
  mfe_pct?: number | null;
  mae_pct?: number | null;
  breakeven_armed: boolean;
  trail_armed: boolean;
  effective_hard_stop_pct?: number | null;
  take_profit_pct?: number | null;
  trailing_stop_pct?: number | null;
  stop_loss_price_usd?: number | null;
  take_profit_price_usd?: number | null;
  token_amount?: number;
  token_decimals?: number;
  entry_price_usd?: number | null;
  current_price_usd?: number | null;
  entry_origin?: "AI" | "MANUAL" | string;
  management_ownership?: "AI_MANAGED" | "OPERATOR_MANAGED" | string;
  ownership_version?: number;
  entry_rationale?: string;
  entry_confidence?: number | null;
  pending_exit_reason?: string | null;
  last_ai_assessment?: PositionAssessmentSnapshot | null;
  retrace_low_sol: number | null;
  run_peak_sol: number | null;
  watch_started_at: string | null;
  last_5m_buy_ratio: number | null;
  last_5m_sell_ratio: number | null;
  last_liquidity_usd: number | null;
}

export interface EligibilityGateResult {
  gate: string;
  category: "MANDATORY" | "DISCRETIONARY" | string;
  mode: "ENFORCED" | "ADVISORY" | "DISABLED" | string;
  observed: unknown;
  threshold: unknown;
  status: "PASS" | "FAIL" | "ADVISORY" | "SKIPPED" | string;
  detail: string;
}

export interface WatchlistSlot {
  mint: string;
  symbol: string;
  pair_address: string;
  added_at: string;
  safety_passed: boolean;
  market_cap_usd: number;
  liquidity_usd: number;
  peak_mc: number;
  low_mc: number;
  leg2_score: number;
  vamp_strikes: number;
  rsi_5m: number | null;
  setup_type: string;
  scalper_eligible: boolean;
  entry_eligible?: boolean;
  entry_reason?: string;
  dist_from_1h_high_pct: number | null;
  discovery_source: string;
  jup_organic_score: number | null;
  market_state?: string | null;
  market_state_summary?: Record<string, unknown> | null;
  intelligence_revision?: string | null;
  x_mentions: number;
  whale_buys: number;
  status: "APPROVED" | "READY" | "SOAKING" | "BLOCKED" | string;
  time_in_slot_seconds: number;
  time_in_slot_minutes: number;
  last_evaluated_at: string | null;
  scores: {
    narrative_strength?: number;
    momentum_quality?: number;
    is_copycat_vamp?: number;
    vamp_mode?: "DISABLED" | "ADVISORY" | "ENFORCED" | string;
    vamp_classification?: "DISABLED" | "CLEAR" | "UNVERIFIED_SUSPICION" | "SUBSTANTIATED_VAMP" | string;
    vamp_evidence_status?: "DISABLED" | "NO_COMPARATIVE_EVIDENCE" | "SUBSTANTIATED" | string;
    from_narrative_cache?: boolean;
    assessment_source?: "gemini_live" | "narrative_cache" | "deterministic_fallback" | "decision_api_error" | string;
    model_id?: string | null;
    cache_age_seconds?: number | null;
    assessment_id?: string | null;
    assessed_at?: string | null;
    action?: string;
    action_confidence?: number;
    approved?: boolean;
    entry_eligible?: boolean;
    entry_reason?: string;
    rationale?: string;
    local_rationale_summary?: string;
    submitted_questions?: Record<string, unknown> | null;
    supplied_context?: Record<string, unknown> | null;
    returned_scores?: Record<string, unknown> | null;
    eligibility_gates?: EligibilityGateResult[];
    blocking_reasons?: string[];
    advisory_flags?: string[];
    execution_attempted?: boolean;
    execution_outcome?: string;
    local_opportunity_signal?: {
      signal?: string;
      score?: number;
      buy_ratio_5m?: number;
      vol_accel_x?: number;
      is_model_decision?: boolean;
    } | null;
    reassessment_reason?: string | null;
  } | null;
  breakout_telemetry: BreakoutTelemetry | null;
}

export interface DecisionLogEntry {
  timestamp: string;
  mint: string;
  symbol: string;
  phase: string;
  action: string;
  confidence: number | null;
  scores?: Record<string, unknown>;
  rationale: string;
}

export interface WhaleSignal {
  mint: string;
  buy_count: number;
  unique_whales: number;
  total_sol_spent: number;
  sell_count: number;
  last_seen_utc: string;
  agent_status: string | null;
  agent_reason: string | null;
  breakout_telemetry: BreakoutTelemetry | null;
}

export interface WhaleEvent {
  signature: string;
  wallet: string;
  wallet_label: string;
  mint: string;
  side: "BUY" | "SELL";
  sol_amount: number;
  token_amount: number;
  timestamp_utc: string;
}

export interface WhaleRosterEntry {
  wallet: string;
  wallet_label: string;
  buys_24h: number;
  sells_24h: number;
  sol_volume_24h: number;
  last_side: string | null;
  last_mint: string | null;
  last_sol: number | null;
  last_active_utc: string | null;
}

export interface WhaleTrade {
  mint: string;
  symbol: string;
  strategy: string;
  triggering_wallets: string[];
  entry_sol: number | null;
  exit_sol: number;
  pnl_sol: number | null;
  pnl_pct: number | null;
  partial_tp_taken: boolean;
  hold_seconds: number;
  reason: string;
  timestamp: string;
  is_open?: boolean;
}

export interface WhaleDiscovery {
  enabled: boolean;
  tracked_wallet_count: number;
  active_whale_mints: number;
  events_today: number;
  total_sol_volume_today: number;
  active_signals: WhaleSignal[];
  recent_events: WhaleEvent[];
  roster: WhaleRosterEntry[];
  whale_trades: WhaleTrade[];
  whale_stats: {
    total_trades: number;
    wins: number;
    losses: number;
    win_rate_pct: number;
    total_pnl_sol: number;
    avg_hold_seconds: number;
  };
}

export interface ClosedTrade {
  id: number | string;
  timestamp: string;
  opened_at: string;
  mode: string;
  side: string;
  mint: string;
  symbol: string;
  strategy: string;
  entry_origin?: "AI" | "MANUAL" | string;
  exit_origin?: "AI" | "MANUAL" | "PROTECTIVE" | string;
  exit_category?: "PROTECTIVE" | "AI_DISCRETIONARY" | "MANUAL" | string;
  attribution?: string;
  mixed_management?: boolean;
  cooldown_overridden?: boolean;
  cooldown_override_reason?: string | null;
  entry_sol: number | null;
  exit_sol: number;
  pnl_sol: number | null;
  pnl_pct: number | null;
  net_pnl_known: boolean;
  fee_accounting_status: string;
  partial_tp_taken: boolean;
  hold_seconds: number;
  reason: string;
}

export interface ClosedTradesSummary {
  total_trades: number;
  known_trades?: number;
  unknown_trades?: number;
  wins: number;
  losses: number;
  win_rate_pct: number | null;
  win_rate_basis?: string;
  net_pnl_sol: number | null;
}

export type OperatingMode = "AUTO" | "ASSISTED" | "MANUAL";

export interface ConditionalOrder {
  order_id: string;
  idempotency_key: string | null;
  mint: string;
  symbol: string;
  pair_address: string | null;
  dex_id: string | null;
  side: "BUY" | "SELL" | string;
  order_type: "LIMIT_BUY" | "LIMIT_SELL" | "STOP_LOSS" | "TAKE_PROFIT" | "TRAILING_STOP" | string;
  amount_sol: number | null;
  token_amount: number | null;
  sell_pct: number | null;
  trigger_price_usd: number | null;
  limit_price_usd: number | null;
  trailing_pct: number | null;
  peak_price_usd: number | null;
  reserved_sol: number;
  reserved_tokens: number;
  status: "PENDING" | "TRIGGERED" | "AWAITING_QUOTE" | "EXECUTING" | "FILLED" | "CANCELLED" | "REJECTED" | string;
  position_opened_at: string | null;
  protection?: Record<string, unknown>;
  error_detail: string | null;
  created_at: string;
  updated_at: string;
}

export interface AssistedProposal {
  proposal_id: string;
  mint: string;
  symbol: string;
  pair_address: string | null;
  dex_id: string | null;
  amount_sol: number;
  strategy: string;
  confidence: number | null;
  rationale: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface OperatorAuditEntry {
  id: number;
  timestamp_utc: string;
  action: string;
  mint: string | null;
  order_id: string | null;
  detail: string;
  idempotency_key: string | null;
}

export interface CooldownDetail {
  mint: string;
  created_at?: string | null;
  expires_at: string;
  reason: string;
  remaining_seconds?: number;
  override_eligible?: boolean;
  advisory_non_blocking?: boolean;
  category?: "STRATEGY" | "SAFETY_VETO" | "ADVISORY_VAMP" | string;
}

export interface TerminalStatePayload {
  operating_mode: OperatingMode;
  execution_mode: string;
  capital: {
    sol_balance: number;
    reserved_sol: number;
    conditional_reserved_sol: number;
    inflight_reserved_sol: number;
    available_sol: number;
  };
  pending_orders: ConditionalOrder[];
  assisted_proposals: AssistedProposal[];
  active_cooldowns?: CooldownDetail[];
  audit_log: OperatorAuditEntry[];
  ai_only_summary: ClosedTradesSummary;
  combined_summary: ClosedTradesSummary;
  risk_floors: {
    hard_stop_loss_pct: number;
    max_chart_positions: number;
    max_open_positions: number;
    paper_tx_fee_sol: number;
    default_trade_size_sol: number;
  };
}

export interface QuotePreviewPayload {
  side: "BUY" | "SELL";
  mint: string;
  symbol: string;
  pair_address: string | null;
  dex_id: string | null;
  amount_sol?: number;
  estimated_out_atomic?: number;
  estimated_tokens?: number;
  sell_token_atomic?: number;
  sell_tokens?: number;
  token_decimals: number;
  estimated_sol?: number;
  estimated_net_sol?: number;
  price_usd: number | null;
  liquidity_usd: number;
  market_cap_usd: number;
  price_impact_pct: number;
  slippage_bps: number;
  estimated_fee_sol: number;
  router: string;
  safety_passed: boolean;
  safety_reasons: string[];
  cooldown?: CooldownDetail | null;
  quoted_at: string;
  expires_at: string;
}

export interface CandlePoint {
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface TradeMarker {
  id: number;
  timestamp: string;
  side: string;
  sol_value: number;
  pnl_sol: number | null;
  reason: string;
  entry_origin: string;
  exit_origin: string;
}

export interface CandlesResponse {
  pair_address: string;
  timeframe: "1m" | "5m" | "15m";
  source: string;
  stale: boolean;
  last_ok_at: number | null;
  error: string | null;
  candles: CandlePoint[];
  trade_markers: TradeMarker[];
}

export interface DiscoveryFunnelStats {
  unique_mints_encountered: number;
  observation_eligible: number;
  tracked_candidates: number;
  ai_assessed_candidates: number;
  approved_entries: number;
  executed_trades: number;
  top_attrition_reasons?: Array<{
    stage: string;
    disposition: string;
    reason: string;
    unique_mints: number;
    total_events: number;
  }>;
  observation_config?: {
    obs_min_mc_usd: number;
    obs_max_mc_usd: number;
    obs_min_liq_usd: number;
    max_tracked_candidates: number;
    ai_candidate_batch_size: number;
  };
}

export interface TelemetryPayload {
  focus_state: FocusState;
  operating_mode?: OperatingMode;
  execution_mode: "paper" | "live" | string;
  hunting_lane: string;
  vampire_assessment_mode?: "DISABLED" | "ADVISORY" | "ENFORCED" | string;
  discovery_funnel?: DiscoveryFunnelStats;
  pending_orders_count?: number;
  pending_proposals_count?: number;
  enabled_chart_strategies?: string[];
  entry_mode?: "GEMINI_AUTONOMOUS_ENTRY" | "AI_DIRECTED_ENTRY" | "LEGACY_DETERMINISTIC" | string;
  intelligence_revision?: string | null;
  paper_max_entry_price_impact_pct?: number | null;
  gemini_autonomous_entry_enabled?: boolean;
  gemini_autonomous_min_confidence?: number;
  gemini_autonomous_min_liquidity_usd?: number;
  ai_directed_entry_enabled?: boolean;
  ai_directed_min_confidence?: number;
  ai_directed_min_mc_usd?: number;
  ai_directed_max_mc_usd?: number;
  ai_directed_volume_mode?: "ENFORCED" | "ADVISORY" | "DISABLED" | string;
  ai_directed_narrative_mode?: "ENFORCED" | "ADVISORY" | "DISABLED" | string;
  ai_directed_momentum_mode?: "ENFORCED" | "ADVISORY" | "DISABLED" | string;
  active_mint: string | null;
  active_symbol: string | null;
  chart_positions: LiveJupiterPnl[];
  whale_positions: LiveJupiterPnl[];
  active_positions: LiveJupiterPnl[];
  max_chart_positions: number;
  max_whale_positions: number;
  active_watchlist: WatchlistSlot[];
  x_discovery?: {
    enabled: boolean;
    tweets_today: number;
    daily_cap: number;
    active_signal_mints: number;
    last_poll_utc: string | null;
  };
  whale_discovery?: WhaleDiscovery;
  live_jupiter_pnl: LiveJupiterPnl | null;
  sol_balance: number;
  daily_pnl_sol: number;
  daily_max_loss_hit: boolean;
  latest_decision_1_rationale: string;
  decision_1_rationales?: DecisionLogEntry[];
  recent_trades: ClosedTrade[];
  closed_trades_summary?: ClosedTradesSummary;
  ai_only_closed_trades_summary?: ClosedTradesSummary;
  active_cooldowns: Array<{ mint: string; expires_at: string; reason: string }>;
  provider_telemetry?: {
    birdeye?: {
      enabled: boolean;
      configured: boolean;
      requests_total: number;
      cache_hits: number;
      dedup_hits: number;
      http_429_count: number;
      active_backoff: boolean;
      backoff_remaining_seconds: number;
      cu_used_month: number;
      cu_monthly_budget: number;
      cu_budget_pct: number;
      cu_hard_stopped: boolean;
      ws_enabled: boolean;
      ws_connected: boolean;
      ws_status: string;
    } | null;
    geckoterminal?: {
      requests_last_60s: number;
      max_requests_per_window: number;
      http_429_count: number;
      active_backoff: boolean;
      backoff_remaining_seconds: number;
      enrichment_queue_depth: number;
    } | null;
    gemini_decisions?: Record<string, unknown> | null;
  } | null;
  updated_at: string;
}

export interface TelemetryErrorPayload {
  detail?: string;
  code?: string;
}

export interface InsiderScanCandidate {
  wallet: string;
  wallet_label: string;
  total_sol_spent: number;
  buy_count: number;
  first_buy_ts: number;
  first_buy_utc: string;
  mins_before_breakout: number;
  already_in_roster: boolean;
  gmgn_url: string;
  solscan_url: string;
}

export interface InsiderScanResult {
  mint: string;
  symbol: string;
  pool_address: string;
  breakout_ts: number;
  breakout_utc: string;
  lookback_mins: number;
  min_sol: number;
  pages_scanned: number;
  total_candidates: number;
  candidates: InsiderScanCandidate[];
}
