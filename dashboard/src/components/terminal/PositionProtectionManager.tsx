"use client";

import { useCallback, useEffect, useState } from "react";

interface TakeProfitTarget {
  target_id: string;
  trigger_mode: "PNL_PCT" | "PRICE_USD";
  trigger_value: number;
  sell_pct_of_remaining: number;
  enabled: boolean;
}

interface ProtectionConfig {
  stop_loss: { enabled: boolean; pnl_pct: number | null; price_usd: number | null };
  breakeven: { enabled: boolean; activation_pnl_pct: number; protected_net_return_pct: number };
  trailing_take_profit: {
    enabled: boolean;
    activation_pnl_pct: number;
    pullback_from_peak_price_pct: number;
  };
  trailing_stop_loss: { enabled: boolean; pullback_from_peak_price_pct: number };
  take_profit_targets: TakeProfitTarget[];
}

interface ProtectionPlanRecord {
  protection_id: string;
  mint: string;
  position_opened_at: string;
  symbol: string;
  authorized_by: string;
  config_version: number;
  status: string;
  remaining_quantity_atomic: number;
  peak_price_usd: number | null;
  peak_sol_value: number | null;
  peak_net_pnl_pct: number | null;
  config: ProtectionConfig;
  state: Record<string, any>;
  warnings: Array<{ code: string; detail?: string; at?: string }>;
  last_evaluated_at: string | null;
  last_error: string | null;
}

interface ProtectionPreset {
  preset_id: string;
  name: string;
  description: string | null;
  is_system_template: boolean;
  config: ProtectionConfig;
}

interface PriceAlertRecord {
  alert_id: string;
  mint: string;
  symbol: string;
  condition_type: "PRICE_ABOVE" | "PRICE_BELOW" | "PNL_ABOVE" | "PNL_BELOW";
  threshold_value: number;
  note: string | null;
  status: string;
  triggered_at: string | null;
  triggered_price_usd: number | null;
}

interface PositionProtectionManagerProps {
  mint: string | null;
  symbol: string | null;
  openedAt: string | null;
  tokenDecimals?: number;
  onUpdated?: (message: string) => void;
}

const DEFAULT_CONFIG: ProtectionConfig = {
  stop_loss: { enabled: false, pnl_pct: 10, price_usd: null },
  breakeven: { enabled: false, activation_pnl_pct: 8, protected_net_return_pct: 1 },
  trailing_take_profit: { enabled: false, activation_pnl_pct: 15, pullback_from_peak_price_pct: 10 },
  trailing_stop_loss: { enabled: false, pullback_from_peak_price_pct: 12 },
  take_profit_targets: [],
};

function badgeClass(status: string): string {
  switch (status.toUpperCase()) {
    case "ACTIVE":
      return "border-cyan-500/40 bg-cyan-500/15 text-cyan-300";
    case "ARMED":
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
    case "PENDING":
      return "border-slate-600 bg-slate-800/80 text-slate-300";
    case "TRIGGERED":
    case "PARTIALLY_FILLED":
      return "border-amber-500/40 bg-amber-500/15 text-amber-300";
    case "FILLED":
      return "border-emerald-500/50 bg-emerald-500/20 text-emerald-200";
    case "FAILED":
      return "border-rose-500/50 bg-rose-500/15 text-rose-300";
    case "CANCELED":
    case "DISABLED":
    default:
      return "border-slate-700 bg-slate-900 text-slate-500";
  }
}

export function PositionProtectionManager({
  mint,
  symbol,
  openedAt,
  tokenDecimals = 6,
  onUpdated,
}: PositionProtectionManagerProps) {
  const [plan, setPlan] = useState<ProtectionPlanRecord | null>(null);
  const [presets, setPresets] = useState<ProtectionPreset[]>([]);
  const [alerts, setAlerts] = useState<PriceAlertRecord[]>([]);
  const [draft, setDraft] = useState<ProtectionConfig>(DEFAULT_CONFIG);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [presetNotice, setPresetNotice] = useState<string | null>(null);

  // New alert inputs
  const [alertType, setAlertType] = useState<PriceAlertRecord["condition_type"]>("PRICE_ABOVE");
  const [alertThreshold, setAlertThreshold] = useState("");
  const [alertNote, setAlertNote] = useState("");

  const loadData = useCallback(async () => {
    if (!mint) {
      setPlan(null);
      setAlerts([]);
      return;
    }
    try {
      const [protRes, presetRes, alertRes] = await Promise.all([
        fetch(`/api/terminal/protection/protections?mint=${encodeURIComponent(mint)}`, { cache: "no-store" }),
        fetch("/api/terminal/protection/protection-presets", { cache: "no-store" }),
        fetch(`/api/terminal/protection/alerts?mint=${encodeURIComponent(mint)}`, { cache: "no-store" }),
      ]);
      if (protRes.ok) {
        const j = await protRes.json();
        const list: ProtectionPlanRecord[] = Array.isArray(j.protections) ? j.protections : [];
        const matched =
          (openedAt ? list.find((p) => p.position_opened_at === openedAt) : list[0]) ?? list[0] ?? null;
        setPlan(matched);
        if (matched && !dirty) {
          setDraft({
            stop_loss: { ...DEFAULT_CONFIG.stop_loss, ...(matched.config?.stop_loss ?? {}) },
            breakeven: { ...DEFAULT_CONFIG.breakeven, ...(matched.config?.breakeven ?? {}) },
            trailing_take_profit: {
              ...DEFAULT_CONFIG.trailing_take_profit,
              ...(matched.config?.trailing_take_profit ?? {}),
            },
            trailing_stop_loss: {
              ...DEFAULT_CONFIG.trailing_stop_loss,
              ...(matched.config?.trailing_stop_loss ?? {}),
            },
            take_profit_targets: Array.isArray(matched.config?.take_profit_targets)
              ? matched.config.take_profit_targets
              : [],
          });
        }
      }
      if (presetRes.ok) {
        const j = await presetRes.json();
        setPresets(Array.isArray(j.presets) ? j.presets : []);
      }
      if (alertRes.ok) {
        const j = await alertRes.json();
        setAlerts(Array.isArray(j.alerts) ? j.alerts : []);
      }
    } catch {
      // Non-fatal polling error
    }
  }, [mint, openedAt, dirty]);

  useEffect(() => {
    setDirty(false);
    setPresetNotice(null);
    setError(null);
    void loadData();
    const id = setInterval(() => void loadData(), 5000);
    return () => clearInterval(id);
  }, [loadData]);

  if (!mint) {
    return null;
  }

  const applyPresetToFormOnly = (presetId: string) => {
    const found = presets.find((p) => p.preset_id === presetId);
    if (!found) return;
    setDraft({
      stop_loss: { ...DEFAULT_CONFIG.stop_loss, ...(found.config?.stop_loss ?? {}) },
      breakeven: { ...DEFAULT_CONFIG.breakeven, ...(found.config?.breakeven ?? {}) },
      trailing_take_profit: {
        ...DEFAULT_CONFIG.trailing_take_profit,
        ...(found.config?.trailing_take_profit ?? {}),
      },
      trailing_stop_loss: {
        ...DEFAULT_CONFIG.trailing_stop_loss,
        ...(found.config?.trailing_stop_loss ?? {}),
      },
      take_profit_targets: Array.isArray(found.config?.take_profit_targets)
        ? found.config.take_profit_targets.map((t) => ({ ...t }))
        : [],
    });
    setDirty(true);
    setPresetNotice(
      `Loaded "${found.name}" into form fields only. Click "Save & Authorize Protection" to activate.`,
    );
  };

  const handleSave = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(
        `/api/terminal/protection/positions/${encodeURIComponent(mint)}/protection-plan`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...draft, opened_at: openedAt }),
        },
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Failed saving protection (HTTP ${res.status})`);
      }
      setDirty(false);
      setPresetNotice(null);
      await loadData();
      onUpdated?.(`Saved user protection plan for $${symbol || mint.slice(0, 6)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed saving protection plan.");
    } finally {
      setBusy(false);
    }
  };

  const handleDisableOrCancel = async (action: "disable" | "cancel") => {
    setBusy(true);
    setError(null);
    try {
      const qs = openedAt ? `?opened_at=${encodeURIComponent(openedAt)}` : "";
      const url =
        action === "disable"
          ? `/api/terminal/protection/positions/${encodeURIComponent(mint)}/protection-plan/disable${qs}`
          : `/api/terminal/protection/positions/${encodeURIComponent(mint)}/protection-plan${qs}`;
      const res = await fetch(url, { method: action === "disable" ? "POST" : "DELETE" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Failed to ${action} protection`);
      }
      setDirty(false);
      await loadData();
      onUpdated?.(`Protection plan ${action === "disable" ? "disabled" : "canceled"}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Operation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleAddAlert = async () => {
    const val = Number(alertThreshold);
    if (!Number.isFinite(val)) return;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/terminal/protection/alerts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mint,
          symbol: symbol || mint.slice(0, 6),
          position_opened_at: openedAt,
          condition_type: alertType,
          threshold_value: val,
          note: alertNote.trim() || null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Failed to create alert");
      setAlertThreshold("");
      setAlertNote("");
      await loadData();
      onUpdated?.("Non-executing price alert created.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed creating alert.");
    } finally {
      setBusy(false);
    }
  };

  const handleAlertStatus = async (alertId: string, status: "DISABLED" | "CANCELED") => {
    await fetch(`/api/terminal/protection/alerts/${encodeURIComponent(alertId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    await loadData();
  };

  const remTokensUi =
    plan && plan.remaining_quantity_atomic > 0
      ? (plan.remaining_quantity_atomic / 10 ** tokenDecimals).toLocaleString(undefined, {
          maximumFractionDigits: 2,
        })
      : "—";

  return (
    <section className="rounded-2xl border border-slate-800/90 bg-[#0b101d] p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-bold text-slate-100">
              User-Authorized Position Protection (${symbol || mint.slice(0, 6)})
            </h3>
            <span
              className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${badgeClass(
                plan?.status || "DISABLED",
              )}`}
            >
              {plan ? `${plan.status} · v${plan.config_version}` : "NOT CONFIGURED"}
            </span>
          </div>
          <p className="text-[11px] text-slate-400">
            Deterministic protective exits execute only under your explicit authorization (Paper Mode). Never opens BUYs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            defaultValue=""
            onChange={(e) => {
              if (e.target.value) applyPresetToFormOnly(e.target.value);
              e.target.value = "";
            }}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="">Load Preset (populates form only)...</option>
            {presets.map((p) => (
              <option key={p.preset_id} value={p.preset_id}>
                {p.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Persisted Runtime Telemetry Row */}
      {plan ? (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 rounded-xl border border-slate-800/70 bg-slate-950/60 p-2.5 text-[11px]">
          <div>
            <div className="text-slate-500">Peak Token Price</div>
            <div className="font-mono text-slate-200">
              {plan.peak_price_usd ? `$${plan.peak_price_usd.toPrecision(5)}` : "—"}
            </div>
          </div>
          <div>
            <div className="text-slate-500">Peak Net PnL</div>
            <div className="font-mono text-slate-200">
              {plan.peak_net_pnl_pct != null ? `${plan.peak_net_pnl_pct >= 0 ? "+" : ""}${plan.peak_net_pnl_pct.toFixed(1)}%` : "—"}
            </div>
          </div>
          <div>
            <div className="text-slate-500">Protected Qty</div>
            <div className="font-mono text-slate-200">{remTokensUi}</div>
          </div>
          <div>
            <div className="text-slate-500">Break-Even / Trail</div>
            <div className="flex gap-1.5 mt-0.5">
              <span className={`rounded border px-1.5 py-0.2 text-[10px] ${badgeClass(plan.state?.breakeven?.status || "DISABLED")}`}>
                BE: {plan.state?.breakeven?.status || "OFF"}
              </span>
              <span className={`rounded border px-1.5 py-0.2 text-[10px] ${badgeClass(plan.state?.trailing_take_profit?.status || "DISABLED")}`}>
                TTP: {plan.state?.trailing_take_profit?.status || "OFF"}
              </span>
            </div>
          </div>
        </div>
      ) : null}

      {presetNotice ? (
        <div className="rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-2 text-xs text-cyan-200">
          {presetNotice}
        </div>
      ) : null}
      {error ? (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      ) : null}
      {plan?.warnings && plan.warnings.length > 0 ? (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200 space-y-0.5">
          <div className="font-semibold">Protection Warnings:</div>
          {plan.warnings.slice(-3).map((w, idx) => (
            <div key={idx}>
              <span className="font-mono font-semibold">{w.code}</span>
              {w.detail ? ` — ${w.detail}` : ""}
            </div>
          ))}
        </div>
      ) : null}

      {/* Protection Rules Grid */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {/* Manual Stop Loss */}
        <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 space-y-2">
          <label className="flex items-center justify-between text-xs font-semibold text-slate-200">
            <span>Manual Stop Loss (Full Exit)</span>
            <input
              type="checkbox"
              checked={draft.stop_loss.enabled}
              onChange={(e) => {
                setDirty(true);
                setDraft({ ...draft, stop_loss: { ...draft.stop_loss, enabled: e.target.checked } });
              }}
            />
          </label>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <div>
              <span className="text-[10px] text-slate-400">PnL Loss % (pts)</span>
              <input
                type="number"
                step="0.5"
                value={draft.stop_loss.pnl_pct ?? ""}
                onChange={(e) => {
                  setDirty(true);
                  setDraft({
                    ...draft,
                    stop_loss: { ...draft.stop_loss, pnl_pct: e.target.value ? Number(e.target.value) : null },
                  });
                }}
                placeholder="10"
                className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
              />
            </div>
            <div>
              <span className="text-[10px] text-slate-400">Or Stop Price (USD)</span>
              <input
                type="number"
                step="any"
                value={draft.stop_loss.price_usd ?? ""}
                onChange={(e) => {
                  setDirty(true);
                  setDraft({
                    ...draft,
                    stop_loss: { ...draft.stop_loss, price_usd: e.target.value ? Number(e.target.value) : null },
                  });
                }}
                placeholder="Optional"
                className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
              />
            </div>
          </div>
        </div>

        {/* Break-Even Protection */}
        <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 space-y-2">
          <label className="flex items-center justify-between text-xs font-semibold text-slate-200">
            <span>Break-Even Protection (Fee-Adjusted Net PnL)</span>
            <input
              type="checkbox"
              checked={draft.breakeven.enabled}
              onChange={(e) => {
                setDirty(true);
                setDraft({ ...draft, breakeven: { ...draft.breakeven, enabled: e.target.checked } });
              }}
            />
          </label>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <div>
              <span className="text-[10px] text-slate-400">Arm at Net PnL %</span>
              <input
                type="number"
                step="0.5"
                value={draft.breakeven.activation_pnl_pct}
                onChange={(e) => {
                  setDirty(true);
                  setDraft({
                    ...draft,
                    breakeven: { ...draft.breakeven, activation_pnl_pct: Number(e.target.value) || 0 },
                  });
                }}
                className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
              />
            </div>
            <div>
              <span className="text-[10px] text-slate-400">Protected Net Floor %</span>
              <input
                type="number"
                step="0.5"
                value={draft.breakeven.protected_net_return_pct}
                onChange={(e) => {
                  setDirty(true);
                  setDraft({
                    ...draft,
                    breakeven: { ...draft.breakeven, protected_net_return_pct: Number(e.target.value) || 0 },
                  });
                }}
                className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
              />
            </div>
          </div>
          <p className="text-[10px] text-slate-500">
            Accounts for entry/exit fees &amp; partial exits; fills are not guaranteed under slippage or gaps.
          </p>
        </div>

        {/* Trailing Take Profit */}
        <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 space-y-2">
          <label className="flex items-center justify-between text-xs font-semibold text-slate-200">
            <span>Trailing Take Profit (Peak Token Price Pullback)</span>
            <input
              type="checkbox"
              checked={draft.trailing_take_profit.enabled}
              onChange={(e) => {
                setDirty(true);
                setDraft({
                  ...draft,
                  trailing_take_profit: { ...draft.trailing_take_profit, enabled: e.target.checked },
                });
              }}
            />
          </label>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <div>
              <span className="text-[10px] text-slate-400">Arm at PnL % (pts)</span>
              <input
                type="number"
                step="0.5"
                value={draft.trailing_take_profit.activation_pnl_pct}
                onChange={(e) => {
                  setDirty(true);
                  setDraft({
                    ...draft,
                    trailing_take_profit: {
                      ...draft.trailing_take_profit,
                      activation_pnl_pct: Number(e.target.value) || 0,
                    },
                  });
                }}
                className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
              />
            </div>
            <div>
              <span className="text-[10px] text-slate-400">Pullback from Peak Price %</span>
              <input
                type="number"
                step="0.5"
                value={draft.trailing_take_profit.pullback_from_peak_price_pct}
                onChange={(e) => {
                  setDirty(true);
                  setDraft({
                    ...draft,
                    trailing_take_profit: {
                      ...draft.trailing_take_profit,
                      pullback_from_peak_price_pct: Number(e.target.value) || 0,
                    },
                  });
                }}
                className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
              />
            </div>
          </div>
        </div>

        {/* Trailing Stop Loss */}
        <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 space-y-2">
          <label className="flex items-center justify-between text-xs font-semibold text-slate-200">
            <span>Trailing Stop Loss (Immediate Peak Pullback)</span>
            <input
              type="checkbox"
              checked={draft.trailing_stop_loss.enabled}
              onChange={(e) => {
                setDirty(true);
                setDraft({
                  ...draft,
                  trailing_stop_loss: { ...draft.trailing_stop_loss, enabled: e.target.checked },
                });
              }}
            />
          </label>
          <div className="text-xs">
            <span className="text-[10px] text-slate-400">Pullback from Peak Token Price %</span>
            <input
              type="number"
              step="0.5"
              value={draft.trailing_stop_loss.pullback_from_peak_price_pct}
              onChange={(e) => {
                setDirty(true);
                setDraft({
                  ...draft,
                  trailing_stop_loss: {
                    ...draft.trailing_stop_loss,
                    pullback_from_peak_price_pct: Number(e.target.value) || 0,
                  },
                });
              }}
              className="mt-0.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
            />
          </div>
        </div>
      </div>

      {/* Multiple / Partial Take-Profit Targets */}
      <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold text-slate-200">
            Take-Profit Targets (Partial &amp; Multi-Target)
          </span>
          <button
            type="button"
            onClick={() => {
              setDirty(true);
              setDraft({
                ...draft,
                take_profit_targets: [
                  ...draft.take_profit_targets,
                  {
                    target_id: `tp-${draft.take_profit_targets.length + 1}`,
                    trigger_mode: "PNL_PCT",
                    trigger_value: 25,
                    sell_pct_of_remaining: 50,
                    enabled: true,
                  },
                ],
              });
            }}
            className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 text-[11px] font-semibold text-cyan-300 hover:bg-cyan-500/20"
          >
            + Add TP Target
          </button>
        </div>

        {draft.take_profit_targets.length === 0 ? (
          <p className="text-[11px] text-slate-500">No take-profit targets configured.</p>
        ) : (
          <div className="space-y-1.5">
            {draft.take_profit_targets.map((t, idx) => {
              const tStatus = plan?.state?.take_profit_targets?.[t.target_id]?.status;
              return (
                <div key={t.target_id} className="grid grid-cols-12 items-center gap-2 text-xs">
                  <select
                    value={t.trigger_mode}
                    onChange={(e) => {
                      setDirty(true);
                      const next = [...draft.take_profit_targets];
                      next[idx] = { ...t, trigger_mode: e.target.value as "PNL_PCT" | "PRICE_USD" };
                      setDraft({ ...draft, take_profit_targets: next });
                    }}
                    className="col-span-3 rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-slate-200"
                  >
                    <option value="PNL_PCT">PnL %</option>
                    <option value="PRICE_USD">Price USD</option>
                  </select>
                  <input
                    type="number"
                    step="any"
                    value={t.trigger_value}
                    onChange={(e) => {
                      setDirty(true);
                      const next = [...draft.take_profit_targets];
                      next[idx] = { ...t, trigger_value: Number(e.target.value) || 0 };
                      setDraft({ ...draft, take_profit_targets: next });
                    }}
                    className="col-span-3 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
                  />
                  <div className="col-span-3 flex items-center gap-1">
                    <input
                      type="number"
                      min="1"
                      max="100"
                      value={t.sell_pct_of_remaining}
                      onChange={(e) => {
                        setDirty(true);
                        const next = [...draft.take_profit_targets];
                        next[idx] = { ...t, sell_pct_of_remaining: Number(e.target.value) || 0 };
                        setDraft({ ...draft, take_profit_targets: next });
                      }}
                      className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
                    />
                    <span className="text-[10px] text-slate-400">%</span>
                  </div>
                  <div className="col-span-2">
                    {tStatus ? (
                      <span className={`rounded border px-1.5 py-0.5 text-[10px] ${badgeClass(tStatus)}`}>
                        {tStatus}
                      </span>
                    ) : null}
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setDirty(true);
                      setDraft({
                        ...draft,
                        take_profit_targets: draft.take_profit_targets.filter((_, i) => i !== idx),
                      });
                    }}
                    className="col-span-1 text-rose-400 hover:text-rose-300 text-xs"
                  >
                    &times;
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Action Buttons */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleSave()}
            className="rounded-lg bg-cyan-500 px-3.5 py-1.5 text-xs font-bold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            {busy ? "Saving..." : "Save & Authorize Protection"}
          </button>
          {plan && plan.status !== "DISABLED" && plan.status !== "CANCELED" ? (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleDisableOrCancel("disable")}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-300 hover:text-amber-300"
              >
                Disable
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleDisableOrCancel("cancel")}
                className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-semibold text-rose-300 hover:bg-rose-500/20"
              >
                Cancel All
              </button>
            </>
          ) : null}
        </div>
      </div>

      {/* Non-Executing Price Alerts */}
      <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold text-slate-200">
            Non-Executing Price &amp; PnL Alerts ({alerts.length})
          </span>
          <span className="text-[10px] text-slate-500">Alerts notify only — never execute trades</span>
        </div>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-12 text-xs">
          <select
            value={alertType}
            onChange={(e) => setAlertType(e.target.value as PriceAlertRecord["condition_type"])}
            className="sm:col-span-3 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-200"
          >
            <option value="PRICE_ABOVE">Price Above (USD)</option>
            <option value="PRICE_BELOW">Price Below (USD)</option>
            <option value="PNL_ABOVE">PnL Above (%)</option>
            <option value="PNL_BELOW">PnL Below (%)</option>
          </select>
          <input
            type="number"
            step="any"
            value={alertThreshold}
            onChange={(e) => setAlertThreshold(e.target.value)}
            placeholder="Threshold"
            className="sm:col-span-3 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
          />
          <input
            type="text"
            value={alertNote}
            onChange={(e) => setAlertNote(e.target.value)}
            placeholder="Optional note"
            className="sm:col-span-4 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
          />
          <button
            type="button"
            disabled={busy || !alertThreshold}
            onClick={() => void handleAddAlert()}
            className="sm:col-span-2 rounded border border-slate-700 bg-slate-800 px-2.5 py-1 font-semibold text-slate-200 hover:bg-slate-700 disabled:opacity-50"
          >
            + Alert
          </button>
        </div>

        {alerts.length > 0 ? (
          <div className="divide-y divide-slate-800/70 text-[11px]">
            {alerts.map((a) => (
              <div key={a.alert_id} className="flex items-center justify-between py-1.5 gap-2">
                <div className="flex items-center gap-2">
                  <span className={`rounded border px-1.5 py-0.5 text-[10px] ${badgeClass(a.status)}`}>
                    {a.status}
                  </span>
                  <span className="font-mono text-slate-200">
                    {a.condition_type} {a.threshold_value}
                  </span>
                  {a.note ? <span className="text-slate-400">({a.note})</span> : null}
                </div>
                {a.status === "ACTIVE" ? (
                  <button
                    type="button"
                    onClick={() => void handleAlertStatus(a.alert_id, "CANCELED")}
                    className="text-slate-400 hover:text-rose-300"
                  >
                    Cancel
                  </button>
                ) : null}
              </div>
            ))}
          </div>
        ) : null}
      </div>
    </section>
  );
}
