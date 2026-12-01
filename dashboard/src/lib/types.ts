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
    action?: string;
    action_confidence?: number;
    approved?: boolean;
    entry_eligible?: boolean;
    entry_reason?: string;
    rationale?: string;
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

export interface TelemetryPayload {
  focus_state: FocusState;
  execution_mode: "paper" | "live" | string;
  hunting_lane: string;
  enabled_chart_strategies?: string[];
  ai_directed_entry_enabled?: boolean;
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
  active_cooldowns: Array<{ mint: string; expires_at: string; reason: string }>;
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
