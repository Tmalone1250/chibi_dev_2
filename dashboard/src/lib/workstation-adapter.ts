/**
 * Pure presentation adapter converting reconstructed /api/telemetry payloads
 * into the CHIBI Workstation view model without fabricating missing fields.
 */

import type {
  ClosedTrade,
  DiscoveryFunnelStats,
  EligibilityGateResult,
  LiveJupiterPnl,
  PositionAssessmentSnapshot,
  TelemetryPayload,
  WatchlistSlot,
} from "./types";

export interface DecisionInspectorData {
  assessmentId: string | null;
  assessedAt: string | null;
  modelId: string | null;
  assessmentSource: string | null;
  cacheAgeSeconds: number | null;
  narrativeStrength: number | null;
  momentumQuality: number | null;
  continuationQuality: number | null;
  entryTimingQuality: number | null;
  exhaustionRisk: number | null;
  marketState: string | null;
  estimatedFrictionPct: number | null;
  vampScore: number | null;
  vampClassification: string | null;
  returnedScores: Record<string, unknown> | null;
  submittedQuestions: Record<string, unknown> | null;
  suppliedContext: Record<string, unknown> | null;
  localRationaleSummary: string | null;
  eligibilityGates: EligibilityGateResult[];
  blockingReasons: string[];
  advisoryFlags: string[];
  executionAttempted: boolean;
  executionOutcome: string | null;
  localOpportunitySignal: {
    signal: string;
    score: number | null;
    buyRatio5m: number | null;
    volAccelX: number | null;
  } | null;
  reassessmentReason: string | null;
}

export interface WorkstationPosition {
  id: string;
  idCollision: boolean;
  slot: string;
  laneLabel: "Chart" | "Whale";
  strategy: string;
  mint: string;
  symbol: string;
  pairAddress: string | null;
  dexId: string | null;
  entrySol: number | null;
  remainingBasisSol: number | null;
  markedValueSol: number | null;
  peakValueSol: number | null;
  markedPnlSol: number | null;
  markedPnlPct: number | null;
  partialTpTaken: boolean;
  realizedPartialPnlSol: number | null;
  breakevenArmed: boolean;
  trailArmed: boolean;
  effectiveHardStopPct: number | null;
  pendingExitReason: string | null;
  lastAiAssessment: PositionAssessmentSnapshot | null;
  openedAt: string | null;
  watchingReentry: boolean;
  watchStartedAt: string | null;
  lastLiquidityUsd: number | null;
  last5mBuyRatio: number | null;
  last5mSellRatio: number | null;
  triggeringWallets: string[];
}

export interface WorkstationCandidate {
  mint: string;
  symbol: string;
  pairAddress: string | null;
  discoverySource: string;
  marketCapUsd: number | null;
  liquidityUsd: number | null;
  status: string;
  safetyPassed: boolean;
  timeInSlotSeconds: number;
  timeInSlotMinutes: number;
  lastEvaluatedAt: string | null;
  entryEligible: boolean;
  entryReason: string;
  action: string | null;
  actionConfidence: number | null;
  approved: boolean;
  rationale: string | null;
  vampStrikes: number;
  vampScore: number | null;
  vampClassification: string | null;
  vampEvidenceStatus: string | null;
  fromNarrativeCache: boolean;
  marketState: string | null;
  marketStateSummary: Record<string, unknown> | null;
  inspector: DecisionInspectorData | null;
  // Retained purely for optional expandable diagnostics
  legacySetupType: string;
  legacyLeg2Score: number | null;
  legacyBreakoutScore: number | null;
  legacyBreakoutState: string | null;
}

export interface WorkstationDecisionItem {
  id: string;
  timestamp: string;
  symbol: string;
  mint: string;
  phase: string;
  action: string;
  confidence: number | null;
  approved: boolean | null;
  entryReason: string | null;
  rationale: string;
  kind: "ai_decision" | "gate_or_error";
  inspector: DecisionInspectorData | null;
}

export interface WorkstationPerformanceSummary {
  totalTrades: number;
  knownTrades: number;
  unknownTrades: number;
  wins: number;
  losses: number;
  winRatePct: number | null;
  netPnlSol: number | null;
  scopeLabel: string;
}

export interface WorkstationViewModel {
  executionMode: string;
  focusState: string;
  huntingLane: string;
  enabledChartStrategies: string[];
  entryMode: string;
  geminiAutonomousEntryEnabled: boolean;
  geminiAutonomousMinLiquidityUsd: number | null;
  aiDirectedEntryEnabled: boolean;
  aiDirectedMinConfidence: number | null;
  snapshotUpdatedAt: string;
  cashSol: number;
  exposureSol: number | null;
  indicativeMarkEquitySol: number | null;
  equityCoverageNote: string;
  dailyPnlSol: number;
  dailyMaxLossHit: boolean;
  chartOpenCount: number;
  whaleOpenCount: number;
  maxChartPositions: number;
  maxWhalePositions: number;
  positions: WorkstationPosition[];
  candidates: WorkstationCandidate[];
  decisions: WorkstationDecisionItem[];
  latestRationale: string;
  closedTrades: ClosedTrade[];
  performance: WorkstationPerformanceSummary;
  activeCooldowns: Array<{ mint: string; expires_at: string; reason: string }>;
  discoveryFunnel: DiscoveryFunnelStats | null;
  providerTelemetry: TelemetryPayload["provider_telemetry"] | null;
  xDiscovery: TelemetryPayload["x_discovery"] | null;
  whaleDiscovery: TelemetryPayload["whale_discovery"] | null;
}

function isPositiveFinite(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v) && v > 0;
}

function isFiniteNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function asRecord(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function extractInspector(sc: Record<string, unknown> | null | undefined): DecisionInspectorData | null {
  if (!sc || Object.keys(sc).length === 0) return null;
  const rawGates = Array.isArray(sc.eligibility_gates) ? sc.eligibility_gates : [];
  const eligibilityGates: EligibilityGateResult[] = rawGates
    .map((g) => asRecord(g))
    .filter((g): g is Record<string, unknown> => g !== null)
    .map((g) => ({
      gate: String(g.gate ?? "unknown"),
      category: String(g.category ?? "MANDATORY"),
      mode: String(g.mode ?? "ENFORCED"),
      observed: g.observed ?? null,
      threshold: g.threshold ?? null,
      status: String(g.status ?? "SKIPPED"),
      detail: String(g.detail ?? ""),
    }));
  const blockingReasons = Array.isArray(sc.blocking_reasons)
    ? sc.blocking_reasons.map((x) => String(x))
    : [];
  const advisoryFlags = Array.isArray(sc.advisory_flags)
    ? sc.advisory_flags.map((x) => String(x))
    : [];
  const rawSource = typeof sc.assessment_source === "string" && sc.assessment_source
    ? sc.assessment_source
    : sc.from_narrative_cache
      ? "narrative_cache"
      : typeof sc.assessment_id === "string" && sc.assessment_id.startsWith("fb-")
        ? "deterministic_fallback"
        : null;
  return {
    assessmentId: typeof sc.assessment_id === "string" ? sc.assessment_id : null,
    assessedAt: typeof sc.assessed_at === "string" ? sc.assessed_at : null,
    modelId: typeof sc.model_id === "string" ? sc.model_id : null,
    assessmentSource: rawSource,
    cacheAgeSeconds: isFiniteNum(sc.cache_age_seconds) ? sc.cache_age_seconds : null,
    narrativeStrength: isFiniteNum(sc.narrative_strength) ? sc.narrative_strength : null,
    momentumQuality: isFiniteNum(sc.momentum_quality) ? sc.momentum_quality : null,
    continuationQuality: isFiniteNum(sc.continuation_quality) ? sc.continuation_quality : null,
    entryTimingQuality: isFiniteNum(sc.entry_timing_quality) ? sc.entry_timing_quality : null,
    exhaustionRisk: isFiniteNum(sc.exhaustion_risk) ? sc.exhaustion_risk : null,
    marketState: typeof sc.market_state === "string" ? sc.market_state : null,
    estimatedFrictionPct: isFiniteNum(sc.estimated_friction_pct) ? sc.estimated_friction_pct : null,
    vampScore: isFiniteNum(sc.is_copycat_vamp) ? sc.is_copycat_vamp : null,
    vampClassification: typeof sc.vamp_classification === "string" ? sc.vamp_classification : null,
    returnedScores: asRecord(sc.returned_scores),
    submittedQuestions: asRecord(sc.submitted_questions),
    suppliedContext: asRecord(sc.supplied_context),
    localRationaleSummary:
      typeof sc.local_rationale_summary === "string" && sc.local_rationale_summary
        ? sc.local_rationale_summary
        : typeof sc.rationale === "string" && sc.rationale
          ? sc.rationale
          : null,
    eligibilityGates,
    blockingReasons,
    advisoryFlags,
    executionAttempted: Boolean(sc.execution_attempted),
    executionOutcome: typeof sc.execution_outcome === "string" ? sc.execution_outcome : null,
    localOpportunitySignal: (() => {
      const sig = asRecord(sc.local_opportunity_signal);
      if (!sig) return null;
      return {
        signal: String(sig.signal ?? "UNKNOWN"),
        score: isFiniteNum(sig.score) ? sig.score : null,
        buyRatio5m: isFiniteNum(sig.buy_ratio_5m) ? sig.buy_ratio_5m : null,
        volAccelX: isFiniteNum(sig.vol_accel_x) ? sig.vol_accel_x : null,
      };
    })(),
    reassessmentReason:
      typeof sc.reassessment_reason === "string" && sc.reassessment_reason
        ? sc.reassessment_reason
        : null,
  };
}

function buildStablePositionId(raw: LiveJupiterPnl): string {
  if (raw.lifecycle_id && raw.lifecycle_id.trim()) {
    return raw.lifecycle_id.trim();
  }
  const slot = (raw.slot || "chart_slot").trim();
  const mint = (raw.mint || "").trim();
  const opened = (raw.opened_at || raw.watch_started_at || "active").trim();
  return `${slot}:${mint}:${opened}`;
}

function collectUniqueRawPositions(payload: TelemetryPayload): LiveJupiterPnl[] {
  const source: LiveJupiterPnl[] =
    Array.isArray(payload.active_positions) && payload.active_positions.length > 0
      ? payload.active_positions
      : [
          ...(Array.isArray(payload.chart_positions) ? payload.chart_positions : []),
          ...(Array.isArray(payload.whale_positions) ? payload.whale_positions : []),
        ];

  // Deduplicate exact (slot, mint, opened_at) duplicates only; preserve distinct lifecycles
  const seen = new Set<string>();
  const unique: LiveJupiterPnl[] = [];
  for (const row of source) {
    if (!row || !row.mint) continue;
    const key = buildStablePositionId(row);
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(row);
  }
  return unique;
}

export function adaptTelemetryToWorkstation(payload: TelemetryPayload): WorkstationViewModel {
  const rawPositions = collectUniqueRawPositions(payload);

  const idCounts = new Map<string, number>();
  for (const raw of rawPositions) {
    const id = buildStablePositionId(raw);
    idCounts.set(id, (idCounts.get(id) ?? 0) + 1);
  }

  const positions: WorkstationPosition[] = rawPositions.map((raw) => {
    const id = buildStablePositionId(raw);
    const isWhale = raw.slot === "whale_slot" || raw.strategy?.toUpperCase() === "WHALE_SCALP";
    const entrySol = isPositiveFinite(raw.entry_sol) ? raw.entry_sol : null;
    const remBasis = isPositiveFinite(raw.remaining_cost_basis_sol)
      ? raw.remaining_cost_basis_sol
      : entrySol;
    // Backend initializes current_sol_value to 0.0 when unavailable; treat <= 0 as unavailable mark
    const markedValueSol = isPositiveFinite(raw.current_sol_value) ? raw.current_sol_value : null;
    const peakValueSol = isPositiveFinite(raw.peak_sol_value) ? raw.peak_sol_value : null;

    let markedPnlSol: number | null = null;
    let markedPnlPct: number | null = null;
    if (markedValueSol !== null && remBasis !== null && remBasis > 0) {
      markedPnlSol = isFiniteNum(raw.pnl_sol) ? raw.pnl_sol : markedValueSol - remBasis;
      markedPnlPct = isFiniteNum(raw.pnl_pct) ? raw.pnl_pct : ((markedValueSol - remBasis) / remBasis) * 100;
    }

    return {
      id,
      idCollision: (idCounts.get(id) ?? 0) > 1,
      slot: raw.slot || "chart_slot",
      laneLabel: isWhale ? "Whale" : "Chart",
      strategy: raw.strategy || (isWhale ? "WHALE_SCALP" : "SCALPER"),
      mint: raw.mint,
      symbol: raw.symbol || "UNKNOWN",
      pairAddress: raw.pair_address || null,
      dexId: raw.dex_id || null,
      entrySol,
      remainingBasisSol: remBasis,
      markedValueSol,
      peakValueSol,
      markedPnlSol,
      markedPnlPct,
      partialTpTaken: Boolean(raw.partial_tp_taken),
      realizedPartialPnlSol: isFiniteNum(raw.realized_partial_pnl_sol)
        ? raw.realized_partial_pnl_sol
        : null,
      breakevenArmed: Boolean(raw.breakeven_armed),
      trailArmed: Boolean(raw.trail_armed),
      effectiveHardStopPct: isFiniteNum(raw.effective_hard_stop_pct)
        ? raw.effective_hard_stop_pct
        : null,
      pendingExitReason: raw.pending_exit_reason || null,
      lastAiAssessment: raw.last_ai_assessment ?? null,
      openedAt: raw.opened_at || null,
      watchingReentry: Boolean(raw.watch_started_at),
      watchStartedAt: raw.watch_started_at || null,
      lastLiquidityUsd: isPositiveFinite(raw.last_liquidity_usd) ? raw.last_liquidity_usd : null,
      last5mBuyRatio: isFiniteNum(raw.last_5m_buy_ratio) ? raw.last_5m_buy_ratio : null,
      last5mSellRatio: isFiniteNum(raw.last_5m_sell_ratio) ? raw.last_5m_sell_ratio : null,
      triggeringWallets: Array.isArray(raw.triggering_wallets) ? raw.triggering_wallets : [],
    };
  });

  const openHoldingPositions = positions.filter((p) => !p.watchingReentry);
  const chartOpenCount = openHoldingPositions.filter((p) => p.laneLabel === "Chart").length;
  const whaleOpenCount = openHoldingPositions.filter((p) => p.laneLabel === "Whale").length;

  // Exposure: remaining invested basis of unique open positions, only when complete
  let exposureSol: number | null = 0;
  for (const pos of openHoldingPositions) {
    if (pos.remainingBasisSol === null) {
      exposureSol = null;
      break;
    }
    exposureSol += pos.remainingBasisSol;
  }

  // Indicative mark equity: cash + marked values of open positions (never labeled as executable net quote)
  const cashSol = payload.sol_balance;
  let indicativeMarkEquitySol: number | null = cashSol;
  let equityCoverageNote = "Cash only (0 open)";
  if (openHoldingPositions.length > 0) {
    let validMarks = 0;
    let markSum = 0;
    for (const pos of openHoldingPositions) {
      if (pos.markedValueSol !== null) {
        validMarks += 1;
        markSum += pos.markedValueSol;
      }
    }
    if (validMarks === openHoldingPositions.length) {
      indicativeMarkEquitySol = cashSol + markSum;
      equityCoverageNote = `Indicative mark (${validMarks}/${openHoldingPositions.length} open; excludes exit fees)`;
    } else {
      indicativeMarkEquitySol = null;
      equityCoverageNote = `Unavailable (${validMarks}/${openHoldingPositions.length} marked)`;
    }
  }

  const candidates: WorkstationCandidate[] = (payload.active_watchlist ?? []).map((w: WatchlistSlot) => {
    const entryEligible = Boolean(w.entry_eligible ?? w.scores?.entry_eligible ?? false);
    const entryReason =
      w.entry_reason ||
      w.scores?.entry_reason ||
      (w.scores?.approved
        ? "APPROVED"
        : w.status === "SOAKING"
          ? "SOAKING"
          : w.scores
            ? "GATES_UNMET"
            : "AWAITING_EVALUATION");
    return {
      mint: w.mint,
      symbol: w.symbol || "UNKNOWN",
      pairAddress: w.pair_address || null,
      discoverySource: w.discovery_source || "UNKNOWN",
      marketCapUsd: isPositiveFinite(w.market_cap_usd) ? w.market_cap_usd : null,
      liquidityUsd: isPositiveFinite(w.liquidity_usd) ? w.liquidity_usd : null,
      status: w.status || "UNKNOWN",
      safetyPassed: Boolean(w.safety_passed),
      timeInSlotSeconds: isFiniteNum(w.time_in_slot_seconds) ? w.time_in_slot_seconds : 0,
      timeInSlotMinutes: isFiniteNum(w.time_in_slot_minutes) ? w.time_in_slot_minutes : 0,
      lastEvaluatedAt: w.last_evaluated_at || null,
      entryEligible,
      entryReason,
      action: w.scores?.action ?? null,
      actionConfidence: isFiniteNum(w.scores?.action_confidence) ? w.scores!.action_confidence! : null,
      approved: Boolean(w.scores?.approved),
      rationale: w.scores?.rationale ?? null,
      vampStrikes: isFiniteNum(w.vamp_strikes) ? w.vamp_strikes : 0,
      vampScore: isFiniteNum(w.scores?.is_copycat_vamp) ? w.scores!.is_copycat_vamp! : null,
      vampClassification: w.scores?.vamp_classification ?? null,
      vampEvidenceStatus: w.scores?.vamp_evidence_status ?? null,
      fromNarrativeCache: Boolean(w.scores?.from_narrative_cache),
      marketState: w.market_state ?? null,
      marketStateSummary: w.market_state_summary ?? null,
      inspector: extractInspector((w.scores ?? null) as Record<string, unknown> | null),
      legacySetupType: w.setup_type || "NONE",
      legacyLeg2Score: isFiniteNum(w.leg2_score) ? w.leg2_score : null,
      legacyBreakoutScore: isFiniteNum(w.breakout_telemetry?.score)
        ? w.breakout_telemetry!.score
        : null,
      legacyBreakoutState: w.breakout_telemetry?.state ?? null,
    };
  });

  // Deduplicate AI decisions by (mint, phase) newest-first so ENTRY and POSITION rows stay distinct
  const seenDecisionKeys = new Set<string>();
  const decisions: WorkstationDecisionItem[] = [];
  for (const d of payload.decision_1_rationales ?? []) {
    const mintKey = (d.mint || "").trim();
    const phaseKey = (d.phase || "ENTRY").toUpperCase();
    const dedupKey = mintKey ? `${mintKey}:${phaseKey}` : "";
    if (dedupKey) {
      if (seenDecisionKeys.has(dedupKey)) continue;
      seenDecisionKeys.add(dedupKey);
    }
    const rat = d.rationale || "";
    const sc = (d.scores ?? {}) as Record<string, unknown>;
    const isGateOrErr =
      rat.startsWith("Decision API error") ||
      rat.startsWith("Position Decision API error") ||
      phaseKey.includes("SAFETY") ||
      phaseKey.includes("GATE");
    decisions.push({
      id: dedupKey || `${d.timestamp}:${decisions.length}`,
      timestamp: d.timestamp,
      symbol: d.symbol || "UNKNOWN",
      mint: d.mint,
      phase: phaseKey,
      action: d.action || "UNKNOWN",
      confidence: isFiniteNum(d.confidence) ? d.confidence : null,
      approved: typeof sc.approved === "boolean" ? sc.approved : null,
      entryReason: typeof sc.entry_reason === "string" && sc.entry_reason ? sc.entry_reason : null,
      rationale: rat,
      kind: isGateOrErr ? "gate_or_error" : "ai_decision",
      inspector: extractInspector(sc),
    });
  }

  const closedTrades = Array.isArray(payload.recent_trades) ? payload.recent_trades : [];
  const rawSummary = payload.closed_trades_summary;
  const knownFromList = closedTrades.filter((t) => t.net_pnl_known && isFiniteNum(t.pnl_sol));
  const totalTrades = rawSummary?.total_trades ?? closedTrades.length;
  const knownTrades = rawSummary?.known_trades ?? knownFromList.length;
  const unknownTrades = rawSummary?.unknown_trades ?? Math.max(0, totalTrades - knownTrades);
  const wins = rawSummary?.wins ?? knownFromList.filter((t) => (t.pnl_sol ?? 0) > 0).length;
  const losses = rawSummary?.losses ?? knownFromList.filter((t) => (t.pnl_sol ?? 0) <= 0).length;
  const winRatePct =
    knownTrades > 0
      ? rawSummary?.win_rate_pct ?? Math.round((wins / knownTrades) * 10000) / 100
      : null;
  const netPnlSol =
    knownTrades > 0
      ? rawSummary?.net_pnl_sol ??
        knownFromList.reduce((acc, t) => acc + (t.pnl_sol ?? 0), 0)
      : null;

  return {
    executionMode: payload.execution_mode,
    focusState: payload.focus_state,
    huntingLane: payload.hunting_lane || "—",
    enabledChartStrategies: Array.isArray(payload.enabled_chart_strategies)
      ? payload.enabled_chart_strategies
      : [],
    entryMode: payload.entry_mode || (payload.gemini_autonomous_entry_enabled ? "GEMINI_AUTONOMOUS_ENTRY" : payload.ai_directed_entry_enabled ? "AI_DIRECTED_ENTRY" : "LEGACY_DETERMINISTIC"),
    geminiAutonomousEntryEnabled: Boolean(payload.gemini_autonomous_entry_enabled),
    geminiAutonomousMinLiquidityUsd: isFiniteNum(payload.gemini_autonomous_min_liquidity_usd)
      ? payload.gemini_autonomous_min_liquidity_usd
      : null,
    aiDirectedEntryEnabled: Boolean(payload.ai_directed_entry_enabled),
    aiDirectedMinConfidence: isFiniteNum(payload.ai_directed_min_confidence)
      ? payload.ai_directed_min_confidence
      : null,
    snapshotUpdatedAt: payload.updated_at,
    cashSol,
    exposureSol,
    indicativeMarkEquitySol,
    equityCoverageNote,
    dailyPnlSol: payload.daily_pnl_sol,
    dailyMaxLossHit: Boolean(payload.daily_max_loss_hit),
    chartOpenCount,
    whaleOpenCount,
    maxChartPositions: payload.max_chart_positions ?? 3,
    maxWhalePositions: payload.max_whale_positions ?? 3,
    positions,
    candidates,
    decisions,
    latestRationale: payload.latest_decision_1_rationale || "",
    closedTrades,
    performance: {
      totalTrades,
      knownTrades,
      unknownTrades,
      wins,
      losses,
      winRatePct,
      netPnlSol,
      scopeLabel:
        totalTrades > closedTrades.length
          ? `Showing ${closedTrades.length} most recent of ${totalTrades} DB lifecycles`
          : `All ${totalTrades} recorded DB lifecycles`,
    },
    activeCooldowns: Array.isArray(payload.active_cooldowns) ? payload.active_cooldowns : [],
    discoveryFunnel: payload.discovery_funnel ?? null,
    providerTelemetry: payload.provider_telemetry ?? null,
    xDiscovery: payload.x_discovery ?? null,
    whaleDiscovery: payload.whale_discovery ?? null,
  };
}

/**
 * Keep active trade selection stable across polling ticks.
 * Preserves current selectedId if still present; otherwise selects the first position (or null if empty).
 */
export function selectStablePositionId(
  positions: WorkstationPosition[],
  previousId: string | null,
): string | null {
  if (positions.length === 0) return null;
  if (previousId && positions.some((p) => p.id === previousId)) {
    return previousId;
  }
  return positions[0].id;
}
