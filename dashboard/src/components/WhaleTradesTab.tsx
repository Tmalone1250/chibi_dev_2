"use client";

import { ExternalLink } from "lucide-react";
import {
  formatHoldDuration,
  formatRelativeTime,
  formatSignedPct,
  formatSignedSol,
  formatSol,
} from "@/lib/formatters";
import { WhaleDiscovery } from "@/lib/types";

export function WhaleTradesTab({ whale }: { whale: WhaleDiscovery }) {
  const { whale_trades: trades, whale_stats: stats } = whale;

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Win Rate</div>
          <div className="font-mono font-semibold text-white">
            {stats.win_rate_pct.toFixed(1)}% ({stats.wins}W/{stats.losses}L)
          </div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Whale PnL</div>
          <div
            className={`font-mono font-semibold ${
              stats.total_pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {formatSignedSol(stats.total_pnl_sol, 4)}
          </div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Avg Hold</div>
          <div className="font-mono font-semibold text-slate-200">
            {formatHoldDuration(stats.avg_hold_seconds)}
          </div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Closed Trades</div>
          <div className="font-mono font-semibold text-slate-200">{stats.total_trades}</div>
        </div>
      </div>

      {trades.length === 0 ? (
        <div className="py-6 text-center text-xs text-slate-500">No whale trades yet.</div>
      ) : (
        <div className="max-h-[340px] overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 border-b border-slate-800 bg-slate-900 text-[11px] uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-2">Token</th>
                <th className="py-2 pr-2">Whales</th>
                <th className="py-2 pr-2">Entry → Exit</th>
                <th className="py-2 pr-2">PnL</th>
                <th className="py-2 pr-2">Hold</th>
                <th className="py-2 pr-2">Reason</th>
                <th className="py-2">Time</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {trades.map((t, i) => (
                <tr
                  key={`${t.mint}-${t.timestamp}-${i}`}
                  className={t.is_open ? "bg-fuchsia-500/10" : "hover:bg-slate-800/30"}
                >
                  <td className="py-2 pr-2 font-semibold text-white">
                    <a
                      href={`https://dexscreener.com/solana/${t.mint}`}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 hover:text-fuchsia-300"
                    >
                      ${t.symbol}
                      <ExternalLink className="h-3 w-3 text-slate-500" />
                    </a>
                    {t.partial_tp_taken && (
                      <span className="ml-1.5 rounded bg-emerald-500/20 px-1 py-0.5 text-[10px] text-emerald-300">
                        50% BANKED
                      </span>
                    )}
                  </td>
                  <td className="py-2 pr-2">
                    <div className="flex flex-wrap gap-1">
                      {t.triggering_wallets.map((w) => (
                        <span
                          key={w}
                          className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                        >
                          {w}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td className="py-2 pr-2 font-mono text-slate-300">
                    {formatSol(t.entry_sol, 3)} → {formatSol(t.exit_sol, 3)}
                  </td>
                  <td className="py-2 pr-2 font-mono">
                    {t.pnl_sol !== null ? (
                      <span className={t.pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"}>
                        {formatSignedSol(t.pnl_sol, 4)} ({formatSignedPct(t.pnl_pct)})
                      </span>
                    ) : (
                      <span className="text-amber-400">UNKNOWN</span>
                    )}
                  </td>
                  <td className="py-2 pr-2 font-mono text-slate-400">
                    {t.is_open ? "OPEN" : formatHoldDuration(t.hold_seconds)}
                  </td>
                  <td className="py-2 pr-2">
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-200">
                      {t.reason}
                    </span>
                  </td>
                  <td className="py-2 font-mono text-slate-400">
                    {formatRelativeTime(t.timestamp)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
