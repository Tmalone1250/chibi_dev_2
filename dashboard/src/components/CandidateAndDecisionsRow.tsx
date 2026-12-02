"use client";

import { Download } from "lucide-react";
import {
  formatHoldDuration,
  formatRelativeTime,
  formatShortTime,
  formatUsdCompact,
  truncateAddress,
} from "@/lib/formatters";
import type { DiscoveryFunnelStats } from "@/lib/types";
import {
  WorkstationCandidate,
  WorkstationDecisionItem,
} from "@/lib/workstation-adapter";

interface Props {
  candidates: WorkstationCandidate[];
  decisions: WorkstationDecisionItem[];
  funnel?: DiscoveryFunnelStats | null;
  minConfidence?: number | null;
  stale: boolean;
}

const STATUS_STYLE: Record<string, string> = {
  APPROVED: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  READY: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  SOAKING: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  BLOCKED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
};

export function CandidateAndDecisionsRow({ candidates, decisions, funnel, minConfidence, stale }: Props) {
  const latestDecisionTs = decisions.length > 0 ? decisions[0].timestamp : null;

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
          <div className="flex items-center gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Candidate Pipeline
            </h2>
            {minConfidence !== null && minConfidence !== undefined && (
              <span className="rounded border border-sky-500/30 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                Min Conf {Math.round(minConfidence * 100)}%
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
                candidates.map((c) => (
                  <tr key={c.mint} className="hover:bg-slate-800/30">
                    <td className="px-3 py-2.5">
                      <div className="flex items-center gap-1.5">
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
                      </div>
                    </td>

                    <td className="px-3 py-2.5">
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                          STATUS_STYLE[c.status] ?? "border-slate-700 bg-slate-800 text-slate-300"
                        }`}
                      >
                        {c.status}
                      </span>
                      <div
                        className="mt-0.5 max-w-52 truncate text-[10px] text-slate-400"
                        title={c.entryReason}
                      >
                        {c.entryReason}
                      </div>
                    </td>
                  </tr>
                ))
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
            decisions.map((item) => (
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
                  </div>
                  <span className="text-[10px] text-slate-500">
                    {formatShortTime(item.timestamp)}
                  </span>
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
              </article>
            ))
          )}
        </div>
      </section>
      </div>
    </div>
  );
}
