"use client";

import {
  formatRelativeTime,
  formatShortTime,
  formatUsdCompact,
  truncateAddress,
} from "@/lib/formatters";
import {
  WorkstationCandidate,
  WorkstationDecisionItem,
} from "@/lib/workstation-adapter";

interface Props {
  candidates: WorkstationCandidate[];
  decisions: WorkstationDecisionItem[];
  stale: boolean;
}

const STATUS_STYLE: Record<string, string> = {
  APPROVED: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  READY: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  SOAKING: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  BLOCKED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
};

export function CandidateAndDecisionsRow({ candidates, decisions, stale }: Props) {
  const latestDecisionTs = decisions.length > 0 ? decisions[0].timestamp : null;

  return (
    <div className={`grid grid-cols-1 gap-4 lg:grid-cols-5 ${stale ? "opacity-65" : ""}`}>
      {/* Left 3/5: Candidate Pipeline / Discovery */}
      <section
        aria-label="Candidate pipeline"
        className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 lg:col-span-3"
      >
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Candidate Pipeline
          </h2>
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
          <table className="w-full min-w-[40rem] whitespace-nowrap text-left text-xs">
            <thead className="sticky top-0 z-10 border-b border-slate-800 bg-slate-950 text-[11px] text-slate-400">
              <tr>
                <th scope="col" className="px-3 py-2.5 font-medium">Token / Source</th>
                <th scope="col" className="px-3 py-2.5 font-medium">MC / Liq</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Stage</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Tracked</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Model / Setup</th>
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
                    <td className="px-3 py-2.5">
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                          STATUS_STYLE[c.status] ?? "border-slate-700 bg-slate-800 text-slate-300"
                        }`}
                      >
                        {c.status}
                      </span>
                      <div className="mt-0.5 text-[10px] text-slate-500">
                        {c.safetyPassed ? "Safety OK" : "Unverified"}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-[11px] text-slate-300">
                      <div>{c.timeInSlotMinutes.toFixed(1)}m</div>
                      <div className="text-[10px] text-slate-500">
                        {c.lastEvaluatedAt ? formatShortTime(c.lastEvaluatedAt) : "Not eval"}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-[11px]">
                      <div>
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
                          <span className="ml-1 text-slate-500">
                            ({Math.round(c.actionConfidence * 100)}%)
                          </span>
                        )}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {c.setupType}
                        {c.leg2Score !== null ? ` · L2 ${c.leg2Score.toFixed(0)}` : ""}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Right 2/5: AI Decisions & Event Feed */}
      <section
        aria-label="AI decisions feed"
        className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 lg:col-span-2"
      >
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            AI Decisions Feed
          </h2>
          <span className="font-mono text-[11px] text-slate-500">
            {latestDecisionTs ? `Last event ${formatRelativeTime(latestDecisionTs)}` : "No events"}
          </span>
        </div>

        <div className="max-h-80 divide-y divide-slate-800/80 overflow-y-auto px-4">
          {decisions.length === 0 ? (
            <p className="py-6 text-xs text-slate-400">No recorded model decisions yet.</p>
          ) : (
            decisions.map((item) => (
              <article key={item.id} className="py-2.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-100">${item.symbol}</span>
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                        item.kind === "gate_or_error"
                          ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                          : item.action === "BUY"
                            ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : item.action === "REJECT"
                              ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                              : "border-slate-700 bg-slate-800 text-slate-300"
                      }`}
                    >
                      {item.kind === "gate_or_error" ? "GATE/ERR" : item.action}
                    </span>
                    {item.confidence !== null && item.kind === "ai_decision" && (
                      <span className="text-slate-400">
                        {Math.round(item.confidence * 100)}%
                      </span>
                    )}
                  </div>
                  <span className="text-[10px] text-slate-500">
                    {formatShortTime(item.timestamp)}
                  </span>
                </div>
                {item.rationale && (
                  <p className="mt-1 break-words font-mono text-[11px] text-slate-400">
                    {item.rationale}
                  </p>
                )}
              </article>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
