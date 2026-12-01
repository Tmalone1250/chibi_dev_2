"use client";

import { ExternalLink, ShieldCheck } from "lucide-react";
import { BreakoutMeter } from "@/components/BreakoutMeter";
import { formatUsdCompact } from "@/lib/formatters";
import { WatchlistSlot } from "@/lib/types";

const STATUS_BADGE: Record<string, string> = {
  APPROVED: "bg-emerald-500/20 text-emerald-300 border-emerald-500/30",
  READY: "bg-sky-500/20 text-sky-300 border-sky-500/30",
  SOAKING: "bg-amber-500/20 text-amber-300 border-amber-500/30",
  BLOCKED: "bg-rose-500/20 text-rose-300 border-rose-500/30",
};

export function WatchlistTable({ slots }: { slots: WatchlistSlot[] }) {
  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-900/60 p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-200">
            5-Slot Rotating Watchlist
          </h2>
          <p className="text-xs text-slate-400">
            3m mandatory soak • 5m OHLCV Scalper Engine • Leg 2 Predictor • Decision 1
          </p>
        </div>
        <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs font-medium text-slate-300">
          {slots.length} / 5 slots
        </span>
      </div>

      {slots.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-800 py-8 text-center text-xs text-slate-500">
          Watchlist empty — scanner is polling discovery feeds...
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="py-2 pr-3">Token (MC / Liq)</th>
                <th className="py-2 pr-3">Soak (3m min)</th>
                <th className="py-2 pr-3">Scalper Engine</th>
                <th className="py-2 pr-3">Breakout Meter</th>
                <th className="py-2 pr-3">Leg 2</th>
                <th className="py-2 pr-3">Decision 1</th>
                <th className="py-2">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {slots.map((slot) => {
                const soakPct = Math.min(100, (slot.time_in_slot_minutes / 3.0) * 100);
                const s = slot.scores;
                return (
                  <tr key={slot.mint} className="hover:bg-slate-800/30">
                    <td className="py-3 pr-3">
                      <div className="flex items-center gap-1.5 font-semibold text-white">
                        <a
                          href={`https://dexscreener.com/solana/${slot.mint}`}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 hover:text-sky-300"
                        >
                          ${slot.symbol}
                          <ExternalLink className="h-3 w-3 text-slate-500" />
                        </a>
                        {slot.safety_passed && <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />}
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] text-slate-400">
                        MC {formatUsdCompact(slot.market_cap_usd)} / Liq{" "}
                        {formatUsdCompact(slot.liquidity_usd)}
                      </div>
                    </td>
                    <td className="py-3 pr-3">
                      <div className="font-mono text-[11px] text-slate-300">
                        {slot.time_in_slot_minutes.toFixed(1)} / 3.0m
                      </div>
                      <div className="mt-1 h-1.5 w-20 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full ${
                            slot.time_in_slot_minutes >= 3.0 ? "bg-emerald-400" : "bg-amber-400"
                          }`}
                          style={{ width: `${soakPct}%` }}
                        />
                      </div>
                    </td>
                    <td className="py-3 pr-3">
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-slate-200">
                        {slot.setup_type}
                      </span>
                      <div className="mt-1 font-mono text-[11px] text-slate-400">
                        RSI {slot.rsi_5m !== null ? slot.rsi_5m.toFixed(0) : "—"}
                        {slot.dist_from_1h_high_pct !== null && (
                          <> • 1hHi -{(slot.dist_from_1h_high_pct * 100).toFixed(1)}%</>
                        )}
                      </div>
                    </td>
                    <td className="py-3 pr-3">
                      <BreakoutMeter telemetry={slot.breakout_telemetry} />
                    </td>
                    <td className="py-3 pr-3">
                      <div className="font-mono text-slate-200">{slot.leg2_score.toFixed(0)}/100</div>
                      <div className="mt-1 h-1.5 w-16 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full ${
                            slot.leg2_score >= 80
                              ? "bg-emerald-400"
                              : slot.leg2_score >= 70
                                ? "bg-cyan-400"
                                : slot.leg2_score >= 50
                                  ? "bg-amber-400"
                                  : "bg-slate-500"
                          }`}
                          style={{ width: `${Math.min(100, slot.leg2_score)}%` }}
                        />
                      </div>
                    </td>
                    <td className="py-3 pr-3 font-mono text-[11px]">
                      {s ? (
                        <div>
                          <span
                            className={
                              s.action === "BUY"
                                ? "font-semibold text-emerald-400"
                                : s.action === "WATCH"
                                  ? "text-amber-300"
                                  : "text-rose-400"
                            }
                          >
                            {s.action ?? "—"}
                          </span>{" "}
                          {s.action_confidence !== undefined && (
                            <span className="text-slate-400">
                              ({Math.round(s.action_confidence * 100)}%)
                            </span>
                          )}
                          <div className="text-slate-400">
                            N:{s.narrative_strength?.toFixed(1) ?? "—"} M:
                            {s.momentum_quality?.toFixed(1) ?? "—"} V:
                            {s.is_copycat_vamp?.toFixed(2) ?? "—"}
                          </div>
                        </div>
                      ) : (
                        <span className="text-slate-500">Pending</span>
                      )}
                    </td>
                    <td className="py-3">
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${
                          STATUS_BADGE[slot.status] ?? STATUS_BADGE.BLOCKED
                        }`}
                      >
                        {slot.status}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
