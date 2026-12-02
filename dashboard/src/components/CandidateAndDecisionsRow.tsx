"use client";

import { Fragment, useState } from "react";
import { ChevronDown, ChevronRight, Download } from "lucide-react";
import {
  formatHoldDuration,
  formatRelativeTime,
  formatShortTime,
  formatUsdCompact,
  truncateAddress,
} from "@/lib/formatters";
import type { DiscoveryFunnelStats } from "@/lib/types";
import {
  DecisionInspectorData,
  WorkstationCandidate,
  WorkstationDecisionItem,
} from "@/lib/workstation-adapter";

interface Props {
  candidates: WorkstationCandidate[];
  decisions: WorkstationDecisionItem[];
  funnel?: DiscoveryFunnelStats | null;
  minConfidence?: number | null;
  entryMode?: string | null;
  minLiquidityUsd?: number | null;
  stale: boolean;
}

const STATUS_STYLE: Record<string, string> = {
  APPROVED: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  READY: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  SOAKING: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  BLOCKED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
};

const GATE_STATUS_STYLE: Record<string, string> = {
  PASS: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  FAIL: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  ADVISORY: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  SKIPPED: "border-slate-700 bg-slate-900 text-slate-500",
};

function formatProvenanceBadge(source: string | null, cacheAgeSeconds: number | null) {
  if (source === "gemini_live") {
    return {
      label: "Fresh Gemini",
      cls: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
    };
  }
  if (source === "narrative_cache") {
    const ageStr = cacheAgeSeconds !== null ? ` (${Math.round(cacheAgeSeconds)}s)` : "";
    return {
      label: `Narrative Cache${ageStr}`,
      cls: "border-amber-500/40 bg-amber-500/10 text-amber-300",
    };
  }
  if (source === "deterministic_fallback") {
    return {
      label: "Deterministic Fallback",
      cls: "border-rose-500/40 bg-rose-500/10 text-rose-300",
    };
  }
  if (source === "decision_api_error") {
    return {
      label: "API Error",
      cls: "border-rose-500/40 bg-rose-500/15 text-rose-300",
    };
  }
  return {
    label: source ?? "Unknown",
    cls: "border-slate-700 bg-slate-900 text-slate-400",
  };
}

function formatGateValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : v.toFixed(2);
  if (typeof v === "string") return v;
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}

function DecisionInspectorPanel({ inspector }: { inspector: DecisionInspectorData }) {
  const prov = formatProvenanceBadge(inspector.assessmentSource, inspector.cacheAgeSeconds);
  const mandatoryGates = inspector.eligibilityGates.filter((g) => g.category === "MANDATORY");
  const discretionaryGates = inspector.eligibilityGates.filter((g) => g.category !== "MANDATORY");

  return (
    <div
      data-testid="decision-inspector-panel"
      className="space-y-2.5 rounded-lg border border-slate-800 bg-slate-950/90 p-3 font-mono text-[11px] text-slate-300 whitespace-normal"
    >
      {/* Provenance, Local Opportunity Signal, & Final Execution Disposition */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${prov.cls}`}>
            {prov.label}
          </span>
          {inspector.modelId && (
            <span className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
              {inspector.modelId}
            </span>
          )}
          {inspector.assessedAt && (
            <span className="text-[10px] text-slate-500">
              Assessed: {formatShortTime(inspector.assessedAt)}
            </span>
          )}
          {inspector.localOpportunitySignal && (
            <span className="rounded border border-indigo-500/30 bg-indigo-500/10 px-1.5 py-0.5 text-[10px] text-indigo-300">
              Local Signal: {inspector.localOpportunitySignal.signal}
              {inspector.localOpportunitySignal.score !== null
                ? ` (${inspector.localOpportunitySignal.score.toFixed(0)}/100)`
                : ""}
            </span>
          )}
          {inspector.reassessmentReason && (
            <span className="text-[10px] text-slate-500">
              Trigger: {inspector.reassessmentReason}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
          <span className="text-slate-500">
            Exec Attempted:{" "}
            <span className={inspector.executionAttempted ? "text-sky-300" : "text-slate-400"}>
              {inspector.executionAttempted ? "YES" : "NO"}
            </span>
          </span>
          {inspector.executionOutcome && (
            <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-200">
              {inspector.executionOutcome}
            </span>
          )}
        </div>
      </div>

      {/* Early-Expansion Intelligence Metrics & Trajectory */}
      {(inspector.marketState || inspector.continuationQuality !== null || inspector.suppliedContext) && (
        <div className="grid grid-cols-1 gap-1.5 rounded border border-slate-800/80 bg-slate-900/50 p-2 text-[10px] sm:grid-cols-2">
          <div className="space-y-0.5">
            <div>
              <span className="text-slate-500">Market State:</span>{" "}
              <span className="font-semibold text-sky-300">{inspector.marketState ?? "—"}</span>
              {inspector.estimatedFrictionPct !== null && (
                <span className="ml-2 text-slate-400">
                  Friction: <span className="text-amber-300">{inspector.estimatedFrictionPct.toFixed(2)}%</span>
                </span>
              )}
            </div>
            <div>
              <span className="text-slate-500">Scores:</span>{" "}
              Cont <span className="text-slate-200">{inspector.continuationQuality?.toFixed(1) ?? "—"}</span> ·
              Timing <span className="text-slate-200">{inspector.entryTimingQuality?.toFixed(1) ?? "—"}</span> ·
              ExhRisk <span className="text-slate-200">{inspector.exhaustionRisk?.toFixed(1) ?? "—"}</span>
            </div>
          </div>
          {(() => {
            const ctx = (inspector.suppliedContext ?? {}) as Record<string, unknown>;
            const samp = (ctx.sampled_observations ?? null) as Record<string, unknown> | null;
            return (
              <div className="space-y-0.5 text-slate-400">
                <div>
                  Traj: 1m={formatGateValue(samp?.price_change_1m_pct)}% · 5m={formatGateValue(samp?.price_change_5m_pct ?? ctx.price_change_5m_pct)}% · VolChg={formatGateValue(samp?.sampled_vol_1h_change_pct)}%
                </div>
                <div>
                  Flow: Imbal={formatGateValue(samp?.buy_sell_imbalance)} · Buyers={formatGateValue(samp?.distinct_buyers)} · Sellers={formatGateValue(samp?.distinct_sellers)} · Src={formatGateValue(ctx.ohlcv_status)} ({formatGateValue(samp?.latest_sample_age_seconds)}s)
                </div>
              </div>
            );
          })()}
        </div>
      )}

      {/* Mandatory Restrictions & Advisory Conditions */}
      {inspector.eligibilityGates.length > 0 && (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <div className="space-y-1">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Mandatory Gates ({mandatoryGates.filter((g) => g.status === "FAIL").length} failed)
            </div>
            <div className="space-y-1">
              {mandatoryGates.map((g) => (
                <div
                  key={g.gate}
                  className="flex items-center justify-between gap-2 rounded border border-slate-800/70 bg-slate-900/50 px-2 py-1 text-[10px]"
                >
                  <div className="min-w-0">
                    <span className="text-slate-200">{g.gate}</span>
                    <span className="ml-1.5 text-slate-500">
                      obs={formatGateValue(g.observed)} / thr={formatGateValue(g.threshold)}
                    </span>
                  </div>
                  <span
                    className={`shrink-0 rounded border px-1 py-0.5 text-[9px] font-semibold ${
                      GATE_STATUS_STYLE[g.status] ?? "border-slate-700 text-slate-400"
                    }`}
                    title={g.detail}
                  >
                    {g.status}
                  </span>
                </div>
              ))}
            </div>
          </div>

          <div className="space-y-1">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Advisory &amp; Discretionary Gates ({discretionaryGates.filter((g) => g.status === "ADVISORY").length} advisory)
            </div>
            <div className="space-y-1">
              {discretionaryGates.map((g) => (
                <div
                  key={g.gate}
                  className="flex items-center justify-between gap-2 rounded border border-slate-800/70 bg-slate-900/50 px-2 py-1 text-[10px]"
                >
                  <div className="min-w-0">
                    <span className="text-slate-200">{g.gate}</span>
                    <span className="ml-1 text-slate-500">[{g.mode}]</span>
                    <div className="text-[9px] text-slate-500">
                      obs={formatGateValue(g.observed)} / thr={formatGateValue(g.threshold)}
                    </div>
                  </div>
                  <span
                    className={`shrink-0 rounded border px-1 py-0.5 text-[9px] font-semibold ${
                      GATE_STATUS_STYLE[g.status] ?? "border-slate-700 text-slate-400"
                    }`}
                    title={g.detail}
                  >
                    {g.status}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Actual Model Outputs vs Local Summary */}
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <div className="rounded border border-slate-800/80 bg-slate-900/40 p-2">
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-sky-300">
            Returned Model Outputs
          </div>
          {inspector.returnedScores ? (
            <pre className="max-h-32 overflow-auto text-[10px] text-slate-300">
              {JSON.stringify(inspector.returnedScores, null, 2)}
            </pre>
          ) : (
            <div className="text-[10px] text-slate-500">
              No live Decisions API output recorded (fallback or error).
            </div>
          )}
        </div>
        <div className="rounded border border-slate-800/80 bg-slate-900/40 p-2">
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Local Summary (Non-Model)
          </div>
          <p className="break-words text-[10px] text-slate-300">
            {inspector.localRationaleSummary ?? "—"}
          </p>
        </div>
      </div>

      {/* Collapsible Submitted Questions & Supplied Market Context */}
      {(inspector.submittedQuestions || inspector.suppliedContext) && (
        <div className="space-y-1.5">
          {inspector.suppliedContext && (
            <details className="rounded border border-slate-800/80 bg-slate-900/30 px-2 py-1">
              <summary className="cursor-pointer text-[10px] font-semibold text-slate-400 hover:text-slate-200">
                Supplied Market Context (Sanitized)
              </summary>
              <pre className="mt-1.5 max-h-36 overflow-auto text-[10px] text-slate-400">
                {JSON.stringify(inspector.suppliedContext, null, 2)}
              </pre>
            </details>
          )}
          {inspector.submittedQuestions && (
            <details className="rounded border border-slate-800/80 bg-slate-900/30 px-2 py-1">
              <summary className="cursor-pointer text-[10px] font-semibold text-slate-400 hover:text-slate-200">
                Submitted Decisions API Questions ({Object.keys(inspector.submittedQuestions).length})
              </summary>
              <pre className="mt-1.5 max-h-36 overflow-auto text-[10px] text-slate-400">
                {JSON.stringify(inspector.submittedQuestions, null, 2)}
              </pre>
            </details>
          )}
        </div>
      )}
    </div>
  );
}

export function CandidateAndDecisionsRow({
  candidates,
  decisions,
  funnel,
  minConfidence,
  entryMode,
  minLiquidityUsd,
  stale,
}: Props) {
  const latestDecisionTs = decisions.length > 0 ? decisions[0].timestamp : null;
  const [expandedCandidateMint, setExpandedCandidateMint] = useState<string | null>(null);
  const [expandedDecisionId, setExpandedDecisionId] = useState<string | null>(null);

  return (
    <div className={`space-y-4 ${stale ? "opacity-65" : ""}`}>
      {funnel && (
        <section
          aria-label="Discovery funnel"
          className="rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3"
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Discovery &amp; Screening Funnel
            </h2>
            <a
              href="/api/export/discovery"
              download="chibi_discovery_telemetry.csv"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-300 hover:border-sky-500/50 hover:text-sky-300"
            >
              <Download className="h-3 w-3" /> Discovery CSV
            </a>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-6">
            {[
              ["Discovered", funnel.unique_mints_encountered],
              ["Obs Eligible", funnel.observation_eligible],
              ["Tracked Queue", funnel.tracked_candidates],
              ["AI Assessed", funnel.ai_assessed_candidates],
              ["Approved", funnel.approved_entries],
              ["Traded", funnel.executed_trades],
            ].map(([label, val]) => (
              <div key={String(label)} className="rounded-lg border border-slate-800/80 bg-slate-950/60 px-2.5 py-1.5">
                <div className="text-[10px] uppercase tracking-wider text-slate-500">{label}</div>
                <div className="font-mono text-sm font-bold text-slate-100">{val}</div>
              </div>
            ))}
          </div>
        </section>
      )}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-5">
      {/* Left 3/5: AI-Directed Candidate Pipeline */}
      <section
        aria-label="Candidate pipeline"
        className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 lg:col-span-3"
      >
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Candidate Pipeline
            </h2>
            {entryMode === "GEMINI_AUTONOMOUS_ENTRY" && (
              <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                Gemini Autonomous
              </span>
            )}
            {minConfidence !== null && minConfidence !== undefined && (
              <span className="rounded border border-sky-500/30 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                Min Conf {Math.round(minConfidence * 100)}%
              </span>
            )}
            {entryMode === "GEMINI_AUTONOMOUS_ENTRY" && minLiquidityUsd !== null && minLiquidityUsd !== undefined && (
              <span className="rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                Min Liq {formatUsdCompact(minLiquidityUsd)}
              </span>
            )}
          </div>
          <span className="font-mono text-[11px] text-slate-400">
            {candidates.length} tracked
          </span>
        </div>

        <div
          className="max-h-80 overflow-auto"
          role="region"
          aria-label="Candidate pipeline table"
          tabIndex={0}
        >
          <table className="w-full min-w-[42rem] whitespace-nowrap text-left text-xs">
            <thead className="sticky top-0 z-10 border-b border-slate-800 bg-slate-950 text-[11px] text-slate-400">
              <tr>
                <th scope="col" className="px-3 py-2.5 font-medium">Token / Source</th>
                <th scope="col" className="px-3 py-2.5 font-medium">MC / Liq</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Safety / Tracked</th>
                <th scope="col" className="px-3 py-2.5 font-medium">AI Recommendation</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Entry Decision &amp; Reason</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80 font-mono tabular-nums">
              {candidates.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-6 font-sans text-slate-400">
                    No active candidates in watchlist.
                  </td>
                </tr>
              ) : (
                candidates.map((c) => {
                  const isExpanded = expandedCandidateMint === c.mint;
                  return (
                    <Fragment key={c.mint}>
                      <tr className="hover:bg-slate-800/30">
                        <td className="px-3 py-2.5">
                          <div className="flex items-center gap-1.5">
                            {c.inspector && (
                              <button
                                type="button"
                                onClick={() =>
                                  setExpandedCandidateMint(isExpanded ? null : c.mint)
                                }
                                aria-expanded={isExpanded}
                                aria-label={`Inspect ${c.symbol} decision`}
                                className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-sky-300"
                              >
                                {isExpanded ? (
                                  <ChevronDown className="h-3.5 w-3.5" />
                                ) : (
                                  <ChevronRight className="h-3.5 w-3.5" />
                                )}
                              </button>
                            )}
                            <a
                              href={`https://dexscreener.com/solana/${c.mint}`}
                              target="_blank"
                              rel="noreferrer"
                              className="font-semibold text-slate-100 hover:text-sky-300"
                            >
                              ${c.symbol}
                            </a>
                            <span className="rounded bg-slate-800 px-1 py-0.5 text-[10px] text-slate-400">
                              {c.discoverySource}
                            </span>
                            {c.marketState && c.marketState !== "INSUFFICIENT_EVIDENCE" && (
                              <span className="rounded border border-sky-500/30 bg-sky-500/10 px-1 py-0.5 text-[9px] text-sky-300">
                                {c.marketState}
                              </span>
                            )}
                          </div>
                          <div className="text-[10px] text-slate-500" title={c.mint}>
                            {truncateAddress(c.mint)}
                          </div>
                        </td>

                        <td className="px-3 py-2.5 text-[11px] text-slate-300">
                          <div>MC {formatUsdCompact(c.marketCapUsd)}</div>
                          <div className="text-slate-500">Liq {formatUsdCompact(c.liquidityUsd)}</div>
                        </td>

                        <td className="px-3 py-2.5 text-[11px]">
                          <div className={c.safetyPassed ? "text-emerald-400" : "text-amber-300"}>
                            {c.safetyPassed ? "Safety OK" : "Safety Unverified"}
                          </div>
                          <div className="text-[10px] text-slate-400">
                            {formatHoldDuration(c.timeInSlotSeconds)}
                            {c.lastEvaluatedAt ? ` · ${formatShortTime(c.lastEvaluatedAt)}` : ""}
                          </div>
                          {c.vampScore !== null && c.vampClassification && c.vampClassification !== "DISABLED" && c.vampClassification !== "CLEAR" && (
                            <div
                              className="mt-0.5 text-[10px] text-slate-500"
                              title="Secondary advisory AI heuristic — does not indicate a mandatory token safety failure"
                            >
                              AI Vamp: {c.vampScore.toFixed(2)}{" "}
                              <span className="text-slate-400">
                                ({c.vampClassification === "UNVERIFIED_SUSPICION" ? "Unverified Advisory" : c.vampClassification})
                              </span>
                            </div>
                          )}
                        </td>

                        <td className="px-3 py-2.5 text-[11px]">
                          <div className="flex items-center gap-1.5">
                            <span
                              className={
                                c.action === "BUY"
                                  ? "font-semibold text-emerald-400"
                                  : c.action === "REJECT"
                                    ? "text-rose-400"
                                    : "text-slate-300"
                              }
                            >
                              {c.action ?? "Pending"}
                            </span>
                            {c.actionConfidence !== null && (
                              <span className="text-slate-400">
                                {Math.round(c.actionConfidence * 100)}%
                              </span>
                            )}
                          </div>
                          <div className="text-[10px] text-slate-500">
                            {c.entryEligible ? "Eligible" : "Not eligible"}
                            {c.inspector?.assessmentSource && c.inspector.assessmentSource !== "gemini_live"
                              ? ` · ${c.inspector.assessmentSource === "narrative_cache" ? "cached" : "fallback"}`
                              : ""}
                          </div>
                        </td>

                        <td className="px-3 py-2.5">
                          <div className="flex items-center gap-1.5">
                            <span
                              className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                                STATUS_STYLE[c.status] ?? "border-slate-700 bg-slate-800 text-slate-300"
                              }`}
                            >
                              {c.status}
                            </span>
                            {c.inspector && (
                              <button
                                type="button"
                                onClick={() =>
                                  setExpandedCandidateMint(isExpanded ? null : c.mint)
                                }
                                className="rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-400 hover:border-sky-500/40 hover:text-sky-300"
                              >
                                {isExpanded ? "Hide" : "Inspect"}
                              </button>
                            )}
                          </div>
                          <div
                            className="mt-0.5 max-w-52 truncate text-[10px] text-slate-400"
                            title={c.entryReason}
                          >
                            {c.entryReason}
                          </div>
                        </td>
                      </tr>
                      {isExpanded && c.inspector && (
                        <tr className="bg-slate-950/60">
                          <td colSpan={5} className="px-3 py-2.5">
                            <DecisionInspectorPanel inspector={c.inspector} />
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Right 2/5: AI Decisions & Execution Outcomes Feed */}
      <section
        aria-label="AI decisions feed"
        className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 lg:col-span-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
          <div className="flex items-center gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              AI Decisions Feed
            </h2>
            <span className="font-mono text-[11px] text-slate-500">
              {decisions.length} unique
            </span>
          </div>
          <div className="flex items-center gap-2.5">
            <span className="font-mono text-[11px] text-slate-500">
              {latestDecisionTs ? `Last ${formatRelativeTime(latestDecisionTs)}` : "No events"}
            </span>
            <a
              href="/api/export/decisions"
              download="chibi_decisions.csv"
              data-testid="download-decisions-csv"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-300 hover:border-sky-500/50 hover:text-sky-300"
            >
              <Download className="h-3 w-3" /> CSV
            </a>
          </div>
        </div>

        <div className="max-h-80 divide-y divide-slate-800/80 overflow-y-auto px-4">
          {decisions.length === 0 ? (
            <p className="py-6 text-xs text-slate-400">No recorded model decisions yet.</p>
          ) : (
            decisions.map((item) => {
              const isExpanded = expandedDecisionId === item.id;
              return (
                <article key={item.id} className="py-2.5 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-semibold text-slate-100">${item.symbol}</span>
                      {/* Phase badge: visually distinguish ENTRY vs POSITION assessments */}
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                          item.phase === "POSITION"
                            ? "border-cyan-500/40 bg-cyan-500/10 text-cyan-300"
                            : "border-slate-700/80 bg-slate-900 text-slate-400"
                        }`}
                      >
                        {item.phase}
                      </span>
                      {/* AI Recommendation badge */}
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                          item.kind === "gate_or_error"
                            ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                            : item.action === "BUY" || item.action === "HOLD"
                              ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                              : item.action === "PROTECT"
                                ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                                : item.action === "REJECT" || item.action === "EXIT"
                                  ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                                  : "border-slate-700 bg-slate-800 text-slate-300"
                        }`}
                      >
                        AI: {item.kind === "gate_or_error" ? "GATE/ERR" : item.action}
                        {item.confidence !== null && item.kind === "ai_decision"
                          ? ` ${Math.round(item.confidence * 100)}%`
                          : ""}
                      </span>
                      {/* Final Execution Decision badge (distinct from AI recommendation) */}
                      {item.approved !== null && item.phase !== "POSITION" && (
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                            item.approved
                              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                              : "border-slate-700/80 bg-slate-950 text-slate-400"
                          }`}
                        >
                          {item.approved ? "APPROVED" : "DENIED"}
                        </span>
                      )}
                      {item.inspector?.assessmentSource && item.inspector.assessmentSource !== "gemini_live" && (
                        <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1 py-0.5 text-[9px] text-amber-300">
                          {item.inspector.assessmentSource === "narrative_cache"
                            ? "CACHED"
                            : item.inspector.assessmentSource === "deterministic_fallback"
                              ? "FALLBACK"
                              : "ERROR"}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      {item.inspector && (
                        <button
                          type="button"
                          onClick={() => setExpandedDecisionId(isExpanded ? null : item.id)}
                          aria-expanded={isExpanded}
                          className="inline-flex items-center gap-0.5 rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-400 hover:border-sky-500/40 hover:text-sky-300"
                        >
                          {isExpanded ? (
                            <ChevronDown className="h-3 w-3" />
                          ) : (
                            <ChevronRight className="h-3 w-3" />
                          )}
                          {isExpanded ? "Hide" : "Inspect"}
                        </button>
                      )}
                      <span className="text-[10px] text-slate-500">
                        {formatShortTime(item.timestamp)}
                      </span>
                    </div>
                  </div>
                  {item.entryReason && (
                    <p className="mt-0.5 font-mono text-[10px] text-slate-300">
                      Decision: {item.entryReason}
                    </p>
                  )}
                  {item.rationale && (
                    <p className="mt-0.5 break-words font-mono text-[11px] text-slate-500">
                      {item.rationale}
                    </p>
                  )}
                  {isExpanded && item.inspector && (
                    <div className="mt-2">
                      <DecisionInspectorPanel inspector={item.inspector} />
                    </div>
                  )}
                </article>
              );
            })
          )}
        </div>
      </section>
      </div>
    </div>
  );
}
