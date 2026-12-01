"use client";

import { FormEvent, useState } from "react";
import { Copy, ExternalLink, Search, X } from "lucide-react";
import { formatShortTime, truncateAddress } from "@/lib/formatters";
import { InsiderScanResult } from "@/lib/types";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function InsiderScannerModal({ open, onClose }: Props) {
  const [mint, setMint] = useState("");
  const [breakoutInput, setBreakoutInput] = useState("");
  const [lookbackMins, setLookbackMins] = useState(30);
  const [minSol, setMinSol] = useState(1.0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<InsiderScanResult | null>(null);
  const [copiedAll, setCopiedAll] = useState(false);

  if (!open) return null;

  function parseBreakoutTs(raw: string): number | null {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    if (/^\d+$/.test(trimmed)) {
      const n = Number(trimmed);
      return n > 1e12 ? Math.floor(n / 1000) : n;
    }
    const ms = Date.parse(trimmed);
    return Number.isNaN(ms) ? null : Math.floor(ms / 1000);
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!mint.trim()) return;
    setLoading(true);
    setError(null);
    setCopiedAll(false);
    try {
      const res = await fetch("/api/insider-scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mint: mint.trim(),
          breakout_ts: parseBreakoutTs(breakoutInput),
          lookback_mins: lookbackMins,
          min_sol: minSol,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }
      setResult(data as InsiderScanResult);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scan failed");
    } finally {
      setLoading(false);
    }
  }

  const newWallets = result?.candidates.filter((c) => !c.already_in_roster) ?? [];

  async function copyNewAddresses() {
    if (newWallets.length === 0) return;
    await navigator.clipboard.writeText(newWallets.map((c) => c.wallet).join("\n"));
    setCopiedAll(true);
    setTimeout(() => setCopiedAll(false), 2000);
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm">
      <div className="max-h-[90vh] w-full max-w-4xl overflow-y-auto rounded-2xl border border-slate-700 bg-slate-900 p-6 shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 pb-3">
          <h3 className="text-base font-semibold text-white">Pre-Breakout Insider Scanner</h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
            aria-label="Close Insider Scanner"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-4">
          <div className="sm:col-span-2">
            <label className="block text-xs text-slate-400">Token CA / Pool Address *</label>
            <input
              type="text"
              required
              value={mint}
              onChange={(e) => setMint(e.target.value)}
              placeholder="Solana mint or pool address"
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-white focus:border-fuchsia-500 focus:outline-none"
            />
          </div>
          <div>
            <label className="block text-xs text-slate-400">Breakout Time (Optional)</label>
            <input
              type="text"
              value={breakoutInput}
              onChange={(e) => setBreakoutInput(e.target.value)}
              placeholder="Auto-detect"
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-fuchsia-500 focus:outline-none"
            />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs text-slate-400">Lookback (m)</label>
              <input
                type="number"
                min={1}
                max={240}
                value={lookbackMins}
                onChange={(e) => setLookbackMins(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 font-mono text-xs text-white"
              />
            </div>
            <div>
              <label className="block text-xs text-slate-400">Min SOL</label>
              <input
                type="number"
                min={0.05}
                step={0.1}
                value={minSol}
                onChange={(e) => setMinSol(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 font-mono text-xs text-white"
              />
            </div>
          </div>

          <div className="sm:col-span-4 flex items-center justify-end gap-2">
            <button
              type="submit"
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-lg bg-fuchsia-600 px-4 py-2 text-xs font-semibold text-white hover:bg-fuchsia-500 disabled:opacity-50"
            >
              <Search className="h-3.5 w-3.5" />
              {loading ? "Scanning Helius..." : "Run Scan"}
            </button>
          </div>
        </form>

        {error && (
          <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}

        {result && (
          <div className="mt-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 px-3.5 py-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-3 text-slate-300">
                <span className="font-bold text-white">${result.symbol}</span>
                <span className="font-mono text-slate-400">
                  Pool {truncateAddress(result.pool_address)}
                </span>
                <span>Breakout {formatShortTime(result.breakout_utc)}</span>
                <span>
                  {result.candidates.length} matches ({result.pages_scanned}/5 pages)
                </span>
              </div>
              {newWallets.length > 0 && (
                <button
                  type="button"
                  onClick={copyNewAddresses}
                  className="inline-flex items-center gap-1 rounded-md border border-fuchsia-500/40 bg-fuchsia-500/15 px-2.5 py-1 text-xs font-medium text-fuchsia-200 hover:bg-fuchsia-500/25"
                >
                  <Copy className="h-3 w-3" />
                  {copiedAll ? "Copied!" : `Copy All New Addresses (${newWallets.length})`}
                </button>
              )}
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Wallet</th>
                    <th className="py-2 pr-3">SOL Spent</th>
                    <th className="py-2 pr-3">Timing</th>
                    <th className="py-2 pr-3">Buys</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2">Vet Links</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {result.candidates.map((c) => (
                    <tr key={c.wallet} className="hover:bg-slate-800/30">
                      <td className="py-2 pr-3 font-mono text-slate-200">
                        {truncateAddress(c.wallet, 6, 6)}
                      </td>
                      <td className="py-2 pr-3 font-mono text-emerald-300">
                        {c.total_sol_spent.toFixed(2)} SOL
                      </td>
                      <td className="py-2 pr-3 font-mono">
                        <span
                          className={
                            c.mins_before_breakout >= 0 ? "text-cyan-300" : "text-amber-300"
                          }
                        >
                          {c.mins_before_breakout >= 0
                            ? `${c.mins_before_breakout.toFixed(1)}m before`
                            : `${Math.abs(c.mins_before_breakout).toFixed(1)}m after`}
                        </span>
                      </td>
                      <td className="py-2 pr-3 font-mono text-slate-300">{c.buy_count}</td>
                      <td className="py-2 pr-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            c.already_in_roster
                              ? "bg-cyan-500/20 text-cyan-300"
                              : "bg-fuchsia-500/20 text-fuchsia-300"
                          }`}
                        >
                          {c.already_in_roster ? "IN ROSTER" : "NEW"}
                        </span>
                      </td>
                      <td className="py-2">
                        <div className="flex items-center gap-2">
                          <a
                            href={c.gmgn_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-0.5 text-sky-400 hover:underline"
                          >
                            GMGN <ExternalLink className="h-3 w-3" />
                          </a>
                          <a
                            href={c.solscan_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-0.5 text-slate-300 hover:underline"
                          >
                            Solscan <ExternalLink className="h-3 w-3" />
                          </a>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
