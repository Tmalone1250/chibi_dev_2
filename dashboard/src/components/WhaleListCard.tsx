"use client";

import { useState } from "react";
import { ExternalLink, RefreshCw, Search } from "lucide-react";
import { BreakoutMeter } from "@/components/BreakoutMeter";
import { InsiderScannerModal } from "@/components/InsiderScannerModal";
import { WhaleTradesTab } from "@/components/WhaleTradesTab";
import { formatRelativeTime, truncateAddress } from "@/lib/formatters";
import { WhaleDiscovery } from "@/lib/types";

interface Props {
  whale?: WhaleDiscovery;
  onSynced: () => void;
}

type TabKey = "confluence" | "tape" | "roster" | "trades";

export function WhaleListCard({ whale, onSynced }: Props) {
  const [tab, setTab] = useState<TabKey>("confluence");
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);
  const [scannerOpen, setScannerOpen] = useState(false);

  async function handleSyncHelius() {
    setSyncing(true);
    setSyncMsg(null);
    try {
      const res = await fetch("/api/webhooks/helius/sync", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      setSyncMsg(`Synced ${data.synced_count ?? 0} wallets`);
      onSynced();
    } catch (err) {
      setSyncMsg(err instanceof Error ? err.message : "Sync failed");
    } finally {
      setSyncing(false);
    }
  }

  const w: WhaleDiscovery = whale ?? {
    enabled: false,
    tracked_wallet_count: 0,
    active_whale_mints: 0,
    events_today: 0,
    total_sol_volume_today: 0,
    active_signals: [],
    recent_events: [],
    roster: [],
    whale_trades: [],
    whale_stats: {
      total_trades: 0,
      wins: 0,
      losses: 0,
      win_rate_pct: 0,
      total_pnl_sol: 0,
      avg_hold_seconds: 0,
    },
  };

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-200">
            Whale Radar
          </h2>
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
              w.enabled
                ? "bg-emerald-500/20 text-emerald-300"
                : "bg-slate-800 text-slate-400"
            }`}
          >
            {w.enabled ? "ARMED" : "OFF"}
          </span>
          {syncMsg && <span className="text-xs text-slate-400">{syncMsg}</span>}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleSyncHelius}
            disabled={syncing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
            Sync Helius
          </button>
          <button
            type="button"
            onClick={() => setScannerOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-fuchsia-500/40 bg-fuchsia-500/15 px-3 py-1.5 text-xs font-medium text-fuchsia-200 hover:bg-fuchsia-500/25"
          >
            <Search className="h-3.5 w-3.5" />
            Scan Insiders
          </button>
        </div>
      </div>

      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Tracked Wallets</div>
          <div className="font-mono text-sm font-semibold text-white">{w.tracked_wallet_count}</div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Events Today</div>
          <div className="font-mono text-sm font-semibold text-white">{w.events_today}</div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">Active Mints</div>
          <div className="font-mono text-sm font-semibold text-white">{w.active_whale_mints}</div>
        </div>
        <div className="rounded-lg bg-slate-950/60 p-2.5 text-xs">
          <div className="text-slate-400">SOL Flow Today</div>
          <div className="font-mono text-sm font-semibold text-fuchsia-300">
            {w.total_sol_volume_today.toFixed(2)} SOL
          </div>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap gap-1 border-b border-slate-800 pb-2 text-xs">
        {(
          [
            ["confluence", `Confluence (${w.active_signals.length})`],
            ["tape", `Live Tape (${w.recent_events.length})`],
            ["roster", `Roster (${w.roster.length})`],
            ["trades", `Agent Trades (${w.whale_trades.length})`],
          ] as [TabKey, string][]
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={`rounded-lg px-3 py-1.5 font-medium transition ${
              tab === key
                ? "bg-fuchsia-500/20 text-fuchsia-200"
                : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="mt-3 max-h-[336px] overflow-auto">
        {tab === "confluence" && (
          w.active_signals.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-500">No active whale signals.</div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 border-b border-slate-800 bg-slate-900 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-2">Mint</th>
                  <th className="py-2 pr-2">Whales</th>
                  <th className="py-2 pr-2">Buys / Sells</th>
                  <th className="py-2 pr-2">SOL Spent</th>
                  <th className="py-2 pr-2">Breakout</th>
                  <th className="py-2 pr-2">Agent</th>
                  <th className="py-2">Last Seen</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {w.active_signals.map((sig) => (
                  <tr key={sig.mint} className="hover:bg-slate-800/30">
                    <td className="py-2 pr-2 font-mono">
                      <a
                        href={`https://dexscreener.com/solana/${sig.mint}`}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-sky-300 hover:underline"
                      >
                        {truncateAddress(sig.mint)} <ExternalLink className="h-3 w-3" />
                      </a>
                    </td>
                    <td className="py-2 pr-2 font-mono">
                      <span className={sig.unique_whales >= 2 ? "font-bold text-amber-300" : "text-slate-200"}>
                        {sig.unique_whales}
                      </span>
                    </td>
                    <td className="py-2 pr-2 font-mono text-slate-300">
                      {sig.buy_count}B / {sig.sell_count}S
                    </td>
                    <td className="py-2 pr-2 font-mono text-emerald-300">
                      {sig.total_sol_spent.toFixed(2)} SOL
                    </td>
                    <td className="py-2 pr-2">
                      <BreakoutMeter telemetry={sig.breakout_telemetry} />
                    </td>
                    <td className="py-2 pr-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          sig.agent_status === "ENTERED"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-slate-800 text-slate-300"
                        }`}
                      >
                        {sig.agent_reason || sig.agent_status || "PENDING"}
                      </span>
                    </td>
                    <td className="py-2 font-mono text-slate-400">
                      {formatRelativeTime(sig.last_seen_utc)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        )}

        {tab === "tape" && (
          w.recent_events.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-500">No recent whale swaps.</div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 border-b border-slate-800 bg-slate-900 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-2">Time</th>
                  <th className="py-2 pr-2">Wallet</th>
                  <th className="py-2 pr-2">Side</th>
                  <th className="py-2 pr-2">SOL</th>
                  <th className="py-2 pr-2">Mint</th>
                  <th className="py-2">TX</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {w.recent_events.map((ev) => (
                  <tr key={ev.signature} className="hover:bg-slate-800/30">
                    <td className="py-2 pr-2 font-mono text-slate-400">
                      {formatRelativeTime(ev.timestamp_utc)}
                    </td>
                    <td className="py-2 pr-2 font-mono text-slate-200">{ev.wallet_label}</td>
                    <td className="py-2 pr-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          ev.side === "BUY"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {ev.side}
                      </span>
                    </td>
                    <td className="py-2 pr-2 font-mono text-slate-200">{ev.sol_amount.toFixed(2)}</td>
                    <td className="py-2 pr-2 font-mono text-sky-300">{truncateAddress(ev.mint)}</td>
                    <td className="py-2">
                      <a
                        href={`https://solscan.io/tx/${ev.signature}`}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-0.5 text-slate-400 hover:text-white"
                      >
                        TX <ExternalLink className="h-3 w-3" />
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        )}

        {tab === "roster" && (
          w.roster.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-500">No tracked wallets configured.</div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 border-b border-slate-800 bg-slate-900 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-2">Wallet</th>
                  <th className="py-2 pr-2">24h Buys/Sells</th>
                  <th className="py-2 pr-2">24h SOL Vol</th>
                  <th className="py-2 pr-2">Last Action</th>
                  <th className="py-2">Last Active</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {w.roster.map((r) => (
                  <tr key={r.wallet} className="hover:bg-slate-800/30">
                    <td className="py-2 pr-2 font-mono text-slate-200">
                      {r.wallet_label}{" "}
                      <span className="text-slate-500">({truncateAddress(r.wallet)})</span>
                    </td>
                    <td className="py-2 pr-2 font-mono text-slate-300">
                      {r.buys_24h}B / {r.sells_24h}S
                    </td>
                    <td className="py-2 pr-2 font-mono text-fuchsia-300">
                      {r.sol_volume_24h.toFixed(2)} SOL
                    </td>
                    <td className="py-2 pr-2 text-slate-300">
                      {r.last_side && r.last_mint
                        ? `${r.last_side} ${truncateAddress(r.last_mint)}`
                        : "Idle (0 swaps)"}
                    </td>
                    <td className="py-2 font-mono text-slate-400">
                      {formatRelativeTime(r.last_active_utc)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        )}

        {tab === "trades" && <WhaleTradesTab whale={w} />}
      </div>

      <InsiderScannerModal open={scannerOpen} onClose={() => setScannerOpen(false)} />
    </section>
  );
}
