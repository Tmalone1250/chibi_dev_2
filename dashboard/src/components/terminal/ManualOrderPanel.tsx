"use client";

import { useEffect, useState } from "react";
import type { CooldownDetail, LiveJupiterPnl, QuotePreviewPayload, WatchlistSlot } from "@/lib/types";

interface ManualOrderPanelProps {
  watchlist: WatchlistSlot[];
  openPositions: LiveJupiterPnl[];
  activeCooldowns: CooldownDetail[];
  availableSol: number;
  hardStopFloorPct: number;
  selectedPosition: LiveJupiterPnl | null;
  onOrderSubmitted: (message: string) => void;
}

function formatRemaining(seconds?: number): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return "expiring";
  const s = Math.ceil(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

const QUICK_BUY_AMOUNTS = [0.025, 0.05, 0.1, 0.2];
const QUICK_SELL_PCTS = [25, 50, 75, 100];

export function ManualOrderPanel({
  watchlist,
  openPositions,
  activeCooldowns,
  availableSol,
  hardStopFloorPct,
  selectedPosition,
  onOrderSubmitted,
}: ManualOrderPanelProps) {
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [orderType, setOrderType] = useState<string>("MARKET");
  const [mint, setMint] = useState("");
  const [symbol, setSymbol] = useState("");
  const [pairAddress, setPairAddress] = useState("");
  const [amountSol, setAmountSol] = useState("0.05");
  const [sellPct, setSellPct] = useState("100");
  const [limitPriceUsd, setLimitPriceUsd] = useState("");
  const [triggerPriceUsd, setTriggerPriceUsd] = useState("");
  const [trailingPct, setTrailingPct] = useState("10");
  const [ownership, setOwnership] = useState<"AI_MANAGED" | "OPERATOR_MANAGED">("OPERATOR_MANAGED");
  const [overrideCooldown, setOverrideCooldown] = useState(false);
  const [slPct, setSlPct] = useState("");
  const [tpPct, setTpPct] = useState("");

  const [quote, setQuote] = useState<QuotePreviewPayload | null>(null);
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmPending, setConfirmPending] = useState(false);

  // Reset orderType when switching BUY <-> SELL
  useEffect(() => {
    setOrderType("MARKET");
    setQuote(null);
    setConfirmPending(false);
    setError(null);
    if (side === "SELL" && selectedPosition && !mint) {
      setMint(selectedPosition.mint);
      setSymbol(selectedPosition.symbol);
      setPairAddress(selectedPosition.pair_address || "");
    }
  }, [side, selectedPosition, mint]);

  // Reset override checkbox whenever mint changes (never auto-bypass!)
  useEffect(() => {
    setOverrideCooldown(false);
  }, [mint]);

  const activeCooldown: CooldownDetail | null =
    side === "BUY" && mint.trim()
      ? (quote?.cooldown && quote.cooldown.mint === mint.trim()
          ? quote.cooldown
          : activeCooldowns.find((c) => c.mint === mint.trim()) ?? null)
      : null;

  const isAdvisoryNonBlocking = activeCooldown != null && activeCooldown.advisory_non_blocking === true;
  const isSafetyVetoCooldown = activeCooldown != null && !isAdvisoryNonBlocking && activeCooldown.override_eligible === false;
  const needsCooldownOverride =
    activeCooldown != null && !isAdvisoryNonBlocking && activeCooldown.override_eligible !== false && !overrideCooldown;

  const handleSelectCandidate = (selectedMint: string) => {
    setMint(selectedMint);
    setQuote(null);
    setConfirmPending(false);
    setError(null);
    const wl = watchlist.find((w) => w.mint === selectedMint);
    if (wl) {
      setSymbol(wl.symbol);
      setPairAddress(wl.pair_address || "");
      return;
    }
    const pos = openPositions.find((p) => p.mint === selectedMint);
    if (pos) {
      setSymbol(pos.symbol);
      setPairAddress(pos.pair_address || "");
    }
  };

  const fetchQuotePreview = async () => {
    if (!mint.trim()) {
      setError("Enter a token mint address or select a candidate.");
      return;
    }
    setQuoteLoading(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = {
        side,
        mint: mint.trim(),
        pair_address: pairAddress || undefined,
      };
      if (side === "BUY") {
        payload.amount_sol = Number(amountSol);
      } else {
        payload.sell_pct = Number(sellPct);
      }
      const res = await fetch("/api/terminal/quote", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const json = await res.json();
      if (!res.ok) {
        setError(json?.detail || `Quote failed (${res.status})`);
        setQuote(null);
      } else {
        setQuote(json as QuotePreviewPayload);
        if (json.symbol) setSymbol(json.symbol);
        if (json.pair_address) setPairAddress(json.pair_address);
      }
    } catch {
      setError("Failed to fetch live quote preview.");
      setQuote(null);
    } finally {
      setQuoteLoading(false);
    }
  };

  const handleSubmitOrder = async () => {
    if (!mint.trim()) {
      setError("Token mint address is required.");
      return;
    }
    setSubmitting(true);
    setError(null);
    const idemKey =
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `ord-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

    try {
      const body: Record<string, unknown> = {
        side,
        order_type: orderType,
        mint: mint.trim(),
        symbol: symbol || undefined,
        pair_address: pairAddress || undefined,
        management_ownership: ownership,
        idempotency_key: idemKey,
      };

      if (side === "BUY") {
        body.amount_sol = Number(amountSol);
        body.override_strategy_cooldown = overrideCooldown;
        if (orderType === "LIMIT_BUY") {
          body.limit_price_usd = Number(limitPriceUsd);
        }
        const prot: Record<string, unknown> = { management_ownership: ownership };
        if (slPct && Number(slPct) > 0) prot.stop_loss_pct = Number(slPct) / 100;
        if (tpPct && Number(tpPct) > 0) prot.take_profit_pct = Number(tpPct) / 100;
        body.protection = prot;
      } else {
        body.sell_pct = Number(sellPct);
        if (orderType === "LIMIT_SELL") body.limit_price_usd = Number(limitPriceUsd);
        if (orderType === "STOP_LOSS" || orderType === "TAKE_PROFIT") {
          body.trigger_price_usd = Number(triggerPriceUsd);
        }
        if (orderType === "TRAILING_STOP") body.trailing_pct = Number(trailingPct);
      }

      const res = await fetch("/api/terminal/order", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Idempotency-Key": idemKey,
        },
        body: JSON.stringify(body),
      });
      const json = await res.json();
      if (!res.ok) {
        setError(json?.detail || `Order rejected (${res.status})`);
      } else {
        setConfirmPending(false);
        setQuote(null);
        const desc =
          orderType === "MARKET"
            ? `${side} Market executed (${json.tx_signature || "ok"})`
            : `${orderType} order placed (${json.order?.order_id || "ok"})`;
        onOrderSubmitted(desc);
      }
    } catch {
      setError("Network error submitting order.");
    } finally {
      setSubmitting(false);
    }
  };

  const orderTypes =
    side === "BUY"
      ? ["MARKET", "LIMIT_BUY"]
      : ["MARKET", "LIMIT_SELL", "STOP_LOSS", "TAKE_PROFIT", "TRAILING_STOP"];

  return (
    <div className="rounded-2xl border border-slate-800/90 bg-[#0b101d] p-4 shadow-lg">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-bold tracking-wide text-slate-100">MANUAL ORDER TICKET</h2>
        <span className="text-[11px] font-mono text-slate-400">
          Avail: <span className="text-cyan-300 font-semibold">{availableSol.toFixed(4)} SOL</span>
        </span>
      </div>

      {/* BUY / SELL Tabs */}
      <div className="mb-3 grid grid-cols-2 gap-1.5 rounded-xl bg-slate-900/90 p-1 border border-slate-800">
        <button
          type="button"
          onClick={() => setSide("BUY")}
          className={`rounded-lg py-2 text-xs font-bold tracking-wider transition-colors ${
            side === "BUY"
              ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/50"
              : "text-slate-400 hover:text-slate-200 border border-transparent"
          }`}
        >
          BUY
        </button>
        <button
          type="button"
          onClick={() => setSide("SELL")}
          className={`rounded-lg py-2 text-xs font-bold tracking-wider transition-colors ${
            side === "SELL"
              ? "bg-rose-500/20 text-rose-300 border border-rose-500/50"
              : "text-slate-400 hover:text-slate-200 border border-transparent"
          }`}
        >
          SELL
        </button>
      </div>

      {/* Order Type Selector */}
      <div className="mb-3 flex flex-wrap gap-1">
        {orderTypes.map((ot) => (
          <button
            key={ot}
            type="button"
            onClick={() => {
              setOrderType(ot);
              setConfirmPending(false);
            }}
            className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors ${
              orderType === ot
                ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                : "bg-slate-900 text-slate-400 border border-slate-800 hover:text-slate-200"
            }`}
          >
            {ot.replace("_", " ")}
          </button>
        ))}
      </div>

      {/* Candidate / Position Picker */}
      <div className="mb-3 space-y-2">
        <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          {side === "BUY" ? "Watchlist Candidate or Mint Address" : "Open Position or Mint Address"}
        </label>
        <select
          value={mint}
          onChange={(e) => handleSelectCandidate(e.target.value)}
          className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
        >
          <option value="">-- Select from {side === "BUY" ? "Watchlist" : "Open Positions"} --</option>
          {side === "BUY"
            ? watchlist.map((w) => (
                <option key={w.mint} value={w.mint}>
                  ${w.symbol} ({w.status}) — MC ${(w.market_cap_usd / 1000).toFixed(0)}k
                </option>
              ))
            : openPositions.map((p) => (
                <option key={`${p.mint}-${p.opened_at}`} value={p.mint}>
                  ${p.symbol} — {p.current_sol_value.toFixed(4)} SOL ({p.pnl_pct >= 0 ? "+" : ""}
                  {p.pnl_pct.toFixed(1)}%)
                </option>
              ))}
        </select>

        <input
          type="text"
          value={mint}
          onChange={(e) => {
            setMint(e.target.value);
            setQuote(null);
            setConfirmPending(false);
          }}
          placeholder="Paste Solana token mint address..."
          className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-200 placeholder-slate-600 focus:border-cyan-500 focus:outline-none"
        />
      </div>

      {/* Amount Controls */}
      {side === "BUY" ? (
        <div className="mb-3 space-y-2">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Buy Amount (SOL)
            </label>
            <div className="flex gap-1">
              {QUICK_BUY_AMOUNTS.map((amt) => (
                <button
                  key={amt}
                  type="button"
                  onClick={() => {
                    setAmountSol(String(amt));
                    setQuote(null);
                  }}
                  className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-mono text-slate-300 hover:border-cyan-500/60 hover:text-cyan-200"
                >
                  {amt}
                </button>
              ))}
            </div>
          </div>
          <input
            type="number"
            step="0.005"
            min="0.001"
            value={amountSol}
            onChange={(e) => {
              setAmountSol(e.target.value);
              setQuote(null);
            }}
            className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          />
        </div>
      ) : (
        <div className="mb-3 space-y-2">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Sell Percentage (%)
            </label>
            <div className="flex gap-1">
              {QUICK_SELL_PCTS.map((pct) => (
                <button
                  key={pct}
                  type="button"
                  onClick={() => {
                    setSellPct(String(pct));
                    setQuote(null);
                  }}
                  className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-mono text-slate-300 hover:border-rose-500/60 hover:text-rose-200"
                >
                  {pct}%
                </button>
              ))}
            </div>
          </div>
          <input
            type="number"
            step="5"
            min="1"
            max="100"
            value={sellPct}
            onChange={(e) => {
              setSellPct(e.target.value);
              setQuote(null);
            }}
            className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          />
        </div>
      )}

      {/* Limit / Trigger / Trailing Price Fields */}
      {(orderType === "LIMIT_BUY" || orderType === "LIMIT_SELL") && (
        <div className="mb-3">
          <label className="mb-1 block text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Limit Price (USD)
          </label>
          <input
            type="number"
            step="any"
            value={limitPriceUsd}
            onChange={(e) => setLimitPriceUsd(e.target.value)}
            placeholder="e.g. 0.00045"
            className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          />
        </div>
      )}

      {(orderType === "STOP_LOSS" || orderType === "TAKE_PROFIT") && (
        <div className="mb-3">
          <label className="mb-1 block text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Trigger Price (USD)
          </label>
          <input
            type="number"
            step="any"
            value={triggerPriceUsd}
            onChange={(e) => setTriggerPriceUsd(e.target.value)}
            placeholder="e.g. 0.00038"
            className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          />
        </div>
      )}

      {orderType === "TRAILING_STOP" && (
        <div className="mb-3">
          <label className="mb-1 block text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Trailing Pullback (%)
          </label>
          <input
            type="number"
            step="1"
            min="1"
            max="50"
            value={trailingPct}
            onChange={(e) => setTrailingPct(e.target.value)}
            className="w-full rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          />
        </div>
      )}

      {/* Buy Ownership & Initial Protection */}
      {side === "BUY" && (
        <div className="mb-3 space-y-2 rounded-xl border border-slate-800/80 bg-slate-950/60 p-2.5">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold text-slate-400">Position Ownership</span>
            <div className="flex gap-1">
              {(["OPERATOR_MANAGED", "AI_MANAGED"] as const).map((own) => (
                <button
                  key={own}
                  type="button"
                  onClick={() => setOwnership(own)}
                  className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                    ownership === own
                      ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                      : "text-slate-400 border border-slate-800"
                  }`}
                >
                  {own === "OPERATOR_MANAGED" ? "Operator" : "AI Managed"}
                </button>
              ))}
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-[10px] text-slate-500">
                SL % (max {(hardStopFloorPct * 100).toFixed(0)}%)
              </label>
              <input
                type="number"
                step="1"
                min="1"
                max={hardStopFloorPct * 100}
                value={slPct}
                onChange={(e) => setSlPct(e.target.value)}
                placeholder={`${(hardStopFloorPct * 100).toFixed(0)}`}
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-200"
              />
            </div>
            <div>
              <label className="block text-[10px] text-slate-500">TP % (optional)</label>
              <input
                type="number"
                step="5"
                min="5"
                value={tpPct}
                onChange={(e) => setTpPct(e.target.value)}
                placeholder="e.g. 25"
                className="w-full rounded border border-slate-800 bg-slate-900 px-2 py-1 font-mono text-xs text-slate-200"
              />
            </div>
          </div>
        </div>
      )}

      {/* Quote Preview Box */}
      {quote && (
        <div className="mb-3 rounded-xl border border-cyan-500/30 bg-cyan-950/20 p-2.5 text-[11px] space-y-1">
          <div className="flex justify-between">
            <span className="text-slate-400">Estimated Output</span>
            <span className="font-mono font-semibold text-slate-100">
              {quote.side === "BUY"
                ? `${(quote.estimated_tokens || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })} $${quote.symbol}`
                : `${(quote.estimated_net_sol || 0).toFixed(5)} SOL (net)`}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-400">Price Impact / Slippage</span>
            <span className="font-mono text-slate-200">
              {quote.price_impact_pct.toFixed(2)}% / {(quote.slippage_bps / 100).toFixed(2)}%
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-400">Est. Fee / Safety</span>
            <span className="font-mono">
              {quote.estimated_fee_sol} SOL ·{" "}
              <span className={quote.safety_passed ? "text-emerald-400" : "text-rose-400"}>
                {quote.safety_passed ? "SAFE" : `WARN (${quote.safety_reasons.slice(0, 1).join(",")})`}
              </span>
            </span>
          </div>
        </div>
      )}

      {/* Active Cooldown Banner & Explicit Strategy Override */}
      {activeCooldown && side === "BUY" && (
        <div
          className={`mb-3 rounded-xl border p-2.5 text-xs space-y-2 ${
            isAdvisoryNonBlocking
              ? "border-slate-700 bg-slate-900/70 text-slate-300"
              : isSafetyVetoCooldown
                ? "border-rose-500/50 bg-rose-950/30 text-rose-200"
                : "border-amber-500/40 bg-amber-950/25 text-amber-200"
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="font-bold uppercase tracking-wider text-[11px]">
              {isAdvisoryNonBlocking
                ? "Advisory Vampire Cooldown (Non-Blocking)"
                : isSafetyVetoCooldown
                  ? "Mandatory Safety Veto"
                  : "Strategy Cooldown Active"}
            </span>
            <span className="font-mono text-[10px]">
              {formatRemaining(activeCooldown.remaining_seconds)} left
            </span>
          </div>
          <div className="font-mono text-[11px] opacity-90">
            Reason: <span className="font-semibold">{activeCooldown.reason}</span>
          </div>
          {isAdvisoryNonBlocking ? (
            <div className="text-[11px] text-slate-400">
              Vampire assessment is in ADVISORY mode. Historical vampire cooldown is retained for auditability and does
              not block entry (mandatory token safety checks still apply).
            </div>
          ) : isSafetyVetoCooldown ? (
            <div className="text-[11px] text-rose-300">
              This token is blocked by a mandatory safety veto and cannot be overridden.
            </div>
          ) : (
            <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-amber-500/30 bg-slate-950/60 p-2">
              <input
                type="checkbox"
                checked={overrideCooldown}
                onChange={(e) => setOverrideCooldown(e.target.checked)}
                className="mt-0.5 accent-amber-400"
              />
              <span className="text-[11px] text-slate-200">
                <strong className="text-amber-300">Override Strategy Cooldown</strong> (paper-only; fresh safety &
                quote checks remain enforced and override is audit-logged)
              </span>
            </label>
          )}
        </div>
      )}

      {error && (
        <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 px-2.5 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Actions */}
      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => void fetchQuotePreview()}
          disabled={quoteLoading || !mint.trim()}
          className="flex-1 rounded-xl border border-slate-700 bg-slate-900 py-2 text-xs font-semibold text-slate-200 hover:border-cyan-500/50 disabled:opacity-50"
        >
          {quoteLoading ? "Quoting..." : "Preview Quote"}
        </button>

        {!confirmPending ? (
          <button
            type="button"
            onClick={() => setConfirmPending(true)}
            disabled={!mint.trim() || submitting || isSafetyVetoCooldown || needsCooldownOverride}
            className={`flex-1 rounded-xl py-2 text-xs font-bold tracking-wide transition-colors disabled:opacity-50 ${
              side === "BUY"
                ? "bg-emerald-500/20 text-emerald-200 border border-emerald-500/50 hover:bg-emerald-500/30"
                : "bg-rose-500/20 text-rose-200 border border-rose-500/50 hover:bg-rose-500/30"
            }`}
          >
            Review {side}
          </button>
        ) : (
          <button
            type="button"
            onClick={() => void handleSubmitOrder()}
            disabled={submitting || isSafetyVetoCooldown || needsCooldownOverride}
            className={`flex-1 rounded-xl py-2 text-xs font-bold tracking-wide transition-colors disabled:opacity-50 ${
              side === "BUY"
                ? "bg-emerald-500 text-slate-950 hover:bg-emerald-400"
                : "bg-rose-500 text-white hover:bg-rose-400"
            }`}
          >
            {submitting ? "Submitting..." : `Confirm ${orderType.replace("_", " ")}`}
          </button>
        )}
      </div>
    </div>
  );
}
