"use client";

import { useState } from "react";
import type { LiveJupiterPnl } from "@/lib/types";
import { CandlestickChart } from "./CandlestickChart";

interface ExpandedPositionPanelProps {
  position: LiveJupiterPnl | null;
  paperTxFeeSol: number;
  hardStopFloorPct: number;
  onActionDone: (message: string) => void;
}

function formatDuration(openedAt?: string | null): string {
  if (!openedAt) return "—";
  const ms = Date.now() - new Date(openedAt).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "0s";
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

function formatUsd(val?: number | null): string {
  if (val == null || !Number.isFinite(val) || val <= 0) return "—";
  if (val < 0.0001) return `$${val.toExponential(2)}`;
  if (val < 1) return `$${val.toFixed(6)}`;
  return `$${val.toFixed(4)}`;
}

export function ExpandedPositionPanel({
  position,
  paperTxFeeSol,
  hardStopFloorPct,
  onActionDone,
}: ExpandedPositionPanelProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editProtOpen, setEditProtOpen] = useState(false);
  const [slPctInput, setSlPctInput] = useState("");
  const [slPxInput, setSlPxInput] = useState("");
  const [tpPctInput, setTpPctInput] = useState("");
  const [tpPxInput, setTpPxInput] = useState("");
  const [trailPctInput, setTrailPctInput] = useState("");

  if (!position) {
    return (
      <div className="flex h-full min-h-[420px] flex-col items-center justify-center rounded-2xl border border-slate-800/90 bg-[#0b101d] p-8 text-center">
        <div className="mb-2 text-sm font-bold text-slate-300">NO ACTIVE POSITION SELECTED</div>
        <p className="max-w-md text-xs text-slate-500">
          When CHIBI or the operator opens a paper position, select it from the Active Trades table to inspect live
          candlesticks, Decision 1 open-position assessments, protection floors, and quick execution controls.
        </p>
      </div>
    );
  }

  const isOperator = position.management_ownership === "OPERATOR_MANAGED";
  const decimals = position.token_decimals ?? 6;
  const remTokens = (position.token_amount ?? 0) / 10 ** decimals;
  const estNetPnlSol =
    (position.realized_partial_pnl_sol || 0) +
    (position.current_sol_value - (position.remaining_cost_basis_sol || position.entry_sol) - paperTxFeeSol * 2);
  const estNetPnlPct =
    position.initial_entry_sol > 0 ? (estNetPnlSol / position.initial_entry_sol) * 100 : position.pnl_pct;
  const effSlPct = position.effective_hard_stop_pct ?? hardStopFloorPct;

  const postPositionAction = async (action: "ownership" | "protection" | "sell", body: Record<string, unknown>, label: string) => {
    setBusy(true);
    setError(null);
    const idemKey =
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `pos-${Date.now()}`;
    try {
      const res = await fetch(`/api/terminal/positions/${encodeURIComponent(position.mint)}/${action}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Idempotency-Key": idemKey,
        },
        body: JSON.stringify({ ...body, opened_at: position.opened_at }),
      });
      const json = await res.json();
      if (!res.ok) {
        setError(json?.detail || `${label} failed (${res.status})`);
      } else {
        setEditProtOpen(false);
        onActionDone(label);
      }
    } catch {
      setError(`Network error performing ${label}.`);
    } finally {
      setBusy(false);
    }
  };

  const assess = position.last_ai_assessment;

  return (
    <div className="rounded-2xl border border-slate-800/90 bg-[#0b101d] p-4 shadow-lg space-y-4">
      {/* Header Row */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800/80 pb-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-extrabold text-slate-100">${position.symbol}</h2>
            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] font-semibold text-slate-300">
              {position.entry_origin || "AI"} ENTRY
            </span>
            <span
              className={`rounded border px-2 py-0.5 text-[10px] font-bold ${
                isOperator
                  ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                  : "border-cyan-500/40 bg-cyan-500/10 text-cyan-300"
              }`}
            >
              {isOperator ? "OPERATOR MANAGED" : "AI MANAGED"}
            </span>
            <span className="rounded border border-slate-800 bg-slate-950 px-2 py-0.5 text-[10px] font-mono text-slate-400">
              {position.strategy}
            </span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-500">
            <span>Mint: {position.mint.slice(0, 8)}…{position.mint.slice(-6)}</span>
            {position.pair_address && (
              <span>Pool: {position.pair_address.slice(0, 6)}… ({position.dex_id || "DEX"})</span>
            )}
            <span>Hold: {formatDuration(position.opened_at)}</span>
          </div>
        </div>

        {/* Ownership & Protection Quick Buttons */}
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void postPositionAction(
                "ownership",
                { management_ownership: isOperator ? "AI_MANAGED" : "OPERATOR_MANAGED" },
                isOperator ? `Delegated $${position.symbol} to AI` : `Took control of $${position.symbol}`,
              )
            }
            className={`rounded-lg border px-2.5 py-1.5 text-xs font-bold transition-colors ${
              isOperator
                ? "border-cyan-500/50 bg-cyan-500/15 text-cyan-200 hover:bg-cyan-500/25"
                : "border-amber-500/50 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25"
            }`}
          >
            {isOperator ? "Delegate to AI" : "Take Control"}
          </button>

          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void postPositionAction("protection", { set_breakeven: true }, `Armed Breakeven on $${position.symbol}`)
            }
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-emerald-500/50"
          >
            Set Breakeven
          </button>

          <button
            type="button"
            onClick={() => setEditProtOpen((v) => !v)}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-semibold text-slate-200 hover:border-cyan-500/50"
          >
            Edit Protection
          </button>
        </div>
      </div>

      {/* Genuine Candlestick Chart */}
      <CandlestickChart
        pairAddress={position.pair_address}
        mint={position.mint}
        symbol={position.symbol}
        entryPriceUsd={position.entry_price_usd}
        currentPriceUsd={position.current_price_usd}
        stopLossPriceUsd={position.stop_loss_price_usd}
        takeProfitPriceUsd={position.take_profit_price_usd}
      />

      {/* Metrics Grid */}
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-2.5">
          <div className="text-[10px] uppercase text-slate-500">Entry / Current USD</div>
          <div className="mt-0.5 font-mono text-xs font-semibold text-slate-200">
            {formatUsd(position.entry_price_usd)} / {formatUsd(position.current_price_usd)}
          </div>
        </div>
        <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-2.5">
          <div className="text-[10px] uppercase text-slate-500">Basis / Est. Liq Val</div>
          <div className="mt-0.5 font-mono text-xs font-semibold text-slate-200">
            {position.remaining_cost_basis_sol.toFixed(4)} / {position.current_sol_value.toFixed(4)} SOL
          </div>
          <div className="text-[10px] font-mono text-slate-500">
            Qty: {remTokens.toLocaleString(undefined, { maximumFractionDigits: 2 })}
          </div>
        </div>
        <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-2.5">
          <div className="text-[10px] uppercase text-slate-500">Gross / Est. Net PnL</div>
          <div
            className={`mt-0.5 font-mono text-xs font-bold ${
              estNetPnlSol >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {position.pnl_pct >= 0 ? "+" : ""}
            {position.pnl_pct.toFixed(1)}% / {estNetPnlPct >= 0 ? "+" : ""}
            {estNetPnlPct.toFixed(1)}%
          </div>
          <div className="text-[10px] font-mono text-slate-500">
            Realized partial: {position.realized_partial_pnl_sol >= 0 ? "+" : ""}
            {position.realized_partial_pnl_sol.toFixed(4)} SOL
          </div>
        </div>
        <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-2.5">
          <div className="text-[10px] uppercase text-slate-500">MFE / MAE / Protection</div>
          <div className="mt-0.5 font-mono text-xs font-semibold text-slate-200">
            <span className="text-emerald-400">+{Number(position.mfe_pct || 0).toFixed(1)}%</span> /{" "}
            <span className="text-rose-400">{Number(position.mae_pct || 0).toFixed(1)}%</span>
          </div>
          <div className="text-[10px] font-mono text-slate-400">
            SL -{(effSlPct * 100).toFixed(0)}%
            {position.breakeven_armed ? " · BE" : ""}
            {position.trail_armed || position.trailing_stop_pct ? " · TRAIL" : ""}
          </div>
        </div>
      </div>

      {/* Expandable Edit Protection Form */}
      {editProtOpen && (
        <div className="rounded-xl border border-cyan-500/30 bg-slate-950/90 p-3 space-y-2.5">
          <div className="text-xs font-bold text-cyan-200">
            Edit Position Protection (Mandatory SL Floor: -{(hardStopFloorPct * 100).toFixed(0)}%)
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
            <div>
              <label className="block text-[10px] text-slate-400">SL %</label>
              <input
                type="number"
                step="1"
                value={slPctInput}
                onChange={(e) => setSlPctInput(e.target.value)}
                placeholder={`${(effSlPct * 100).toFixed(0)}`}
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[10px] text-slate-400">SL Price USD</label>
              <input
                type="number"
                step="any"
                value={slPxInput}
                onChange={(e) => setSlPxInput(e.target.value)}
                placeholder="optional"
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[10px] text-slate-400">TP %</label>
              <input
                type="number"
                step="5"
                value={tpPctInput}
                onChange={(e) => setTpPctInput(e.target.value)}
                placeholder="optional"
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[10px] text-slate-400">TP Price USD</label>
              <input
                type="number"
                step="any"
                value={tpPxInput}
                onChange={(e) => setTpPxInput(e.target.value)}
                placeholder="optional"
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[10px] text-slate-400">Trail %</label>
              <input
                type="number"
                step="1"
                value={trailPctInput}
                onChange={(e) => setTrailPctInput(e.target.value)}
                placeholder="optional"
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-100"
              />
            </div>
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setEditProtOpen(false)}
              className="rounded border border-slate-700 px-3 py-1 text-xs text-slate-300"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                const payload: Record<string, unknown> = {};
                if (slPctInput) payload.stop_loss_pct = Number(slPctInput) / 100;
                if (slPxInput) payload.stop_loss_price_usd = Number(slPxInput);
                if (tpPctInput) payload.take_profit_pct = Number(tpPctInput) / 100;
                if (tpPxInput) payload.take_profit_price_usd = Number(tpPxInput);
                if (trailPctInput) payload.trailing_stop_pct = Number(trailPctInput) / 100;
                void postPositionAction("protection", payload, `Updated protection on $${position.symbol}`);
              }}
              className="rounded bg-cyan-500 px-3 py-1 text-xs font-bold text-slate-950 hover:bg-cyan-400"
            >
              Save Protection
            </button>
          </div>
        </div>
      )}

      {/* Quick Sell Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/80 bg-slate-950/60 p-2.5">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          Quick Paper Exit
        </span>
        <div className="flex flex-wrap gap-1.5">
          {[25, 50, 75, 100].map((pct) => (
            <button
              key={pct}
              type="button"
              disabled={busy}
              onClick={() =>
                void postPositionAction(
                  "sell",
                  { sell_pct: pct },
                  `Quick sold ${pct}% of $${position.symbol}`,
                )
              }
              className={`rounded-lg border px-3 py-1 text-xs font-bold transition-colors ${
                pct === 100
                  ? "border-rose-500/60 bg-rose-500/20 text-rose-200 hover:bg-rose-500/35"
                  : "border-slate-700 bg-slate-900 text-slate-200 hover:border-rose-500/50 hover:text-rose-200"
              }`}
            >
              Sell {pct}%
            </button>
          ))}
        </div>
      </div>

      {/* Latest Decision 1 Open-Position Assessment */}
      <div className="rounded-xl border border-slate-800/80 bg-slate-950/70 p-3">
        <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
            Decision 1 Open-Position Assessment
          </span>
          {assess ? (
            <div className="flex items-center gap-1.5">
              <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] font-bold text-cyan-300">
                {assess.action} ({Math.round(assess.confidence * 100)}%)
              </span>
              <span className="text-[10px] font-mono text-slate-500">{assess.source}</span>
              {isOperator && (
                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-300">
                  ADVISORY ONLY
                </span>
              )}
            </div>
          ) : (
            <span className="text-[10px] text-slate-500">Awaiting first scheduled assessment</span>
          )}
        </div>
        <p className="text-xs text-slate-400">
          {assess?.rationale || position.entry_rationale || "No assessment rationale recorded yet."}
        </p>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}
    </div>
  );
}
