"use client";

import { useState } from "react";
import { Check, Copy, ExternalLink } from "lucide-react";
import {
  formatRelativeTime,
  formatSignedPct,
  formatSignedSol,
  formatSol,
  formatUsdCompact,
  truncateAddress,
} from "@/lib/formatters";
import { WorkstationPosition, WorkstationViewModel } from "@/lib/workstation-adapter";

interface Props {
  position: WorkstationPosition | null;
  vm: WorkstationViewModel;
  stale: boolean;
}

export function SelectedPositionPanel({ position, vm, stale }: Props) {
  const [copiedMint, setCopiedMint] = useState(false);

  async function copyMint(mint: string) {
    try {
      await navigator.clipboard.writeText(mint);
      setCopiedMint(true);
      setTimeout(() => setCopiedMint(false), 1500);
    } catch {
      // Clipboard unavailable
    }
  }

  return (
    <div className={`grid grid-cols-1 gap-4 lg:grid-cols-3 ${stale ? "opacity-65" : ""}`}>
      {/* Left 2/3: Selected Active Position */}
      <section
        aria-label="Selected active position"
        className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2.5">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Selected Active Position
          </h2>
          {position && (
            <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px]">
              <span className="rounded border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-sky-300">
                {position.laneLabel} · {position.strategy}
              </span>
              {position.watchingReentry && (
                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-amber-300">
                  WATCHING REENTRY
                </span>
              )}
            </div>
          )}
        </div>

        {!position ? (
          <div
            data-testid="empty-position-state"
            className="py-8 text-center text-xs text-slate-400"
          >
            No open positions.
          </div>
        ) : (
          <div className="mt-3 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-base font-semibold text-slate-100">
                  ${position.symbol}
                </span>
                <span className="font-mono text-xs text-slate-400" title={position.mint}>
                  {truncateAddress(position.mint, 6, 6)}
                </span>
                <button
                  type="button"
                  onClick={() => copyMint(position.mint)}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-sky-500/50 hover:text-sky-300"
                >
                  {copiedMint ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
                  {copiedMint ? "Copied" : "Copy"}
                </button>
              </div>
              <div className="flex items-center gap-3 font-mono text-[11px]">
                <a
                  href={`https://dexscreener.com/solana/${position.mint}`}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-sky-400 hover:underline"
                >
                  DexScreener <ExternalLink className="h-3 w-3" />
                </a>
                <a
                  href={`https://solscan.io/token/${position.mint}`}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-slate-400 hover:text-slate-200 hover:underline"
                >
                  Solscan <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            </div>

            <dl className="grid grid-cols-2 gap-3 rounded-lg border border-slate-800/80 bg-slate-950/60 p-3 font-mono text-xs tabular-nums sm:grid-cols-4">
              <div>
                <dt className="font-sans text-[11px] text-slate-400">Entry SOL</dt>
                <dd className="mt-0.5 text-slate-100">{formatSol(position.entrySol, 4)}</dd>
              </div>
              <div>
                <dt className="font-sans text-[11px] text-slate-400">Remaining Basis</dt>
                <dd className="mt-0.5 text-slate-100">
                  {formatSol(position.remainingBasisSol, 4)}
                </dd>
              </div>
              <div>
                <dt className="font-sans text-[11px] text-slate-400">Indicative Mark</dt>
                <dd className="mt-0.5 text-slate-100">
                  {position.markedValueSol === null
                    ? "Unavailable"
                    : formatSol(position.markedValueSol, 4)}
                </dd>
              </div>
              <div>
                <dt className="font-sans text-[11px] text-slate-400">Mark PnL (gross)</dt>
                <dd
                  className={`mt-0.5 font-semibold ${
                    position.markedPnlSol === null
                      ? "text-slate-400"
                      : position.markedPnlSol > 0
                        ? "text-emerald-400"
                        : position.markedPnlSol < 0
                          ? "text-rose-400"
                          : "text-slate-200"
                  }`}
                >
                  {position.markedPnlSol === null
                    ? "Unknown"
                    : `${formatSignedSol(position.markedPnlSol, 4)} (${formatSignedPct(position.markedPnlPct)})`}
                </dd>
              </div>
            </dl>

            <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
              <span
                className={`rounded border px-2 py-0.5 ${
                  position.effectiveHardStopPct !== null
                    ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                    : "border-slate-800 bg-slate-950 text-slate-400"
                }`}
              >
                SL: -
                {position.effectiveHardStopPct !== null
                  ? `${(position.effectiveHardStopPct * 100).toFixed(0)}% (tightened)`
                  : "10%"}
              </span>
              <span
                className={`rounded border px-2 py-0.5 ${
                  position.breakevenArmed
                    ? "border-cyan-500/40 bg-cyan-500/10 text-cyan-300"
                    : "border-slate-800 bg-slate-950 text-slate-500"
                }`}
              >
                BE: {position.breakevenArmed ? "ARMED" : "OFF"}
              </span>
              <span
                className={`rounded border px-2 py-0.5 ${
                  position.trailArmed
                    ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                    : "border-slate-800 bg-slate-950 text-slate-500"
                }`}
              >
                Trail: {position.trailArmed ? "ARMED" : "OFF"}
              </span>
              <span
                className={`rounded border px-2 py-0.5 ${
                  position.partialTpTaken
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                    : "border-slate-800 bg-slate-950 text-slate-500"
                }`}
              >
                Partial TP:{" "}
                {position.partialTpTaken
                  ? `TAKEN (${formatSignedSol(position.realizedPartialPnlSol, 4)})`
                  : "PENDING"}
              </span>
              {position.lastLiquidityUsd !== null && (
                <span className="text-slate-400">
                  Liq {formatUsdCompact(position.lastLiquidityUsd)}
                </span>
              )}
              {position.last5mBuyRatio !== null && (
                <span className="text-slate-400">
                  5m Buys {Math.round(position.last5mBuyRatio * 100)}%
                </span>
              )}
            </div>

            {position.pendingExitReason && (
              <div
                role="alert"
                className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 font-mono text-[11px] text-amber-200"
              >
                PENDING EXIT (awaiting executable quote): {position.pendingExitReason}
              </div>
            )}

            {/* Latest AI Position Assessment */}
            <div className="rounded-lg border border-slate-800/80 bg-slate-950/60 p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                <span className="font-sans text-[11px] font-medium uppercase tracking-wider text-slate-400">
                  AI Position Assessment
                </span>
                {position.lastAiAssessment ? (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                        position.lastAiAssessment.action === "EXIT"
                          ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                          : position.lastAiAssessment.action === "PROTECT"
                            ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                            : position.lastAiAssessment.action === "HOLD"
                              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                              : "border-slate-700 bg-slate-800 text-slate-300"
                      }`}
                    >
                      {position.lastAiAssessment.action}{" "}
                      {Math.round(position.lastAiAssessment.confidence * 100)}%
                    </span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                      {position.lastAiAssessment.source === "gemini_live"
                        ? "Gemini Live"
                        : position.lastAiAssessment.source === "deterministic_fallback"
                          ? "Fallback"
                          : "API Error"}
                    </span>
                    <span className="text-[10px] text-slate-400">
                      {formatRelativeTime(position.lastAiAssessment.assessed_at)}
                    </span>
                  </div>
                ) : (
                  <span className="text-[11px] text-slate-500">Awaiting first assessment</span>
                )}
              </div>
              {position.lastAiAssessment?.rationale && (
                <p className="mt-1.5 font-mono text-[11px] text-slate-400">
                  {position.lastAiAssessment.rationale}
                </p>
              )}
            </div>
          </div>
        )}
      </section>

      {/* Right 1/3: Runtime, Risk & Provider Status */}
      <section
        aria-label="Runtime and risk status"
        className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
      >
        <h2 className="border-b border-slate-800 pb-2.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
          Runtime &amp; Risk Status
        </h2>

        <dl className="mt-3 space-y-2 font-mono text-[11px]">
          <div className="flex items-center justify-between gap-2">
            <dt className="font-sans text-slate-400">Entry Strategy</dt>
            <dd className="text-sky-300">
              {vm.aiDirectedEntryEnabled
                ? "AI_DIRECTED_ENTRY (paper)"
                : vm.enabledChartStrategies.join(", ") || "—"}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="font-sans text-slate-400">Entry Gate</dt>
            <dd className={vm.dailyMaxLossHit ? "font-semibold text-amber-300" : "text-emerald-400"}>
              {vm.dailyMaxLossHit ? "HALTED (Daily Loss Limit)" : "OPEN"}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="font-sans text-slate-400">Focus Machine</dt>
            <dd className="text-slate-200">{vm.focusState}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="font-sans text-slate-400">Active Cooldowns</dt>
            <dd className="tabular-nums text-slate-200">{vm.activeCooldowns.length}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="font-sans text-slate-400">Birdeye</dt>
            <dd className="text-right text-slate-200">
              {vm.providerTelemetry?.birdeye ? (
                vm.providerTelemetry.birdeye.configured ? (
                  <span className={vm.providerTelemetry.birdeye.cu_hard_stopped || vm.providerTelemetry.birdeye.active_backoff ? "text-amber-300" : "text-emerald-300"}>
                    {vm.providerTelemetry.birdeye.requests_total} req · {vm.providerTelemetry.birdeye.cu_used_month.toLocaleString()} CU ({vm.providerTelemetry.birdeye.cu_budget_pct.toFixed(2)}%) · 429:{vm.providerTelemetry.birdeye.http_429_count} · WS:{vm.providerTelemetry.birdeye.ws_connected ? "on" : vm.providerTelemetry.birdeye.ws_status}
                  </span>
                ) : (
                  <span className="text-amber-300">unconfigured (fallback active)</span>
                )
              ) : (
                <span className="text-slate-500">not reported</span>
              )}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="font-sans text-slate-400">GeckoTerminal</dt>
            <dd className="text-right text-slate-300">
              {vm.providerTelemetry?.geckoterminal ? (
                <span className={vm.providerTelemetry.geckoterminal.active_backoff ? "text-amber-300" : "text-slate-300"}>
                  {vm.providerTelemetry.geckoterminal.requests_last_60s}/{vm.providerTelemetry.geckoterminal.max_requests_per_window} (60s) · 429:{vm.providerTelemetry.geckoterminal.http_429_count}
                </span>
              ) : (
                <span className="text-slate-500">not reported</span>
              )}
            </dd>
          </div>
        </dl>

        {/* Collapsible Secondary Diagnostics */}
        <details className="mt-3 rounded-lg border border-slate-800/80 bg-slate-950/60 px-3 py-2 text-[11px]">
          <summary className="cursor-pointer select-none font-medium text-slate-300 hover:text-sky-300">
            Diagnostics, context indicators &amp; cooldowns
          </summary>
          <div className="mt-2 space-y-2 border-t border-slate-800 pt-2 font-mono text-slate-400">
            {vm.candidates.length > 0 && (
              <div className="space-y-1 border-b border-slate-800/80 pb-2">
                <div className="font-sans text-[10px] uppercase tracking-wider text-slate-500">
                  Legacy Context (Non-Gating)
                </div>
                {vm.candidates.map((c) => (
                  <div key={c.mint} className="flex items-center justify-between gap-2 text-[10px]">
                    <span className="text-slate-300">${c.symbol}</span>
                    <span className="text-slate-500">
                      setup:{c.legacySetupType} · L2:{c.legacyLeg2Score?.toFixed(0) ?? "—"} · BT:
                      {c.legacyBreakoutScore ?? "—"}/{c.legacyBreakoutState ?? "—"}
                    </span>
                  </div>
                ))}
              </div>
            )}
            <div>
              Whale webhook:{" "}
              <span className="text-slate-200">
                {vm.whaleDiscovery?.enabled ? "enabled" : "disabled"}
              </span>{" "}
              ({vm.whaleDiscovery?.tracked_wallet_count ?? 0} wallets,{" "}
              {vm.whaleDiscovery?.events_today ?? 0} events today)
            </div>
            <div>
              X discovery:{" "}
              <span className="text-slate-200">
                {vm.xDiscovery?.enabled ? "enabled" : "disabled"}
              </span>{" "}
              ({vm.xDiscovery?.tweets_today ?? 0}/{vm.xDiscovery?.daily_cap ?? 0} tweets)
            </div>
            {vm.activeCooldowns.length > 0 && (
              <div className="max-h-24 space-y-1 overflow-y-auto pt-1">
                {vm.activeCooldowns.slice(0, 8).map((c) => (
                  <div key={c.mint} className="flex items-center justify-between gap-2 text-[10px]">
                    <span className="truncate text-slate-300">{truncateAddress(c.mint)}</span>
                    <span className="truncate text-slate-500">{c.reason}</span>
                    <span className="shrink-0 text-slate-500">{formatRelativeTime(c.expires_at)}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </details>
      </section>
    </div>
  );
}
