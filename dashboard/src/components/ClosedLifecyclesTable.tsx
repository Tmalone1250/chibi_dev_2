"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import {
  formatHoldDuration,
  formatShortTime,
  formatSignedPct,
  formatSignedSol,
  formatSol,
} from "@/lib/formatters";
import { ClosedTrade } from "@/lib/types";
import { WorkstationPerformanceSummary } from "@/lib/workstation-adapter";

const PAGE_SIZE = 15;

interface Props {
  trades: ClosedTrade[];
  performance: WorkstationPerformanceSummary;
  stale: boolean;
}

export function ClosedLifecyclesTable({ trades, performance, stale }: Props) {
  const [page, setPage] = useState(0);
  const totalPages = Math.max(1, Math.ceil(trades.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages - 1);
  const visible = trades.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);

  return (
    <section
      aria-label="Recent closed lifecycles"
      className={`min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 ${
        stale ? "opacity-65" : ""
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Recent Closed Lifecycles
          </h2>
          <span
            data-testid="win-rate-badge"
            className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-200"
          >
            Win rate:{" "}
            {performance.winRatePct === null
              ? "N/A"
              : `${performance.winRatePct.toFixed(1)}% (${performance.wins}W/${performance.losses}L)`}
          </span>
          {performance.netPnlSol !== null && (
            <span
              className={`font-mono text-[11px] font-semibold ${
                performance.netPnlSol >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              Net {formatSignedSol(performance.netPnlSol, 4)}
            </span>
          )}
          {performance.unknownTrades > 0 && (
            <span className="font-mono text-[11px] text-amber-300">
              ({performance.unknownTrades} unknown PnL)
            </span>
          )}
        </div>

        <div className="flex items-center gap-3">
          <span className="font-mono text-[11px] text-slate-500">{performance.scopeLabel}</span>
          <a
            href="/api/export/actions"
            download="solana_actions.csv"
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[11px] text-slate-300 hover:border-sky-500/50 hover:text-sky-300"
          >
            <Download className="h-3 w-3" /> CSV
          </a>
        </div>
      </div>

      <div
        className="max-h-96 overflow-auto"
        role="region"
        aria-label="Closed lifecycles table"
        tabIndex={0}
      >
        <table className="w-full min-w-[46rem] whitespace-nowrap text-left text-xs">
          <thead className="sticky top-0 z-10 border-b border-slate-800 bg-slate-950 text-[11px] text-slate-400">
            <tr>
              <th scope="col" className="px-4 py-2.5 font-medium">Token</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Strategy</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Entry SOL</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Exit SOL</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Realized Net PnL</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Hold</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Exit Reason</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Closed</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/80 font-mono tabular-nums">
            {trades.length === 0 ? (
              <tr>
                <td colSpan={8} className="px-4 py-6 font-sans text-slate-400">
                  No closed lifecycles recorded yet.
                </td>
              </tr>
            ) : (
              visible.map((t) => (
                <tr key={t.id} className="hover:bg-slate-800/30">
                  <td className="px-4 py-2.5 font-semibold text-slate-100">
                    <a
                      href={`https://dexscreener.com/solana/${t.mint}`}
                      target="_blank"
                      rel="noreferrer"
                      className="hover:text-sky-300"
                    >
                      ${t.symbol}
                    </a>
                  </td>
                  <td className="px-4 py-2.5 text-[11px] text-slate-300">{t.strategy}</td>
                  <td className="px-4 py-2.5 text-slate-300">
                    {t.entry_sol === null ? "Unknown" : formatSol(t.entry_sol, 4)}
                  </td>
                  <td className="px-4 py-2.5 text-slate-300">{formatSol(t.exit_sol, 4)}</td>
                  <td className="px-4 py-2.5">
                    {t.net_pnl_known && t.pnl_sol !== null ? (
                      <span className={t.pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"}>
                        {formatSignedSol(t.pnl_sol, 4)} ({formatSignedPct(t.pnl_pct)})
                      </span>
                    ) : (
                      <span
                        className="text-amber-300"
                        title={`Fee accounting status: ${t.fee_accounting_status}`}
                      >
                        Unknown
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-2.5 text-slate-400">
                    {formatHoldDuration(t.hold_seconds)}
                  </td>
                  <td className="px-4 py-2.5 font-sans text-slate-300">{t.reason}</td>
                  <td className="px-4 py-2.5 text-slate-400">{formatShortTime(t.timestamp)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {totalPages > 1 && (
        <div className="flex items-center justify-between border-t border-slate-800 px-4 py-2 font-mono text-[11px] text-slate-400">
          <span>
            Page {safePage + 1} / {totalPages}
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              disabled={safePage === 0}
              className="rounded border border-slate-700 px-2 py-0.5 hover:bg-slate-800 disabled:opacity-40"
            >
              Prev
            </button>
            <button
              type="button"
              onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
              disabled={safePage >= totalPages - 1}
              className="rounded border border-slate-700 px-2 py-0.5 hover:bg-slate-800 disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
