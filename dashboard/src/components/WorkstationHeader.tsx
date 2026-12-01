"use client";

import {
  formatLocalTimeWithZone,
  formatSignedSol,
  formatSol,
} from "@/lib/formatters";
import { WorkstationViewModel } from "@/lib/workstation-adapter";

export type ConnectionState = "connecting" | "connected" | "stale" | "unavailable";

interface Props {
  vm: WorkstationViewModel | null;
  connection: ConnectionState;
  errorDetail: string | null;
  errorCode: string | null;
  lastPollAt: Date | null;
}

export function WorkstationHeader({
  vm,
  connection,
  errorDetail,
  errorCode,
  lastPollAt,
}: Props) {
  const isStale = connection === "stale";
  const mode = vm?.executionMode?.toUpperCase() ?? "—";
  const isLiveMode = mode === "LIVE";

  const connectionBadge =
    connection === "connected"
      ? { label: "Connected", cls: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300" }
      : connection === "connecting"
        ? { label: "Connecting", cls: "border-sky-500/30 bg-sky-500/10 text-sky-300" }
        : connection === "stale"
          ? { label: "Stale / Reconnecting", cls: "border-amber-500/40 bg-amber-500/10 text-amber-300" }
          : { label: "Unavailable", cls: "border-rose-500/40 bg-rose-500/10 text-rose-300" };

  return (
    <header className="space-y-3">
      {/* Slim Top Navigation / Status Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/90 px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2.5">
          <img
            src="/chibi_agent.png"
            alt="CHIBI logo"
            width={28}
            height={28}
            style={{ width: 28, height: 28 }}
            className="h-7 w-7 shrink-0 rounded-full border border-sky-400/40 bg-slate-900 object-cover"
          />
          <h1 className="text-sm font-semibold tracking-tight text-slate-100">
            CHIBI
          </h1>
          <span className="hidden text-xs text-slate-500 sm:inline">·</span>
          <span className="hidden text-xs text-slate-400 sm:inline">
            Adaptive Trading Workstation
          </span>
          <span
            data-testid="execution-mode-badge"
            className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
              isLiveMode
                ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                : "border-sky-500/30 bg-sky-500/10 text-sky-300"
            }`}
          >
            {mode}
          </span>
          <span
            role="status"
            data-testid="connection-badge"
            className={`rounded border px-2 py-0.5 font-mono text-[11px] font-medium ${connectionBadge.cls}`}
          >
            {connectionBadge.label}
          </span>
          {vm?.dailyMaxLossHit && (
            <span
              data-testid="entries-halted-badge"
              className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-amber-300"
            >
              ENTRIES HALTED
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-400">
          {vm && (
            <>
              <span
                data-testid="focus-state-badge"
                className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-200"
              >
                {vm.focusState}
              </span>
              <span className="hidden rounded border border-slate-800 bg-slate-900/70 px-2 py-0.5 text-slate-400 md:inline">
                lane: {vm.huntingLane}
              </span>
            </>
          )}
          <span className="text-slate-500">
            Poll <span className="text-slate-300">{formatLocalTimeWithZone(lastPollAt)}</span>
          </span>
        </div>
      </div>

      {/* Compact Hero Banner with Gradient Overlay */}
      <div
        className="relative overflow-hidden rounded-xl border border-slate-800 bg-slate-950"
        style={{ minHeight: 112 }}
      >
        {/* Background artwork cropped cleanly on the right */}
        <img
          src="/chibi_agent.png"
          alt=""
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 right-0 h-full w-64 select-none object-cover object-[center_22%] opacity-40 sm:w-80"
        />
        {/* Multi-stop dark slate gradient overlay for legibility */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-gradient-to-r from-[#060911] via-[#060911]/90 to-[#060911]/25"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-gradient-to-t from-[#060911]/90 via-transparent to-transparent"
        />

        <div className="relative z-10 flex flex-col justify-between gap-2 px-5 py-4 sm:flex-row sm:items-end">
          <div>
            <p className="font-mono text-[11px] uppercase tracking-widest text-sky-400/90">
              Solana Autonomous Desk
            </p>
            <p className="mt-0.5 text-lg font-semibold tracking-tight text-slate-100">
              CHIBI Trading Console
            </p>
            {vm?.snapshotUpdatedAt && (
              <p className="mt-1 font-mono text-[11px] text-slate-400">
                Snapshot:{" "}
                <span className="text-slate-300">
                  {formatLocalTimeWithZone(vm.snapshotUpdatedAt)}
                </span>
                {vm.huntingLane ? ` · ${vm.huntingLane}` : ""}
              </p>
            )}
          </div>
          {vm?.latestRationale && (
            <p className="max-w-md truncate rounded-md border border-slate-800/90 bg-slate-950/75 px-2.5 py-1 font-mono text-[11px] text-slate-300 backdrop-blur-sm">
              {vm.latestRationale}
            </p>
          )}
        </div>
      </div>

      {/* Diagnostic / Stale Banner */}
      {(connection === "stale" || connection === "unavailable") && (
        <div
          role="alert"
          data-testid="telemetry-alert"
          className={`rounded-xl border px-4 py-2.5 text-xs ${
            connection === "stale"
              ? "border-amber-500/40 bg-amber-950/30 text-amber-200"
              : "border-rose-500/40 bg-rose-950/30 text-rose-200"
          }`}
        >
          <span className="font-mono font-semibold">
            {errorCode ? `[${errorCode}] ` : ""}
          </span>
          {errorDetail || "Telemetry endpoint unavailable."}
          {connection === "stale" && lastPollAt && (
            <span className="ml-1.5 text-amber-300/90">
              Showing last-known snapshot from {formatLocalTimeWithZone(lastPollAt)} (values dimmed until reconnected).
            </span>
          )}
        </div>
      )}

      {/* 5-Column Portfolio Summary Strip */}
      {vm && (
        <dl
          className={`grid grid-cols-2 gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs sm:grid-cols-3 lg:grid-cols-5 ${
            isStale ? "opacity-65" : ""
          }`}
        >
          <div>
            <dt className="text-[11px] uppercase tracking-wider text-slate-400">Cash SOL</dt>
            <dd
              data-testid="sol-equity"
              className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100"
            >
              {formatSol(vm.cashSol, 4)}
            </dd>
          </div>

          <div>
            <dt className="text-[11px] uppercase tracking-wider text-slate-400">Exposure SOL</dt>
            <dd
              data-testid="exposure-sol"
              className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100"
            >
              {vm.exposureSol === null ? "Unavailable" : formatSol(vm.exposureSol, 4)}
            </dd>
          </div>

          <div>
            <dt className="text-[11px] uppercase tracking-wider text-slate-400">Open / Lane Cap</dt>
            <dd
              data-testid="open-capacity"
              className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100"
            >
              Chart {vm.chartOpenCount}/{vm.maxChartPositions} · Whale {vm.whaleOpenCount}/
              {vm.maxWhalePositions}
            </dd>
          </div>

          <div>
            <dt className="text-[11px] uppercase tracking-wider text-slate-400">Daily PnL</dt>
            <dd
              data-testid="daily-pnl"
              className={`mt-1 font-mono text-sm font-semibold tabular-nums ${
                vm.dailyPnlSol > 0
                  ? "text-emerald-400"
                  : vm.dailyPnlSol < 0
                    ? "text-rose-400"
                    : "text-slate-200"
              }`}
            >
              {formatSignedSol(vm.dailyPnlSol, 4)}
            </dd>
            {vm.dailyMaxLossHit && (
              <dd className="mt-0.5 font-mono text-[11px] text-amber-300">
                Daily loss circuit breaker active
              </dd>
            )}
          </div>

          <div className="col-span-2 sm:col-span-1">
            <dt className="text-[11px] uppercase tracking-wider text-slate-400">
              Indicative Mark Equity
            </dt>
            <dd
              data-testid="mark-equity"
              className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100"
            >
              {vm.indicativeMarkEquitySol === null
                ? "Unavailable"
                : formatSol(vm.indicativeMarkEquitySol, 4)}
            </dd>
            <dd className="mt-0.5 text-[11px] text-slate-500">{vm.equityCoverageNote}</dd>
          </div>
        </dl>
      )}
    </header>
  );
}
