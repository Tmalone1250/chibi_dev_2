"use client";

import { useState } from "react";
import type {
  ClosedTrade,
  ClosedTradesSummary,
  ConditionalOrder,
  LiveJupiterPnl,
  OperatorAuditEntry,
} from "@/lib/types";

interface TerminalTablesProps {
  openPositions: LiveJupiterPnl[];
  selectedMint: string | null;
  onSelectPosition: (mint: string) => void;
  conditionalOrders: ConditionalOrder[];
  recentTrades: ClosedTrade[];
  aiOnlySummary?: ClosedTradesSummary;
  combinedSummary?: ClosedTradesSummary;
  auditLog: OperatorAuditEntry[];
  onOrderCancelled: (message: string) => void;
}

export function TerminalTables({
  openPositions,
  selectedMint,
  onSelectPosition,
  conditionalOrders,
  recentTrades,
  aiOnlySummary,
  combinedSummary,
  auditLog,
  onOrderCancelled,
}: TerminalTablesProps) {
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [summaryScope, setSummaryScope] = useState<"combined" | "ai_only">("combined");
  const [activeBottomTab, setActiveBottomTab] = useState<"orders" | "executions" | "audit">("orders");

  const activeSummary = summaryScope === "ai_only" ? aiOnlySummary : combinedSummary;

  const handleCancelOrder = async (orderId: string) => {
    setCancellingId(orderId);
    try {
      const res = await fetch(`/api/terminal/orders/${encodeURIComponent(orderId)}`, {
        method: "DELETE",
      });
      if (res.ok) {
        onOrderCancelled(`Cancelled order ${orderId}`);
      }
    } finally {
      setCancellingId(null);
    }
  };

  return (
    <div className="space-y-4">
      {/* Scrollable Active Trades Table */}
      <div className="rounded-2xl border border-slate-800/90 bg-[#0b101d] p-4 shadow-lg">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-xs font-bold uppercase tracking-wider text-slate-200">
            Active Trades ({openPositions.length})
          </h3>
          <span className="text-[11px] text-slate-500">Click any row to inspect & manage</span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-500">
                <th className="pb-2 pr-3">Token</th>
                <th className="pb-2 pr-3">Origin</th>
                <th className="pb-2 pr-3">Ownership</th>
                <th className="pb-2 pr-3 text-right">Invested</th>
                <th className="pb-2 pr-3 text-right">Current Val</th>
                <th className="pb-2 pr-3 text-right">Est. PnL</th>
                <th className="pb-2 pr-3">Latest AI</th>
                <th className="pb-2">Protection</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {openPositions.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-6 text-center text-slate-500">
                    No active paper positions open.
                  </td>
                </tr>
              ) : (
                openPositions.map((p) => {
                  const selected = p.mint === selectedMint;
                  return (
                    <tr
                      key={`${p.mint}-${p.opened_at}`}
                      onClick={() => onSelectPosition(p.mint)}
                      className={`cursor-pointer transition-colors ${
                        selected ? "bg-cyan-500/10" : "hover:bg-slate-900/70"
                      }`}
                    >
                      <td className="py-2.5 pr-3 font-bold text-slate-100">
                        ${p.symbol}
                        <span className="ml-1.5 font-mono text-[10px] font-normal text-slate-500">
                          {p.strategy}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-300">
                        {p.entry_origin || "AI"}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                            p.management_ownership === "OPERATOR_MANAGED"
                              ? "bg-amber-500/15 text-amber-300"
                              : "bg-cyan-500/15 text-cyan-300"
                          }`}
                        >
                          {p.management_ownership === "OPERATOR_MANAGED" ? "OPERATOR" : "AI"}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-right font-mono text-slate-300">
                        {p.remaining_cost_basis_sol.toFixed(4)} SOL
                      </td>
                      <td className="py-2.5 pr-3 text-right font-mono text-slate-200">
                        {p.current_sol_value.toFixed(4)} SOL
                      </td>
                      <td
                        className={`py-2.5 pr-3 text-right font-mono font-bold ${
                          p.pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {p.pnl_pct >= 0 ? "+" : ""}
                        {p.pnl_pct.toFixed(1)}%
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-300">
                        {p.last_ai_assessment
                          ? `${p.last_ai_assessment.action} (${Math.round(p.last_ai_assessment.confidence * 100)}%)`
                          : "—"}
                      </td>
                      <td className="py-2.5 font-mono text-[11px] text-slate-400">
                        SL -{((p.effective_hard_stop_pct ?? 0.25) * 100).toFixed(0)}%
                        {p.breakeven_armed ? " · BE" : ""}
                        {p.trail_armed ? " · TR" : ""}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Bottom Tabs: Pending Orders | Recent Executions & Attribution | Operator Audit Log */}
      <div className="rounded-2xl border border-slate-800/90 bg-[#0b101d] p-4 shadow-lg">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/70 p-0.5">
            {(
              [
                ["orders", `Pending & Conditional Orders (${conditionalOrders.length})`],
                ["executions", `Recent Executions & Attribution (${recentTrades.length})`],
                ["audit", `Operator Audit (${auditLog.length})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setActiveBottomTab(key)}
                className={`rounded-md px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                  activeBottomTab === key
                    ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                    : "text-slate-400 hover:text-slate-200 border border-transparent"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {activeBottomTab === "executions" && activeSummary && (
            <div className="flex items-center gap-2 text-[11px] font-mono">
              <button
                type="button"
                onClick={() => setSummaryScope(summaryScope === "combined" ? "ai_only" : "combined")}
                className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-cyan-300 hover:border-cyan-500/50"
              >
                Scope: {summaryScope === "ai_only" ? "AI-Only" : "Combined"}
              </button>
              <span className="text-slate-400">
                WR: {activeSummary.win_rate_pct != null ? `${activeSummary.win_rate_pct}%` : "N/A"} · Net:{" "}
                <span
                  className={
                    (activeSummary.net_pnl_sol ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                  }
                >
                  {activeSummary.net_pnl_sol != null
                    ? `${activeSummary.net_pnl_sol >= 0 ? "+" : ""}${activeSummary.net_pnl_sol.toFixed(4)} SOL`
                    : "N/A"}
                </span>
              </span>
            </div>
          )}
        </div>

        {activeBottomTab === "orders" && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-500">
                  <th className="pb-2 pr-3">Token</th>
                  <th className="pb-2 pr-3">Side / Type</th>
                  <th className="pb-2 pr-3 text-right">Amount</th>
                  <th className="pb-2 pr-3 text-right">Trigger / Limit</th>
                  <th className="pb-2 pr-3">Status</th>
                  <th className="pb-2 pr-3 text-right">Reserved</th>
                  <th className="pb-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {conditionalOrders.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-6 text-center text-slate-500">
                      No conditional or limit orders recorded.
                    </td>
                  </tr>
                ) : (
                  conditionalOrders.map((o) => {
                    const canCancel = o.status === "PENDING" || o.status === "TRIGGERED" || o.status === "AWAITING_QUOTE";
                    return (
                      <tr key={o.order_id} className="hover:bg-slate-900/50">
                        <td className="py-2 pr-3 font-bold text-slate-200">${o.symbol}</td>
                        <td className="py-2 pr-3 font-mono text-[11px]">
                          <span className={o.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>
                            {o.side}
                          </span>{" "}
                          <span className="text-slate-400">{o.order_type}</span>
                        </td>
                        <td className="py-2 pr-3 text-right font-mono text-slate-300">
                          {o.side === "BUY"
                            ? `${Number(o.amount_sol || 0).toFixed(4)} SOL`
                            : o.sell_pct
                              ? `${o.sell_pct}%`
                              : `${o.token_amount || 0} raw`}
                        </td>
                        <td className="py-2 pr-3 text-right font-mono text-slate-200">
                          {o.limit_price_usd
                            ? `$${o.limit_price_usd.toFixed(6)}`
                            : o.trigger_price_usd
                              ? `$${o.trigger_price_usd.toFixed(6)}`
                              : o.trailing_pct
                                ? `-${o.trailing_pct}% trail`
                                : "—"}
                        </td>
                        <td className="py-2 pr-3">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                              o.status === "FILLED"
                                ? "bg-emerald-500/15 text-emerald-300"
                                : o.status === "PENDING" || o.status === "AWAITING_QUOTE"
                                  ? "bg-cyan-500/15 text-cyan-300"
                                  : "bg-slate-800 text-slate-400"
                            }`}
                          >
                            {o.status}
                          </span>
                        </td>
                        <td className="py-2 pr-3 text-right font-mono text-slate-400">
                          {o.reserved_sol > 0 ? `${o.reserved_sol.toFixed(4)} SOL` : o.reserved_tokens > 0 ? `${o.reserved_tokens} raw` : "—"}
                        </td>
                        <td className="py-2 text-right">
                          {canCancel ? (
                            <button
                              type="button"
                              disabled={cancellingId === o.order_id}
                              onClick={() => void handleCancelOrder(o.order_id)}
                              className="rounded border border-rose-500/40 bg-rose-500/10 px-2 py-0.5 text-[11px] font-semibold text-rose-300 hover:bg-rose-500/20"
                            >
                              {cancellingId === o.order_id ? "..." : "Cancel"}
                            </button>
                          ) : (
                            <span className="text-[10px] text-slate-600">{o.error_detail || "—"}</span>
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        )}

        {activeBottomTab === "executions" && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-500">
                  <th className="pb-2 pr-3">Token</th>
                  <th className="pb-2 pr-3">Attribution</th>
                  <th className="pb-2 pr-3">Exit Category</th>
                  <th className="pb-2 pr-3 text-right">Entry / Exit SOL</th>
                  <th className="pb-2 pr-3 text-right">Net PnL</th>
                  <th className="pb-2">Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {recentTrades.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-6 text-center text-slate-500">
                      No closed trade lifecycles recorded yet.
                    </td>
                  </tr>
                ) : (
                  recentTrades.slice(0, 25).map((t) => (
                    <tr key={t.id} className="hover:bg-slate-900/50">
                      <td className="py-2 pr-3 font-bold text-slate-200">${t.symbol}</td>
                      <td className="py-2 pr-3 font-mono text-[11px] text-cyan-300">
                        <div>{t.attribution || `${t.entry_origin || "AI"}_ENTRY / ${t.exit_origin || "AI"}_EXIT`}</div>
                        {t.cooldown_overridden && (
                          <span className="mt-0.5 inline-block rounded border border-amber-500/40 bg-amber-500/10 px-1 py-0.2 text-[9px] text-amber-300">
                            COOLDOWN OVERRIDE ({t.cooldown_override_reason || "STRATEGY"})
                          </span>
                        )}
                      </td>
                      <td className="py-2 pr-3 font-mono text-[10px] text-slate-400">
                        {t.exit_category || "AI_DISCRETIONARY"}
                      </td>
                      <td className="py-2 pr-3 text-right font-mono text-slate-300">
                        {t.entry_sol != null ? t.entry_sol.toFixed(4) : "—"} / {t.exit_sol.toFixed(4)}
                      </td>
                      <td
                        className={`py-2 pr-3 text-right font-mono font-bold ${
                          (t.pnl_sol ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {t.pnl_sol != null ? `${t.pnl_sol >= 0 ? "+" : ""}${t.pnl_sol.toFixed(4)} SOL` : "N/A"}
                      </td>
                      <td className="py-2 text-[11px] text-slate-400">{t.reason}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}

        {activeBottomTab === "audit" && (
          <div className="max-h-64 overflow-y-auto space-y-1.5">
            {auditLog.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-500">No operator actions recorded yet.</div>
            ) : (
              auditLog.map((entry) => (
                <div
                  key={entry.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/70 bg-slate-950/60 px-3 py-1.5 text-[11px]"
                >
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-bold text-cyan-300">{entry.action}</span>
                    <span className="text-slate-300">{entry.detail}</span>
                  </div>
                  <span className="font-mono text-[10px] text-slate-500">
                    {new Date(entry.timestamp_utc).toLocaleTimeString()}
                  </span>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  );
}
