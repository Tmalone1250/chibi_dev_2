"use client";

import {
  formatSignedPct,
  formatSignedSol,
  formatSol,
  truncateAddress,
} from "@/lib/formatters";
import { WorkstationPosition } from "@/lib/workstation-adapter";

interface Props {
  positions: WorkstationPosition[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  stale: boolean;
}

export function ActiveTradesTable({ positions, selectedId, onSelect, stale }: Props) {
  return (
    <section
      aria-label="Active trades"
      className={`min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 ${
        stale ? "opacity-65" : ""
      }`}
    >
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
          Active Trades
        </h2>
        <span className="font-mono text-[11px] text-slate-400">
          {positions.length} active
        </span>
      </div>

      <div
        className="max-h-72 overflow-auto"
        role="region"
        aria-label="Active trades table"
        tabIndex={0}
      >
        <table className="w-full min-w-[46rem] whitespace-nowrap text-left text-xs">
          <thead className="sticky top-0 z-10 border-b border-slate-800 bg-slate-950 text-[11px] text-slate-400">
            <tr>
              <th scope="col" className="px-4 py-2.5 font-medium">Token</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Lane / Strategy</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Entry / Basis</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Indicative Mark</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Mark PnL (gross)</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Protection</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Inspect</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/80 font-mono tabular-nums">
            {positions.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-4 py-6 font-sans text-slate-400">
                  No open positions.
                </td>
              </tr>
            ) : (
              positions.map((pos) => {
                const isSelected = pos.id === selectedId;
                const flags = [
                  pos.breakevenArmed ? "BE" : null,
                  pos.trailArmed ? "TRAIL" : null,
                  pos.partialTpTaken ? "50%TP" : null,
                  pos.watchingReentry ? "REENTRY" : null,
                ].filter(Boolean);

                return (
                  <tr
                    key={pos.id}
                    className={
                      isSelected ? "bg-sky-950/40" : "hover:bg-slate-800/30"
                    }
                  >
                    <td className="px-4 py-2.5">
                      <div className="font-semibold text-slate-100">${pos.symbol}</div>
                      <div className="text-[11px] text-slate-400" title={pos.mint}>
                        {truncateAddress(pos.mint)}
                      </div>
                    </td>
                    <td className="px-4 py-2.5 text-slate-300">
                      {pos.laneLabel} · {pos.strategy}
                    </td>
                    <td className="px-4 py-2.5 text-slate-200">
                      <div>{formatSol(pos.entrySol, 4)}</div>
                      {pos.partialTpTaken && (
                        <div className="text-[10px] text-slate-400">
                          basis {formatSol(pos.remainingBasisSol, 4)}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-slate-200">
                      {pos.markedValueSol === null
                        ? "Unavailable"
                        : formatSol(pos.markedValueSol, 4)}
                    </td>
                    <td
                      className={`px-4 py-2.5 ${
                        pos.markedPnlSol === null
                          ? "text-slate-400"
                          : pos.markedPnlSol > 0
                            ? "text-emerald-400"
                            : pos.markedPnlSol < 0
                              ? "text-rose-400"
                              : "text-slate-200"
                      }`}
                    >
                      {pos.markedPnlSol === null
                        ? "Unknown"
                        : `${formatSignedSol(pos.markedPnlSol, 4)} / ${formatSignedPct(pos.markedPnlPct)}`}
                    </td>
                    <td className="px-4 py-2.5 text-[11px] text-slate-300">
                      {flags.length > 0 ? flags.join(" · ") : "SL only"}
                    </td>
                    <td className="px-4 py-2.5">
                      <button
                        type="button"
                        aria-label={`View ${pos.symbol} (${pos.mint})`}
                        aria-pressed={isSelected}
                        onClick={() => onSelect(pos.id)}
                        className="rounded border border-slate-700 px-2.5 py-1 text-[11px] text-slate-200 hover:border-sky-500/60 aria-pressed:border-sky-500 aria-pressed:bg-sky-500/15 aria-pressed:text-sky-300"
                      >
                        View
                      </button>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
