"use client";

import { BreakoutTelemetry } from "@/lib/types";

const STATE_COLORS: Record<string, string> = {
  IGNITION: "text-emerald-400",
  COILING: "text-amber-400",
  EXTENDED: "text-rose-400",
  FORMING: "text-slate-400",
};

export function BreakoutMeter({ telemetry }: { telemetry: BreakoutTelemetry | null }) {
  if (!telemetry) {
    return <span className="text-xs text-slate-500">Awaiting OHLCV...</span>;
  }

  const tfShort = telemetry.timeframe === "1m_fallback" ? "1m" : telemetry.timeframe;
  const passed = new Set(telemetry.passed_gates ?? []);
  const emaOk = passed.has("EMA") && passed.has("VWAP");

  const pills = [
    { label: "COIL", ok: passed.has("COIL") },
    { label: "RES", ok: passed.has("RES") },
    { label: `VOL ${telemetry.vol_ratio.toFixed(1)}x`, ok: passed.has("VOL") },
    { label: "EMA", ok: emaOk },
    {
      label: `EXT ${telemetry.ema_ext_pct >= 0 ? "+" : ""}${telemetry.ema_ext_pct.toFixed(0)}%`,
      ok: passed.has("EXT"),
    },
  ];

  const title =
    telemetry.failed_gates.length > 0
      ? `Failed: ${telemetry.failed_gates.join(", ")}`
      : "All breakout gates passed";

  return (
    <div className="w-56" title={title}>
      <div className="flex items-center justify-between text-[11px]">
        <span className="font-mono font-semibold text-slate-200">{telemetry.score}/100</span>
        <span className={`font-semibold ${STATE_COLORS[telemetry.state] ?? "text-slate-400"}`}>
          {telemetry.state} • {tfShort}
        </span>
      </div>
      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
        <div
          className={`h-full rounded-full ${
            telemetry.state === "IGNITION"
              ? "bg-emerald-400"
              : telemetry.state === "COILING"
                ? "bg-amber-400"
                : telemetry.state === "EXTENDED"
                  ? "bg-rose-400"
                  : "bg-slate-500"
          }`}
          style={{ width: `${Math.max(0, Math.min(100, telemetry.score))}%` }}
        />
      </div>
      <div className="mt-1.5 flex flex-wrap gap-1">
        {pills.map((p) => (
          <span
            key={p.label}
            className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
              p.ok ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"
            }`}
          >
            {p.label}
          </span>
        ))}
      </div>
    </div>
  );
}
