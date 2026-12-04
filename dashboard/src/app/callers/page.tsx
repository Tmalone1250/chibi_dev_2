"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";

type CallerMode = "SHADOW" | "ACTIVE" | "DISABLED";

interface CallerStats {
  calls: number;
  entered: number;
  executed: number;
  shadow_entered: number;
  closed_trades: number;
  wins: number;
  win_rate_pct: number | null;
  net_pnl_sol: number;
  avg_mfe_pct: number | null;
  avg_mae_pct: number | null;
}

interface TelegramCaller {
  id: string;
  chat_identifier: string;
  display_name: string;
  mode: CallerMode;
  notes: string | null;
  created_at_utc: string;
  updated_at_utc: string;
  stats: CallerStats;
}

interface OverviewPayload {
  execution_mode: string;
  paper_only_enforced: boolean;
  listener: {
    enabled: boolean;
    connection_state: "CONNECTED" | "RECONNECTING" | "DISCONNECTED" | "AUTH_REQUIRED" | string;
    last_error: string | null;
    last_connected_at: string | null;
    whitelisted_callers: number;
    active_callers: number;
    shadow_callers: number;
    stale_seconds: number;
    dedupe_cooldown_seconds: number;
    min_confidence: number;
  };
  summary: {
    callers_total: number;
    callers_active: number;
    callers_shadow: number;
    callers_disabled: number;
    calls_total: number;
    shadow_enters: number;
    executed_calls: number;
    closed_trades: number;
    wins: number;
    win_rate_pct: number | null;
    net_pnl_sol: number;
  };
  birdeye: {
    enabled: boolean;
    configured: boolean;
    cu_used_month: number;
    cu_monthly_budget: number;
    cu_budget_pct: number;
    cu_hard_stopped: boolean;
  };
}

interface TelegramCallItem {
  id: string;
  caller_id: string;
  caller_name: string;
  chat_identifier: string;
  message_id: number;
  mint: string;
  symbol: string | null;
  called_at_utc: string;
  received_at_utc: string;
  call_age_seconds: number | null;
  caller_mode_at_call: string;
  status: string;
  birdeye_snapshot: {
    price_usd?: number | null;
    liquidity_usd?: number | null;
    market_cap_usd?: number | null;
    buys_5m?: number;
    sells_5m?: number;
    price_change_since_call_pct?: number | null;
    shadow_entry_price_usd?: number | null;
  } | null;
  safety_verdict: {
    passed?: boolean;
    reasons?: string[];
  } | null;
  decision_verdict: string | null;
  decision_confidence: number | null;
  decision_reason: string | null;
  trade_id: string | null;
  raw_message_snippet: string;
}

interface CallerOpenPosition {
  mint: string;
  symbol: string;
  caller_id?: string | null;
  caller_name?: string | null;
  opened_at: string;
  entry_sol: number;
  current_sol_value: number;
  mfe_pct?: number;
  mae_pct?: number;
  entry_confidence?: number | null;
}

interface CallerClosedTrade {
  id: number;
  timestamp: string;
  mode: string;
  side: string;
  mint: string;
  symbol: string;
  sol_value: number;
  pnl_sol: number | null;
  pnl_pct: number | null;
  reason: string;
  caller_id: string | null;
  caller_name: string | null;
}

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}K`;
  return `$${v.toFixed(0)}`;
}

function fmtSol(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(4)} SOL`;
}

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return iso;
  }
}

function statusPillClasses(status: string): string {
  switch (status) {
    case "EXECUTED":
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
    case "SHADOW_ENTER":
      return "border-cyan-500/40 bg-cyan-500/15 text-cyan-300";
    case "SKIPPED_STALE":
    case "SKIPPED_DEDUPE":
      return "border-slate-700 bg-slate-800/70 text-slate-400";
    case "SAFETY_REJECTED":
    case "EXECUTION_BLOCKED":
      return "border-rose-500/40 bg-rose-500/15 text-rose-300";
    case "AI_PASS":
    case "AI_INSUFFICIENT":
      return "border-amber-500/40 bg-amber-500/15 text-amber-300";
    default:
      return "border-slate-700 bg-slate-800 text-slate-300";
  }
}

function connStateClasses(state: string): string {
  switch (state) {
    case "CONNECTED":
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
    case "RECONNECTING":
      return "border-amber-500/40 bg-amber-500/15 text-amber-300";
    case "AUTH_REQUIRED":
      return "border-rose-500/40 bg-rose-500/15 text-rose-300";
    default:
      return "border-slate-700 bg-slate-800/80 text-slate-400";
  }
}

export default function CallersPage() {
  const [overview, setOverview] = useState<OverviewPayload | null>(null);
  const [callers, setCallers] = useState<TelegramCaller[]>([]);
  const [feed, setFeed] = useState<TelegramCallItem[]>([]);
  const [openPositions, setOpenPositions] = useState<CallerOpenPosition[]>([]);
  const [closedTrades, setClosedTrades] = useState<CallerClosedTrade[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Add caller form
  const [chatIdentifier, setChatIdentifier] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [notes, setNotes] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [mutatingId, setMutatingId] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("");

  const fetchAll = useCallback(async () => {
    try {
      const feedUrl = statusFilter
        ? `/api/telegram-calls/feed?limit=50&status=${encodeURIComponent(statusFilter)}`
        : "/api/telegram-calls/feed?limit=50";

      const [ovRes, calRes, fdRes, trRes] = await Promise.all([
        fetch("/api/telegram-calls/overview", { cache: "no-store" }),
        fetch("/api/telegram-calls/callers", { cache: "no-store" }),
        fetch(feedUrl, { cache: "no-store" }),
        fetch("/api/telegram-calls/trades?limit=100", { cache: "no-store" }),
      ]);

      if (!ovRes.ok) {
        const errBody = await ovRes.json().catch(() => ({}));
        throw new Error(errBody.detail || `Overview HTTP ${ovRes.status}`);
      }

      const [ovJson, calJson, fdJson, trJson] = await Promise.all([
        ovRes.json(),
        calRes.ok ? calRes.json() : { callers: [] },
        fdRes.ok ? fdRes.json() : { items: [] },
        trRes.ok ? trRes.json() : { open_positions: [], closed_trades: [] },
      ]);

      setOverview(ovJson);
      setCallers(Array.isArray(calJson.callers) ? calJson.callers : []);
      setFeed(Array.isArray(fdJson.items) ? fdJson.items : []);
      setOpenPositions(Array.isArray(trJson.open_positions) ? trJson.open_positions : []);
      setClosedTrades(Array.isArray(trJson.closed_trades) ? trJson.closed_trades : []);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load Telegram caller data.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    fetchAll();
    const timer = setInterval(fetchAll, 5000);
    return () => clearInterval(timer);
  }, [fetchAll]);

  async function handleAddCaller(e: FormEvent) {
    e.preventDefault();
    if (!chatIdentifier.trim() || !displayName.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await fetch("/api/telegram-calls/callers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_identifier: chatIdentifier.trim(),
          display_name: displayName.trim(),
          notes: notes.trim() || null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Add caller failed (HTTP ${res.status})`);
      }
      setChatIdentifier("");
      setDisplayName("");
      setNotes("");
      await fetchAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add caller.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleModeChange(callerId: string, mode: CallerMode) {
    setMutatingId(callerId);
    setError(null);
    try {
      const res = await fetch(`/api/telegram-calls/callers/${encodeURIComponent(callerId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Update failed (HTTP ${res.status})`);
      }
      await fetchAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update caller mode.");
    } finally {
      setMutatingId(null);
    }
  }

  async function handleDeleteCaller(callerId: string) {
    setMutatingId(callerId);
    setError(null);
    try {
      const res = await fetch(`/api/telegram-calls/callers/${encodeURIComponent(callerId)}`, {
        method: "DELETE",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Delete failed (HTTP ${res.status})`);
      }
      await fetchAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove caller.");
    } finally {
      setMutatingId(null);
    }
  }

  const connState = overview?.listener.connection_state ?? "DISCONNECTED";
  const cuPct = Math.min(100, Math.max(0, overview?.birdeye.cu_budget_pct ?? 0));
  const netPnl = overview?.summary.net_pnl_sol ?? 0;
  const winRate = overview?.summary.win_rate_pct;

  return (
    <main className="mx-auto max-w-[1440px] space-y-6 px-4 py-6 sm:px-6">
      {/* Header Bar */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-lg font-bold tracking-tight text-slate-100">
                Telegram Caller Lane
              </h1>
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold tracking-wider ${connStateClasses(
                  connState,
                )}`}
              >
                TELETHON: {connState}
              </span>
              <span className="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-semibold tracking-wider text-emerald-300">
                PAPER MODE GUARD
              </span>
            </div>
            <p className="text-xs text-slate-400">
              Read-only Telethon whitelist &rarr; 60s stale gate &rarr; 15m dedupe &rarr; Birdeye + RugCheck/Shield &rarr; Decision 1
              {overview?.listener.last_error ? (
                <span className="ml-2 text-rose-400">({overview.listener.last_error})</span>
              ) : null}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-4">
            {/* Birdeye CU Meter */}
            <div className="min-w-[190px] rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2">
              <div className="flex items-center justify-between text-[11px] text-slate-400">
                <span>Birdeye CU</span>
                <span className="font-mono text-slate-200">{cuPct.toFixed(1)}%</span>
              </div>
              <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                <div
                  className={`h-full rounded-full ${
                    cuPct >= 90 ? "bg-rose-500" : cuPct >= 75 ? "bg-amber-400" : "bg-cyan-400"
                  }`}
                  style={{ width: `${cuPct}%` }}
                />
              </div>
              <div className="mt-1 text-[10px] font-mono text-slate-500">
                {(overview?.birdeye.cu_used_month ?? 0).toLocaleString()} /{" "}
                {(overview?.birdeye.cu_monthly_budget ?? 2_500_000).toLocaleString()}
              </div>
            </div>

            {/* Caller-Lane PnL / Win Rate */}
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2 text-right">
              <div className="text-[11px] text-slate-400">Caller-Lane Net PnL / WR</div>
              <div className="mt-0.5 flex items-baseline justify-end gap-2 font-mono text-sm font-bold">
                <span className={netPnl >= 0 ? "text-emerald-400" : "text-rose-400"}>
                  {fmtSol(netPnl)}
                </span>
                <span className="text-xs text-slate-400">
                  {winRate !== null && winRate !== undefined ? `${winRate.toFixed(1)}% WR` : "— WR"}
                </span>
              </div>
              <div className="text-[10px] text-slate-500">
                {overview?.summary.callers_active ?? 0} Active &middot;{" "}
                {overview?.summary.callers_shadow ?? 0} Shadow &middot;{" "}
                {overview?.summary.calls_total ?? 0} Calls
              </div>
            </div>
          </div>
        </div>
      </section>

      {error ? (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
          {error}
        </div>
      ) : null}

      {/* Add Caller Form + Caller Table */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-100">Whitelisted Telegram Callers</h2>
          <span className="text-[11px] text-slate-400">
            New callers always start in <strong className="text-cyan-300">SHADOW</strong> mode
          </span>
        </div>

        <form onSubmit={handleAddCaller} className="grid grid-cols-1 gap-2.5 sm:grid-cols-12">
          <input
            type="text"
            value={chatIdentifier}
            onChange={(e) => setChatIdentifier(e.target.value)}
            placeholder="@channel_handle or -1001234567890"
            required
            className="sm:col-span-3 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
          />
          <input
            type="text"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="Display label (e.g. Alpha Trench Calls)"
            required
            className="sm:col-span-3 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
          />
          <input
            type="text"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Notes (e.g. SectBot 4.2x median, 38% WR)"
            className="sm:col-span-4 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={submitting}
            className="sm:col-span-2 rounded-lg bg-cyan-500/20 border border-cyan-500/50 px-3 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/30 disabled:opacity-50 transition-colors"
          >
            {submitting ? "Adding..." : "+ Add Caller"}
          </button>
        </form>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="py-2 pr-3">Caller</th>
                <th className="py-2 pr-3">Mode</th>
                <th className="py-2 pr-3 text-right">Calls</th>
                <th className="py-2 pr-3 text-right">Entered</th>
                <th className="py-2 pr-3 text-right">Win Rate</th>
                <th className="py-2 pr-3 text-right">Net PnL</th>
                <th className="py-2 pr-3 text-right">Avg MFE / MAE</th>
                <th className="py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {callers.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-6 text-center text-slate-500">
                    {loading ? "Loading callers..." : "No callers configured yet. Add one above to begin shadow tracking."}
                  </td>
                </tr>
              ) : (
                callers.map((c) => (
                  <tr key={c.id} className="hover:bg-slate-800/30">
                    <td className="py-2.5 pr-3">
                      <div className="font-semibold text-slate-100">{c.display_name}</div>
                      <div className="font-mono text-[11px] text-slate-400">{c.chat_identifier}</div>
                      {c.notes ? <div className="text-[11px] text-slate-500">{c.notes}</div> : null}
                    </td>
                    <td className="py-2.5 pr-3">
                      <div className="inline-flex rounded-md border border-slate-800 bg-slate-950 p-0.5">
                        {(["SHADOW", "ACTIVE", "DISABLED"] as CallerMode[]).map((m) => {
                          const active = c.mode === m;
                          const label = m === "DISABLED" ? "OFF" : m;
                          const cls = active
                            ? m === "ACTIVE"
                              ? "bg-emerald-500/25 text-emerald-200 border-emerald-500/40"
                              : m === "SHADOW"
                                ? "bg-cyan-500/25 text-cyan-200 border-cyan-500/40"
                                : "bg-slate-700 text-slate-200 border-slate-600"
                            : "text-slate-500 hover:text-slate-300 border-transparent";
                          return (
                            <button
                              key={m}
                              type="button"
                              disabled={mutatingId === c.id}
                              onClick={() => handleModeChange(c.id, m)}
                              className={`rounded px-2 py-0.5 text-[10px] font-semibold border transition-colors ${cls}`}
                            >
                              {label}
                            </button>
                          );
                        })}
                      </div>
                    </td>
                    <td className="py-2.5 pr-3 text-right font-mono text-slate-200">{c.stats.calls}</td>
                    <td className="py-2.5 pr-3 text-right font-mono text-slate-200">
                      {c.stats.entered}
                      <span className="ml-1 text-[10px] text-slate-500">
                        ({c.stats.executed}E/{c.stats.shadow_entered}S)
                      </span>
                    </td>
                    <td className="py-2.5 pr-3 text-right font-mono text-slate-200">
                      {c.stats.win_rate_pct !== null ? `${c.stats.win_rate_pct.toFixed(1)}%` : "—"}
                    </td>
                    <td
                      className={`py-2.5 pr-3 text-right font-mono font-semibold ${
                        c.stats.net_pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {fmtSol(c.stats.net_pnl_sol)}
                    </td>
                    <td className="py-2.5 pr-3 text-right font-mono text-slate-300">
                      {c.stats.avg_mfe_pct !== null ? `+${c.stats.avg_mfe_pct.toFixed(1)}%` : "—"} /{" "}
                      {c.stats.avg_mae_pct !== null ? `${c.stats.avg_mae_pct.toFixed(1)}%` : "—"}
                    </td>
                    <td className="py-2.5 text-right">
                      <button
                        type="button"
                        disabled={mutatingId === c.id}
                        onClick={() => handleDeleteCaller(c.id)}
                        className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-400 hover:border-rose-500/50 hover:text-rose-300 transition-colors"
                      >
                        {c.stats.calls > 0 ? "Archive" : "Delete"}
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Live Call Tape */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-100">Live Call Tape</h2>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
          >
            <option value="">All Statuses</option>
            <option value="EXECUTED">EXECUTED</option>
            <option value="SHADOW_ENTER">SHADOW_ENTER</option>
            <option value="AI_PASS">AI_PASS</option>
            <option value="AI_INSUFFICIENT">AI_INSUFFICIENT</option>
            <option value="SAFETY_REJECTED">SAFETY_REJECTED</option>
            <option value="SKIPPED_STALE">SKIPPED_STALE</option>
            <option value="SKIPPED_DEDUPE">SKIPPED_DEDUPE</option>
            <option value="EXECUTION_BLOCKED">EXECUTION_BLOCKED</option>
          </select>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="py-2 pr-3">Time</th>
                <th className="py-2 pr-3">Caller</th>
                <th className="py-2 pr-3">Token</th>
                <th className="py-2 pr-3 text-right">Age</th>
                <th className="py-2 pr-3 text-right">MC / Liq</th>
                <th className="py-2 pr-3 text-right">5m Flow</th>
                <th className="py-2 pr-3">Safety</th>
                <th className="py-2 pr-3">Decision 1</th>
                <th className="py-2">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {feed.length === 0 ? (
                <tr>
                  <td colSpan={9} className="py-6 text-center text-slate-500">
                    No incoming Telegram calls recorded yet.
                  </td>
                </tr>
              ) : (
                feed.map((item) => {
                  const be = item.birdeye_snapshot;
                  const sf = item.safety_verdict;
                  return (
                    <tr key={item.id} className="hover:bg-slate-800/30">
                      <td className="py-2 pr-3 font-mono text-[11px] text-slate-400">
                        {fmtTime(item.received_at_utc)}
                      </td>
                      <td className="py-2 pr-3">
                        <div className="font-medium text-slate-200">{item.caller_name}</div>
                        <div className="text-[10px] text-slate-500">{item.caller_mode_at_call}</div>
                      </td>
                      <td className="py-2 pr-3">
                        <div className="font-semibold text-slate-100">
                          {item.symbol ? `$${item.symbol}` : item.mint.slice(0, 6)}
                        </div>
                        <div className="font-mono text-[10px] text-slate-500">
                          {item.mint.slice(0, 6)}...{item.mint.slice(-4)}
                        </div>
                      </td>
                      <td className="py-2 pr-3 text-right font-mono text-slate-300">
                        {item.call_age_seconds !== null ? `${item.call_age_seconds.toFixed(1)}s` : "—"}
                      </td>
                      <td className="py-2 pr-3 text-right font-mono text-slate-300">
                        {be ? `${fmtUsd(be.market_cap_usd)} / ${fmtUsd(be.liquidity_usd)}` : "—"}
                      </td>
                      <td className="py-2 pr-3 text-right font-mono text-slate-300">
                        {be ? `${be.buys_5m ?? 0}B / ${be.sells_5m ?? 0}S` : "—"}
                      </td>
                      <td className="py-2 pr-3">
                        {sf ? (
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                              sf.passed
                                ? "bg-emerald-500/15 text-emerald-300"
                                : "bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {sf.passed ? "PASS" : "REJECT"}
                          </span>
                        ) : (
                          <span className="text-slate-600">—</span>
                        )}
                      </td>
                      <td className="py-2 pr-3 max-w-[280px]">
                        {item.decision_verdict ? (
                          <div>
                            <span className="font-semibold text-slate-200">
                              {item.decision_verdict}
                            </span>
                            {item.decision_confidence !== null ? (
                              <span className="ml-1 font-mono text-[11px] text-slate-400">
                                ({(item.decision_confidence * 100).toFixed(0)}%)
                              </span>
                            ) : null}
                            {item.decision_reason ? (
                              <div className="truncate text-[11px] text-slate-400" title={item.decision_reason}>
                                {item.decision_reason}
                              </div>
                            ) : null}
                          </div>
                        ) : (
                          <div className="truncate text-[11px] text-slate-500" title={item.decision_reason || ""}>
                            {item.decision_reason || "—"}
                          </div>
                        )}
                      </td>
                      <td className="py-2">
                        <span
                          className={`inline-block rounded-full border px-2 py-0.5 text-[10px] font-semibold ${statusPillClasses(
                            item.status,
                          )}`}
                        >
                          {item.status}
                        </span>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Caller-Scoped Open Positions & Closed Trades */}
      <section className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
          <h2 className="text-sm font-semibold text-slate-100">
            Open Caller Positions ({openPositions.length})
          </h2>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="py-2 pr-2">Caller</th>
                  <th className="py-2 pr-2">Token</th>
                  <th className="py-2 pr-2 text-right">Entry</th>
                  <th className="py-2 pr-2 text-right">Current</th>
                  <th className="py-2 text-right">PnL %</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {openPositions.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="py-5 text-center text-slate-500">
                      No open TELEGRAM_CALLER positions.
                    </td>
                  </tr>
                ) : (
                  openPositions.map((p) => {
                    const pnlPct =
                      p.entry_sol > 0 ? ((p.current_sol_value - p.entry_sol) / p.entry_sol) * 100 : 0;
                    return (
                      <tr key={`${p.mint}-${p.opened_at}`}>
                        <td className="py-2 pr-2 text-slate-200">{p.caller_name || "—"}</td>
                        <td className="py-2 pr-2 font-semibold text-slate-100">${p.symbol}</td>
                        <td className="py-2 pr-2 text-right font-mono text-slate-300">
                          {p.entry_sol.toFixed(4)}
                        </td>
                        <td className="py-2 pr-2 text-right font-mono text-slate-200">
                          {p.current_sol_value.toFixed(4)}
                        </td>
                        <td
                          className={`py-2 text-right font-mono font-semibold ${
                            pnlPct >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {pnlPct >= 0 ? "+" : ""}
                          {pnlPct.toFixed(1)}%
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
          <h2 className="text-sm font-semibold text-slate-100">
            Closed Caller Trades ({closedTrades.length})
          </h2>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="py-2 pr-2">Caller</th>
                  <th className="py-2 pr-2">Token</th>
                  <th className="py-2 pr-2 text-right">PnL SOL</th>
                  <th className="py-2 pr-2 text-right">PnL %</th>
                  <th className="py-2">Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {closedTrades.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="py-5 text-center text-slate-500">
                      No closed TELEGRAM_CALLER trades yet.
                    </td>
                  </tr>
                ) : (
                  closedTrades.map((t) => (
                    <tr key={t.id}>
                      <td className="py-2 pr-2 text-slate-200">{t.caller_name || "—"}</td>
                      <td className="py-2 pr-2 font-semibold text-slate-100">${t.symbol}</td>
                      <td
                        className={`py-2 pr-2 text-right font-mono font-semibold ${
                          (t.pnl_sol ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {fmtSol(t.pnl_sol)}
                      </td>
                      <td
                        className={`py-2 pr-2 text-right font-mono ${
                          (t.pnl_pct ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {t.pnl_pct !== null ? `${t.pnl_pct >= 0 ? "+" : ""}${t.pnl_pct.toFixed(1)}%` : "—"}
                      </td>
                      <td className="py-2 truncate max-w-[160px] text-slate-400" title={t.reason}>
                        {t.reason}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </main>
  );
}
