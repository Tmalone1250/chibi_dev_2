"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { CandlesResponse } from "@/lib/types";

interface CandlestickChartProps {
  pairAddress: string | null | undefined;
  mint: string;
  symbol: string;
  entryPriceUsd?: number | null;
  currentPriceUsd?: number | null;
  stopLossPriceUsd?: number | null;
  takeProfitPriceUsd?: number | null;
  trailingStopPriceUsd?: number | null;
}

type Timeframe = "1m" | "5m" | "15m";

function formatUsd(val: number): string {
  if (!Number.isFinite(val) || val <= 0) return "$0";
  if (val < 0.0001) return `$${val.toExponential(2)}`;
  if (val < 1) return `$${val.toFixed(6)}`;
  return `$${val.toFixed(4)}`;
}

export function CandlestickChart({
  pairAddress,
  mint,
  symbol,
  entryPriceUsd,
  currentPriceUsd,
  stopLossPriceUsd,
  takeProfitPriceUsd,
  trailingStopPriceUsd,
}: CandlestickChartProps) {
  const [timeframe, setTimeframe] = useState<Timeframe>("5m");
  const [data, setData] = useState<CandlesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [fetchErr, setFetchErr] = useState<string | null>(null);

  const loadCandles = useCallback(async () => {
    if (!pairAddress) {
      setData(null);
      return;
    }
    setLoading(true);
    setFetchErr(null);
    try {
      const res = await fetch(
        `/api/terminal/candles/${encodeURIComponent(pairAddress)}?timeframe=${timeframe}&mint=${encodeURIComponent(mint)}`,
        { cache: "no-store" },
      );
      const json = await res.json();
      if (!res.ok) {
        setFetchErr(json?.detail || `HTTP ${res.status}`);
        setData(null);
      } else {
        setData(json as CandlesResponse);
      }
    } catch {
      setFetchErr("Unable to load market candles.");
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [pairAddress, timeframe, mint]);

  useEffect(() => {
    void loadCandles();
    const id = setInterval(() => void loadCandles(), 30000);
    return () => clearInterval(id);
  }, [loadCandles]);

  const candles = data?.candles ?? [];

  const chartMetrics = useMemo(() => {
    if (candles.length === 0) return null;
    const highs = candles.map((c) => c.high);
    const lows = candles.map((c) => c.low);
    const extras = [entryPriceUsd, currentPriceUsd, stopLossPriceUsd, takeProfitPriceUsd, trailingStopPriceUsd].filter(
      (v): v is number => typeof v === "number" && Number.isFinite(v) && v > 0,
    );
    const rawMin = Math.min(...lows, ...extras);
    const rawMax = Math.max(...highs, ...extras);
    const pad = Math.max((rawMax - rawMin) * 0.08, rawMax * 0.005);
    const minP = Math.max(0, rawMin - pad);
    const maxP = rawMax + pad;
    const maxVol = Math.max(...candles.map((c) => c.volume || 0), 1);
    return { minP, maxP, maxVol };
  }, [candles, entryPriceUsd, currentPriceUsd, stopLossPriceUsd, takeProfitPriceUsd, trailingStopPriceUsd]);

  const W = 760;
  const H = 260;
  const PAD_L = 12;
  const PAD_R = 76;
  const PAD_T = 14;
  const PAD_B = 48;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const yFor = (price: number): number => {
    if (!chartMetrics || chartMetrics.maxP <= chartMetrics.minP) return PAD_T + plotH / 2;
    return PAD_T + ((chartMetrics.maxP - price) / (chartMetrics.maxP - chartMetrics.minP)) * plotH;
  };

  const overlays = [
    { label: "TP", price: takeProfitPriceUsd, color: "#34d399" },
    { label: "ENTRY", price: entryPriceUsd, color: "#38bdf8" },
    { label: "NOW", price: currentPriceUsd, color: "#f8fafc" },
    { label: "TRAIL", price: trailingStopPriceUsd, color: "#fbbf24" },
    { label: "SL", price: stopLossPriceUsd, color: "#fb7185" },
  ].filter((o): o is { label: string; price: number; color: string } => typeof o.price === "number" && o.price > 0);

  return (
    <div className="rounded-xl border border-slate-800 bg-[#080d18] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            ${symbol} Pool Chart
          </span>
          {data && (
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                data.stale
                  ? "border border-amber-500/40 bg-amber-500/10 text-amber-300"
                  : "border border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              {data.stale ? `STALE (${data.source})` : `LIVE (${data.source})`}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1">
          {(["1m", "5m", "15m"] as Timeframe[]).map((tf) => (
            <button
              key={tf}
              type="button"
              onClick={() => setTimeframe(tf)}
              className={`rounded px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                timeframe === tf
                  ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                  : "text-slate-400 hover:text-slate-200 border border-slate-800"
              }`}
            >
              {tf}
            </button>
          ))}
          <button
            type="button"
            onClick={() => void loadCandles()}
            className="ml-1 rounded border border-slate-800 px-2 py-0.5 text-[11px] text-slate-400 hover:text-slate-200"
          >
            {loading ? "..." : "Refresh"}
          </button>
        </div>
      </div>

      {!pairAddress ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          No pinned pool address available for real OHLCV candle lookup.
        </div>
      ) : fetchErr ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-rose-500/30 bg-rose-500/5 text-xs text-rose-300">
          Candle data unavailable: {fetchErr}
        </div>
      ) : candles.length === 0 || !chartMetrics ? (
        <div className="flex h-48 flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-slate-800 text-xs text-slate-400">
          <span>{loading ? "Loading genuine GeckoTerminal OHLCV candles..." : "No real OHLCV candles returned yet."}</span>
          {data?.error && <span className="text-[11px] text-amber-400">Upstream status: {data.error}</span>}
        </div>
      ) : (
        <div className="relative w-full overflow-x-auto">
          <svg viewBox={`0 0 ${W} ${H}`} className="h-[260px] w-full min-w-[460px] select-none">
            {/* Horizontal grid lines */}
            {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
              const y = PAD_T + frac * plotH;
              const price = chartMetrics.maxP - frac * (chartMetrics.maxP - chartMetrics.minP);
              return (
                <g key={frac}>
                  <line x1={PAD_L} y1={y} x2={W - PAD_R} y2={y} stroke="#1e293b" strokeWidth="1" strokeDasharray="2 4" />
                  <text x={W - PAD_R + 5} y={y + 3} fill="#64748b" fontSize="9" fontFamily="monospace">
                    {formatUsd(price)}
                  </text>
                </g>
              );
            })}

            {/* Volume bars + Candlesticks */}
            {candles.map((c, i) => {
              const step = plotW / Math.max(candles.length, 1);
              const cx = PAD_L + i * step + step / 2;
              const bodyW = Math.max(2, Math.min(9, step * 0.65));
              const up = c.close >= c.open;
              const color = up ? "#10b981" : "#f43f5e";
              const yHigh = yFor(c.high);
              const yLow = yFor(c.low);
              const yOpen = yFor(c.open);
              const yClose = yFor(c.close);
              const bodyTop = Math.min(yOpen, yClose);
              const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
              const volH = ((c.volume || 0) / chartMetrics.maxVol) * 28;

              return (
                <g key={c.timestamp}>
                  <rect
                    x={cx - bodyW / 2}
                    y={H - 12 - volH}
                    width={bodyW}
                    height={volH}
                    fill={up ? "rgba(16,185,129,0.22)" : "rgba(244,63,94,0.22)"}
                  />
                  <line x1={cx} y1={yHigh} x2={cx} y2={yLow} stroke={color} strokeWidth="1.2" />
                  <rect x={cx - bodyW / 2} y={bodyTop} width={bodyW} height={bodyH} fill={color} rx="0.5" />
                </g>
              );
            })}

            {/* Price Overlays (Entry, Current, SL, TP, Trailing) */}
            {overlays.map((ov) => {
              const y = Math.max(PAD_T, Math.min(PAD_T + plotH, yFor(ov.price)));
              return (
                <g key={ov.label}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={W - PAD_R}
                    y2={y}
                    stroke={ov.color}
                    strokeWidth="1.1"
                    strokeDasharray={ov.label === "NOW" ? "0" : "4 3"}
                    opacity="0.85"
                  />
                  <rect x={W - PAD_R + 2} y={y - 7} width={72} height={14} rx="2" fill={ov.color} opacity="0.18" />
                  <text x={W - PAD_R + 5} y={y + 3} fill={ov.color} fontSize="8.5" fontWeight="bold" fontFamily="monospace">
                    {ov.label}
                  </text>
                </g>
              );
            })}

            {/* Executed Trade Markers */}
            {(data?.trade_markers ?? []).map((tm) => {
              const tSec = Math.floor(new Date(tm.timestamp).getTime() / 1000);
              if (!Number.isFinite(tSec)) return null;
              let nearestIdx = -1;
              let bestDiff = Infinity;
              candles.forEach((c, idx) => {
                const d = Math.abs(c.timestamp - tSec);
                if (d < bestDiff) {
                  bestDiff = d;
                  nearestIdx = idx;
                }
              });
              if (nearestIdx < 0 || bestDiff > 3600) return null;
              const step = plotW / Math.max(candles.length, 1);
              const cx = PAD_L + nearestIdx * step + step / 2;
              const isBuy = tm.side === "BUY";
              const cy = isBuy ? yFor(candles[nearestIdx].low) + 10 : yFor(candles[nearestIdx].high) - 10;
              return (
                <text
                  key={tm.id}
                  x={cx}
                  y={Math.max(PAD_T + 8, Math.min(PAD_T + plotH, cy))}
                  textAnchor="middle"
                  fontSize="10"
                  fill={isBuy ? "#38bdf8" : "#f59e0b"}
                >
                  {isBuy ? "▲" : "▼"}
                </text>
              );
            })}
          </svg>
        </div>
      )}
    </div>
  );
}
