"use client";

import { useState } from "react";
import { ExternalLink } from "lucide-react";
import { formatShortTime, formatSignedPct, formatSignedSol, formatSol } from "@/lib/formatters";
import { ClosedTrade, ClosedTradesSummary } from "@/lib/types";

const PAGE_SIZE = 7;

export function RecentTradesTable({
  trades,
  summary,
}: {
  trades: ClosedTrade[];
  summary?: ClosedTradesSummary;
}) {
  const [page, setPage] = useState(0);
  const totalPages = Math.max(1, Math.ceil(trades.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages - 1);
  const visible = trades.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);

  const wr = summary?.win_rate_pct;
  const wrColor =
    wr === null || wr === undefined
      ? "bg-slate-800 text-slate-300"
      : wr >= 50
        ? "bg-emerald-500/20 text-emerald-300"
        : wr >= 40
          ? "bg-amber-500/20 text-amber-300"
          : "bg-rose-500/20 text-rose-300";

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-900/60 p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-200">
            Recent Closed Trades
          </h2>
          {summary && (
            <span className={`rounded-full px-2.5 py-0.5 font-mono text-xs font-semibold ${wrColor}`}>
              {wr !== null && wr !== undefined
                ? `${summary.wins}W / ${summary.losses}L • ${wr.toFixed(1)}% WR`
                : "UNKNOWN WR"}
            </span>
          )}
        </div>
        <span className="text-xs text-slate-400">
          {summary?.total_trades ?? trades.length} total trades
        </span>
      </div>

      {trades.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-800 py-8 text-center text-xs text-slate-500">
          No closed trades recorded yet.
        </div>
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Token</th>
                  <th className="py-2 pr-3">Strategy</th>
                  <th className="py-2 pr-3">Entry SOL</th>
                  <th className="py-2 pr-3">Exit SOL</th>
                  <th className="py-2 pr-3">Net PnL</th>
                  <th className="py-2 pr-3">Exit Reason</th>
                  <th className="py-2">Closed</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {visible.map((t) => (
                  <tr key={t.id} className="hover:bg-slate-800/30">
                    <td className="py-2.5 pr-3 font-semibold text-white">
                      <a
                        href={`https://dexscreener.com/solana/${t.mint}`}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 hover:text-sky-300"
                      >
                        ${t.symbol}
                        <ExternalLink className="h-3 w-3 text-slate-500" />
                      </a>
                    </td>
                    <td className="py-2.5 pr-3">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                          t.strategy.toUpperCase() === "WHALE_SCALP"
                            ? "bg-fuchsia-500/20 text-fuchsia-300"
                            : "bg-slate-800 text-slate-300"
                        }`}
                      >
                        {t.strategy}
                      </span>
                    </td>
                    <td className="py-2.5 pr-3 font-mono text-slate-300">
                      {t.entry_sol !== null ? formatSol(t.entry_sol, 4) : "UNKNOWN"}
                    </td>
                    <td className="py-2.5 pr-3 font-mono text-slate-300">
                      {formatSol(t.exit_sol, 4)}
                    </td>
                    <td className="py-2.5 pr-3 font-mono">
                      {t.net_pnl_known && t.pnl_sol !== null ? (
                        <span className={t.pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"}>
                          {formatSignedSol(t.pnl_sol, 4)} ({formatSignedPct(t.pnl_pct)})
                        </span>
                      ) : (
                        <span
                          className="text-amber-400"
                          title={`Fee accounting status: ${t.fee_accounting_status}`}
                        >
                          UNKNOWN
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 pr-3 text-slate-300">{t.reason}</td>
                    <td className="py-2.5 font-mono text-slate-400">
                      {formatShortTime(t.timestamp)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {totalPages > 1 && (
            <div className="mt-3 flex items-center justify-between text-xs text-slate-400">
              <span>
                Page {safePage + 1} of {totalPages}
              </span>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                  disabled={safePage === 0}
                  className="rounded border border-slate-700 px-2.5 py-1 hover:bg-slate-800 disabled:opacity-40"
                >
                  Prev
                </button>
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                  disabled={safePage >= totalPages - 1}
                  className="rounded border border-slate-700 px-2.5 py-1 hover:bg-slate-800 disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
