"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { OperatingMode, TelemetryPayload, TerminalStatePayload } from "@/lib/types";
import { ExpandedPositionPanel } from "./ExpandedPositionPanel";
import { ManualOrderPanel } from "./ManualOrderPanel";
import { PositionProtectionManager } from "./PositionProtectionManager";
import { TerminalTables } from "./TerminalTables";

const AUTHORITY_MODES: Array<{ mode: OperatingMode; label: string; desc: string }> = [
  { mode: "AUTO", label: "AUTO", desc: "CHIBI autonomously enters & manages positions" },
  { mode: "ASSISTED", label: "ASSISTED", desc: "AI proposes entries for operator approval" },
  { mode: "MANUAL", label: "MANUAL", desc: "Operator controls new entries; monitoring active" },
];

export function TerminalClient() {
  const [telemetry, setTelemetry] = useState<TelemetryPayload | null>(null);
  const [terminalState, setTerminalState] = useState<TerminalStatePayload | null>(null);
  const [selectedMint, setSelectedMint] = useState<string | null>(null);
  const [switchingMode, setSwitchingMode] = useState(false);
  const [proposalBusy, setProposalBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [connError, setConnError] = useState<string | null>(null);

  const flash = useCallback((kind: "ok" | "err", text: string) => {
    setToast({ kind, text });
    setTimeout(() => {
      setToast((prev) => (prev?.text === text ? null : prev));
    }, 5000);
  }, []);

  const refreshAll = useCallback(async () => {
    try {
      const [telRes, termRes] = await Promise.all([
        fetch("/api/telemetry", { cache: "no-store" }),
        fetch("/api/terminal/state", { cache: "no-store" }),
      ]);
      if (telRes.ok) {
        setTelemetry((await telRes.json()) as TelemetryPayload);
      }
      if (termRes.ok) {
        setTerminalState((await termRes.json()) as TerminalStatePayload);
        setConnError(null);
      } else {
        const errJson = await termRes.json().catch(() => ({}));
        setConnError(errJson?.detail || `Terminal API HTTP ${termRes.status}`);
      }
    } catch {
      setConnError("Unable to reach CHIBI Trading Terminal API.");
    }
  }, []);

  useEffect(() => {
    void refreshAll();
    const id = setInterval(() => void refreshAll(), 4000);
    return () => clearInterval(id);
  }, [refreshAll]);

  const openPositions = useMemo(() => {
    const all = telemetry?.active_positions ?? [];
    return all.filter((p) => (p.token_amount ?? 1) > 0 && !p.watch_started_at);
  }, [telemetry]);

  useEffect(() => {
    if (openPositions.length === 0) {
      setSelectedMint(null);
      return;
    }
    if (!selectedMint || !openPositions.some((p) => p.mint === selectedMint)) {
      setSelectedMint(openPositions[0].mint);
    }
  }, [openPositions, selectedMint]);

  const selectedPosition = useMemo(
    () => openPositions.find((p) => p.mint === selectedMint) ?? openPositions[0] ?? null,
    [openPositions, selectedMint],
  );

  const handleModeSwitch = async (mode: OperatingMode) => {
    if (switchingMode || terminalState?.operating_mode === mode) return;
    setSwitchingMode(true);
    try {
      const res = await fetch("/api/terminal/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ operating_mode: mode }),
      });
      const json = await res.json();
      if (!res.ok) {
        flash("err", json?.detail || "Mode switch failed");
      } else {
        flash("ok", `Trading authority switched to ${mode}`);
        await refreshAll();
      }
    } catch {
      flash("err", "Network error switching operating mode");
    } finally {
      setSwitchingMode(false);
    }
  };

  const handleProposalAction = async (proposalId: string, action: "approve" | "reject") => {
    setProposalBusy(proposalId);
    try {
      const res = await fetch(`/api/terminal/proposals/${encodeURIComponent(proposalId)}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const json = await res.json();
      if (!res.ok) {
        flash("err", json?.detail || `Proposal ${action} failed`);
      } else {
        flash("ok", action === "approve" ? `Approved proposal (${json.tx_signature || "executed"})` : "Proposal rejected");
        await refreshAll();
      }
    } catch {
      flash("err", `Network error during proposal ${action}`);
    } finally {
      setProposalBusy(null);
    }
  };

  const opMode = terminalState?.operating_mode ?? telemetry?.operating_mode ?? "AUTO";
  const solBalance = terminalState?.capital.sol_balance ?? telemetry?.sol_balance ?? 0;
  const reservedSol = terminalState?.capital.reserved_sol ?? 0;
  const availableSol = terminalState?.capital.available_sol ?? solBalance;
  const hardStopFloor = terminalState?.risk_floors.hard_stop_loss_pct ?? 0.25;
  const paperTxFee = terminalState?.risk_floors.paper_tx_fee_sol ?? 0.0005;
  const proposals = terminalState?.assisted_proposals ?? [];

  return (
    <main className="mx-auto max-w-[1440px] space-y-4 px-4 py-4 sm:px-6">
      {/* Top Portfolio Balance & Trading Authority Control Bar */}
      <section className="rounded-2xl border border-slate-800/90 bg-[#0b101d] p-4 shadow-lg">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          {/* Portfolio Capital Strip */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                Paper Cash SOL
              </div>
              <div className="font-mono text-base font-extrabold text-slate-100">
                {solBalance.toFixed(4)} <span className="text-xs font-normal text-slate-400">SOL</span>
              </div>
            </div>
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                Available / Reserved
              </div>
              <div className="font-mono text-sm font-bold text-cyan-300">
                {availableSol.toFixed(4)} <span className="text-slate-500">/ {reservedSol.toFixed(4)}</span>
              </div>
            </div>
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                Daily Realized PnL
              </div>
              <div
                className={`font-mono text-sm font-bold ${
                  (telemetry?.daily_pnl_sol ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {(telemetry?.daily_pnl_sol ?? 0) >= 0 ? "+" : ""}
                {(telemetry?.daily_pnl_sol ?? 0).toFixed(4)} SOL
              </div>
            </div>
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                Open Slots / State
              </div>
              <div className="font-mono text-sm font-bold text-slate-200">
                {openPositions.length}/{telemetry?.max_chart_positions ?? 1}{" "}
                <span className="text-[11px] font-normal text-slate-400">
                  ({telemetry?.focus_state ?? "SCANNING"})
                </span>
              </div>
            </div>
          </div>

          {/* Trading Authority Switcher */}
          <div className="flex flex-col items-start gap-1.5 lg:items-end">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Trading Authority (Persisted · Zero-Restart)
            </div>
            <div className="flex items-center gap-1 rounded-xl border border-slate-800 bg-slate-950 p-1">
              {AUTHORITY_MODES.map((m) => {
                const active = opMode === m.mode;
                return (
                  <button
                    key={m.mode}
                    type="button"
                    disabled={switchingMode}
                    title={m.desc}
                    onClick={() => void handleModeSwitch(m.mode)}
                    className={`rounded-lg px-3 py-1.5 text-xs font-bold tracking-wider transition-colors ${
                      active
                        ? m.mode === "AUTO"
                          ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/50"
                          : m.mode === "ASSISTED"
                            ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/50"
                            : "bg-amber-500/20 text-amber-200 border border-amber-500/50"
                        : "text-slate-400 hover:text-slate-200 border border-transparent"
                    }`}
                  >
                    {m.label}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </section>

      {connError && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
          {connError}
        </div>
      )}

      {toast && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs font-medium ${
            toast.kind === "ok"
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
              : "border-rose-500/40 bg-rose-500/10 text-rose-200"
          }`}
        >
          {toast.text}
        </div>
      )}

      {/* Assisted Mode Pending AI Entry Proposals */}
      {proposals.length > 0 && (
        <section className="rounded-2xl border border-cyan-500/40 bg-cyan-950/20 p-4 space-y-2.5">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-bold uppercase tracking-wider text-cyan-200">
              Pending AI Entry Proposals ({proposals.length}) — Operator Approval Required
            </h3>
          </div>
          <div className="grid gap-2.5 md:grid-cols-2">
            {proposals.map((prop) => (
              <div
                key={prop.proposal_id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b101d] p-3"
              >
                <div className="space-y-0.5">
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-slate-100">${prop.symbol}</span>
                    <span className="font-mono text-xs text-cyan-300">{prop.amount_sol.toFixed(4)} SOL</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                      {prop.strategy}
                    </span>
                    {prop.confidence != null && (
                      <span className="font-mono text-[10px] text-emerald-300">
                        {Math.round(prop.confidence * 100)}% conf
                      </span>
                    )}
                  </div>
                  <p className="max-w-md truncate text-[11px] text-slate-400">{prop.rationale}</p>
                </div>
                <div className="flex gap-1.5">
                  <button
                    type="button"
                    disabled={proposalBusy === prop.proposal_id}
                    onClick={() => void handleProposalAction(prop.proposal_id, "approve")}
                    className="rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                  >
                    Approve Buy
                  </button>
                  <button
                    type="button"
                    disabled={proposalBusy === prop.proposal_id}
                    onClick={() => void handleProposalAction(prop.proposal_id, "reject")}
                    className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-300 hover:border-rose-500/50 hover:text-rose-200 disabled:opacity-50"
                  >
                    Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Main Two-Column Workstation Grid: Left Order Ticket | Right Expanded Position & Chart */}
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="lg:col-span-4">
          <ManualOrderPanel
            watchlist={telemetry?.active_watchlist ?? []}
            openPositions={openPositions}
            activeCooldowns={terminalState?.active_cooldowns ?? telemetry?.active_cooldowns ?? []}
            availableSol={availableSol}
            hardStopFloorPct={hardStopFloor}
            selectedPosition={selectedPosition}
            onOrderSubmitted={(msg) => {
              flash("ok", msg);
              void refreshAll();
            }}
          />
        </div>
        <div className="lg:col-span-8 space-y-4">
          <ExpandedPositionPanel
            position={selectedPosition}
            paperTxFeeSol={paperTxFee}
            hardStopFloorPct={hardStopFloor}
            onActionDone={(msg) => {
              flash("ok", msg);
              void refreshAll();
            }}
          />
          <PositionProtectionManager
            mint={selectedPosition?.mint ?? null}
            symbol={selectedPosition?.symbol ?? null}
            openedAt={selectedPosition?.opened_at ?? null}
            tokenDecimals={selectedPosition?.token_decimals ?? 6}
            onUpdated={(msg) => {
              flash("ok", msg);
              void refreshAll();
            }}
          />
        </div>
      </section>

      {/* Bottom Tables: Active Trades, Pending Orders, Recent Executions & Attribution, Audit Log */}
      <TerminalTables
        openPositions={openPositions}
        selectedMint={selectedPosition?.mint ?? null}
        onSelectPosition={(m) => setSelectedMint(m)}
        conditionalOrders={terminalState?.pending_orders ?? []}
        recentTrades={telemetry?.recent_trades ?? []}
        aiOnlySummary={terminalState?.ai_only_summary ?? telemetry?.ai_only_closed_trades_summary}
        combinedSummary={terminalState?.combined_summary ?? telemetry?.closed_trades_summary}
        auditLog={terminalState?.audit_log ?? []}
        onOrderCancelled={(msg) => {
          flash("ok", msg);
          void refreshAll();
        }}
      />
    </main>
  );
}
