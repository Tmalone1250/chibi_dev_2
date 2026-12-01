"use client";

import { useState } from "react";
import { Download, ShieldAlert, ShieldCheck, Wifi, WifiOff } from "lucide-react";
import { formatShortTime, formatSignedSol, formatSol } from "@/lib/formatters";
import { TelemetryPayload } from "@/lib/types";

interface Props {
  telemetry: TelemetryPayload | null;
  error: string | null;
  lastFetchedAt: string | null;
}

const FOCUS_STYLES: Record<string, { badge: string; dot: string }> = {
  SCANNING: {
    badge: "border-sky-500/40 bg-sky-500/15 text-sky-300",
    dot: "bg-sky-400",
  },
  IN_POSITION: {
    badge: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    dot: "bg-emerald-400",
  },
  WATCHING_REENTRY: {
    badge: "border-amber-500/40 bg-amber-500/15 text-amber-300",
    dot: "bg-amber-400",
  },
};

export function FocusStateHeader({ telemetry, error, lastFetchedAt }: Props) {
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState<string | null>(null);

  const focus = telemetry?.focus_state ?? "SCANNING";
  const focusStyle = FOCUS_STYLES[focus] ?? FOCUS_STYLES.SCANNING;
  const mode = telemetry?.execution_mode;
  const dailyPnl = telemetry?.daily_pnl_sol ?? 0;

  async function handleExportCsv() {
    setExporting(true);
    setExportErr(null);
    try {
      const res = await fetch("/api/export/actions", { cache: "no-store" });
      if (!res.ok) {
        throw new Error(`Export failed (HTTP ${res.status})`);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "solana_actions.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportErr(err instanceof Error ? err.message : "CSV export error");
    } finally {
      setExporting(false);
    }
  }

  return (
    <header className="rounded-2xl border border-slate-800/80 bg-slate-900/70 p-5 shadow-lg backdrop-blur">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <img
            src="/chibi_agent.png"
            alt="Chibi Agent"
            className="h-11 w-11 rounded-xl border border-slate-700/80 bg-slate-950 object-cover"
          />
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-lg font-semibold tracking-tight text-white">
                Chibi Trading Agent
              </h1>
              <span
                data-testid="focus-state-badge"
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${focusStyle.badge}`}
              >
                <span className={`h-2 w-2 animate-pulse rounded-full ${focusStyle.dot}`} />
                {focus}
              </span>
              <span
                data-testid="execution-mode-badge"
                className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold uppercase ${
                  mode === "live"
                    ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                    : "border-slate-700 bg-slate-800 text-slate-300"
                }`}
              >
                {mode ?? "CONNECTING"}
              </span>
              {telemetry?.hunting_lane && (
                <span className="rounded-full border border-slate-700/80 bg-slate-800/80 px-2.5 py-0.5 text-xs text-slate-300">
                  {telemetry.hunting_lane}
                </span>
              )}
            </div>
            <div className="mt-1 flex items-center gap-2 text-xs text-slate-400">
              {error ? (
                <span className="inline-flex items-center gap-1 text-rose-400">
                  <WifiOff className="h-3.5 w-3.5" /> Disconnected
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 text-emerald-400">
                  <Wifi className="h-3.5 w-3.5" /> Connected via Server Proxy
                </span>
              )}
              <span>•</span>
              <span>Last sync: {lastFetchedAt ?? "—"}</span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleExportCsv}
            disabled={exporting}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-slate-500 hover:bg-slate-800 disabled:opacity-50"
          >
            <Download className="h-3.5 w-3.5" />
            {exporting ? "Exporting..." : "Export CSV"}
          </button>
        </div>
      </div>

      {exportErr && (
        <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {exportErr}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
        >
          Backend telemetry unreachable ({error}) — retrying every 3s...
        </div>
      )}

      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
          <div className="text-xs uppercase tracking-wider text-slate-400">SOL Equity</div>
          <div data-testid="sol-equity" className="mt-1 font-mono text-xl font-semibold text-white">
            {formatSol(telemetry?.sol_balance)}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
          <div className="text-xs uppercase tracking-wider text-slate-400">Daily Realized</div>
          <div
            data-testid="daily-pnl"
            className={`mt-1 font-mono text-xl font-semibold ${
              dailyPnl > 0 ? "text-emerald-400" : dailyPnl < 0 ? "text-rose-400" : "text-slate-200"
            }`}
          >
            {formatSignedSol(telemetry?.daily_pnl_sol)}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
          <div className="text-xs uppercase tracking-wider text-slate-400">Circuit Breaker</div>
          <div className="mt-1 flex items-center gap-2 text-base font-semibold">
            {telemetry?.daily_max_loss_hit ? (
              <span className="inline-flex items-center gap-1.5 text-rose-400">
                <ShieldAlert className="h-4 w-4" /> HALTED (-20%)
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 text-emerald-400">
                <ShieldCheck className="h-4 w-4" /> ARMED OK
              </span>
            )}
          </div>
        </div>
      </div>

      {telemetry?.latest_decision_1_rationale && (
        <div className="mt-3 flex items-center justify-between gap-3 rounded-lg border border-slate-800/80 bg-slate-950/50 px-3 py-2 text-xs text-slate-300">
          <span className="truncate">
            <span className="font-semibold text-sky-400">Decision-1:</span>{" "}
            {telemetry.latest_decision_1_rationale}
          </span>
          <span className="shrink-0 font-mono text-[11px] text-slate-500">
            {formatShortTime(telemetry.updated_at)}
          </span>
        </div>
      )}
    </header>
  );
}
