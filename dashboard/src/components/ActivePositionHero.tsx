"use client";

import { ExternalLink, Radar } from "lucide-react";
import { formatSignedPct, formatSol, truncateAddress } from "@/lib/formatters";
import { LiveJupiterPnl, TelemetryPayload } from "@/lib/types";

interface Props {
  telemetry: TelemetryPayload | null;
}

function PositionCard({ pos }: { pos: LiveJupiterPnl }) {
  const isWhale = pos.strategy.toUpperCase() === "WHALE_SCALP" || pos.slot === "whale_slot";
  const basis =
    pos.partial_tp_taken && pos.remaining_cost_basis_sol > 0
      ? pos.remaining_cost_basis_sol
      : pos.entry_sol;
  const peakPct = basis > 0 ? ((pos.peak_sol_value - basis) / basis) * 100 : 0;
  const maxGauge = Math.max(isWhale ? 25 : 20, Math.ceil((Math.max(peakPct, pos.pnl_pct) + 5) / 5) * 5);
  const minGauge = -15;
  const span = maxGauge - minGauge;
  const pctToLeft = (v: number) => `${Math.max(0, Math.min(100, ((v - minGauge) / span) * 100))}%`;

  const beFloor = isWhale && !pos.partial_tp_taken ? 1 : 2;
  const trailArm = isWhale ? 8 : 12;

  return (
    <div
      className={`rounded-xl border p-4 ${
        isWhale
          ? "border-fuchsia-500/30 bg-fuchsia-950/15"
          : "border-emerald-500/30 bg-emerald-950/15"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <a
            href={`https://dexscreener.com/solana/${pos.mint}`}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-base font-bold text-white hover:text-sky-300"
          >
            ${pos.symbol}
            <ExternalLink className="h-3.5 w-3.5 text-slate-400" />
          </a>
          <span
            className={`rounded-md px-2 py-0.5 text-[11px] font-semibold ${
              isWhale
                ? "bg-fuchsia-500/20 text-fuchsia-300"
                : "bg-slate-800 text-slate-300"
            }`}
          >
            {pos.strategy}
          </span>
          {pos.partial_tp_taken && (
            <span className="rounded-md bg-emerald-500/20 px-2 py-0.5 text-[11px] font-semibold text-emerald-300">
              50% BANKED (+{pos.realized_partial_pnl_sol.toFixed(4)} SOL)
            </span>
          )}
        </div>
        <div className="font-mono text-xs text-slate-400">
          {truncateAddress(pos.mint, 6, 6)}
          {pos.watch_started_at && (
            <span className="ml-2 text-amber-300">• WATCHING LEG 2</span>
          )}
        </div>
      </div>

      <div className="mt-3 grid grid-cols-3 gap-2">
        <div className="rounded-lg bg-slate-950/60 p-2.5">
          <div className="text-[11px] text-slate-400">Entry</div>
          <div className="font-mono text-sm font-semibold text-slate-100">
            {formatSol(pos.entry_sol, 4)}
          </div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5">
          <div className="text-[11px] text-slate-400">Est. Exit</div>
          <div className="font-mono text-sm font-semibold text-slate-100">
            {formatSol(pos.current_sol_value, 4)}
          </div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5">
          <div className="text-[11px] text-slate-400">PnL</div>
          <div
            className={`font-mono text-sm font-semibold ${
              pos.pnl_pct > 0
                ? "text-emerald-400"
                : pos.pnl_pct < 0
                  ? "text-rose-400"
                  : "text-slate-200"
            }`}
          >
            {formatSignedPct(pos.pnl_pct)}
          </div>
        </div>
      </div>

      {/* Compact Risk Gauge */}
      <div className="mt-3">
        <div className="mb-1 flex items-center justify-between text-[11px] text-slate-400">
          <span>-10% SL</span>
          <span className={pos.breakeven_armed ? "font-semibold text-cyan-300" : ""}>
            +{beFloor}% BE {pos.breakeven_armed ? "ARMED" : ""}
          </span>
          <span className={pos.trail_armed ? "font-semibold text-amber-300" : ""}>
            +{trailArm}% Trail {pos.trail_armed ? "ARMED" : ""}
          </span>
          <span>Peak {formatSignedPct(peakPct)}</span>
        </div>
        <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-slate-800">
          {/* SL zone */}
          <div
            className="absolute inset-y-0 left-0 bg-rose-500/25"
            style={{ width: pctToLeft(-10) }}
          />
          {/* Trail zone */}
          <div
            className="absolute inset-y-0 right-0 bg-emerald-500/20"
            style={{ left: pctToLeft(trailArm) }}
          />
          {/* 0% line */}
          <div
            className="absolute inset-y-0 w-px bg-slate-500"
            style={{ left: pctToLeft(0) }}
          />
          {/* BE line */}
          <div
            className="absolute inset-y-0 w-0.5 bg-cyan-400/80"
            style={{ left: pctToLeft(beFloor) }}
          />
          {/* Current PnL marker */}
          <div
            className={`absolute top-0 h-2.5 w-2 -translate-x-1 rounded-full ${
              pos.pnl_pct >= 0 ? "bg-emerald-400" : "bg-rose-400"
            }`}
            style={{ left: pctToLeft(pos.pnl_pct) }}
          />
        </div>
      </div>
    </div>
  );
}

export function ActivePositionHero({ telemetry }: Props) {
  const chartPositions = telemetry?.chart_positions ?? [];
  const whalePositions = telemetry?.whale_positions ?? [];
  const maxChart = telemetry?.max_chart_positions ?? 3;
  const maxWhale = telemetry?.max_whale_positions ?? 3;
  const totalOpen = chartPositions.length + whalePositions.length;
  const maxTotal = maxChart + maxWhale;

  if (totalOpen === 0) {
    return (
      <section className="rounded-2xl border border-slate-800/80 bg-slate-900/60 p-6 text-center">
        <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-full bg-slate-800 text-sky-400">
          <Radar className="h-5 w-5" />
        </div>
        <h2 className="mt-3 text-base font-semibold text-white">
          No Active Positions (0 / {maxTotal})
        </h2>
        <p className="mt-1 text-xs text-slate-400">
          Dual-lane concurrency ready: Chart Slots (0/{maxChart}) • Whale Slots (0/{maxWhale}) •
          Cooldowns active: {telemetry?.active_cooldowns?.length ?? 0}
        </p>
      </section>
    );
  }

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-900/60 p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
          Active Positions ({totalOpen} / {maxTotal} slots)
        </h2>
        <div className="flex items-center gap-2 text-xs">
          <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-emerald-300">
            Chart ({chartPositions.length}/{maxChart})
          </span>
          <span className="rounded-full bg-fuchsia-500/15 px-2.5 py-0.5 text-fuchsia-300">
            Whale ({whalePositions.length}/{maxWhale})
          </span>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {chartPositions.map((pos) => (
          <PositionCard key={`chart-${pos.mint}`} pos={pos} />
        ))}
        {whalePositions.map((pos) => (
          <PositionCard key={`whale-${pos.mint}`} pos={pos} />
        ))}
      </div>
    </section>
  );
}
