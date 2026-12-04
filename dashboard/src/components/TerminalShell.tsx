"use client";

import { useCallback, useEffect, useState } from "react";
import { Activity, Database, RefreshCw, ShieldCheck, Server } from "lucide-react";

interface DatabaseHealth {
  status: "ok" | "error";
  path: string;
  schema_version: number;
  memory_limit: string;
  threads: number;
  detail?: string | null;
}

interface SystemHealthResponse {
  status: "ok" | "degraded";
  service: string;
  version: string;
  phase: string;
  uptime_seconds: number;
  auth_enabled: boolean;
  trading_authority: false;
  autonomous_workers: number;
  rss_mb: number;
  database: DatabaseHealth;
}

interface ProviderStatus {
  name: string;
  configured: boolean;
  requires_api_key: boolean;
  base_url: string;
  backoff_active: boolean;
  capabilities: string[];
}

interface ProvidersHealthResponse {
  status: "ok" | "degraded";
  service: string;
  version: string;
  trading_authority: false;
  rss_mb: number;
  database: DatabaseHealth;
  providers: ProviderStatus[];
}

export function TerminalShell() {
  const [health, setHealth] = useState<SystemHealthResponse | null>(null);
  const [providers, setProviders] = useState<ProvidersHealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [hRes, pRes] = await Promise.all([
        fetch("/api/health", { cache: "no-store" }),
        fetch("/api/providers", { cache: "no-store" }),
      ]);

      if (!hRes.ok) {
        const body = await hRes.json().catch(() => ({}));
        throw new Error(body.detail || `Health check failed (HTTP ${hRes.status})`);
      }
      const hData = (await hRes.json()) as SystemHealthResponse;
      setHealth(hData);

      if (!pRes.ok) {
        const body = await pRes.json().catch(() => ({}));
        throw new Error(body.detail || `Provider check failed (HTTP ${pRes.status})`);
      }
      const pData = (await pRes.json()) as ProvidersHealthResponse;
      setProviders(pData);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reach backend API.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  return (
    <div className="min-h-screen bg-[#060911] text-slate-100">
      <header className="border-b border-slate-800/80 bg-[#0a101f]/90 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <img
              src="/chibi_agent.png"
              alt="CHIBI"
              className="h-9 w-9 rounded-lg border border-slate-700/80 object-cover"
            />
            <div>
              <h1 className="text-lg font-semibold tracking-tight text-slate-50">
                CHIBI Manual Trading Terminal
              </h1>
              <p className="text-xs text-slate-400">
                Step 1 Foundation &middot; Read-Only Infrastructure Shell
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-300">
              <ShieldCheck className="h-3.5 w-3.5" />
              No Trading Authority
            </span>
            <button
              type="button"
              onClick={() => void loadStatus()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700/80 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-6 px-6 py-8">
        {error && (
          <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 px-4 py-3 text-sm text-rose-200">
            {error}
          </div>
        )}

        <section className="grid gap-4 md:grid-cols-3">
          <div className="rounded-xl border border-slate-800 bg-[#0c1324] p-5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Backend API</span>
              <Server className="h-4 w-4 text-sky-400" />
            </div>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-xl font-semibold text-slate-100">
                {health ? health.status.toUpperCase() : loading ? "CHECKING..." : "OFFLINE"}
              </span>
              {health && (
                <span className="text-xs text-slate-400">v{health.version}</span>
              )}
            </div>
            <p className="mt-2 text-xs text-slate-400">
              {health
                ? `Uptime ${health.uptime_seconds}s · RSS ${health.rss_mb} MiB · Auth ${health.auth_enabled ? "ON" : "DEV OPEN"}`
                : "Connecting via Next.js server-side proxy"}
            </p>
          </div>

          <div className="rounded-xl border border-slate-800 bg-[#0c1324] p-5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Isolated Terminal DuckDB</span>
              <Database className="h-4 w-4 text-indigo-400" />
            </div>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-xl font-semibold text-slate-100">
                {health?.database.status === "ok" ? "READY" : loading ? "CHECKING..." : "UNAVAILABLE"}
              </span>
              {health && (
                <span className="text-xs text-slate-400">
                  schema v{health.database.schema_version}
                </span>
              )}
            </div>
            <p className="mt-2 truncate text-xs text-slate-400" title={health?.database.path}>
              {health
                ? `${health.database.path} (${health.database.memory_limit}, ${health.database.threads}T)`
                : "Dedicated database path isolated from legacy agent DB"}
            </p>
          </div>

          <div className="rounded-xl border border-slate-800 bg-[#0c1324] p-5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Execution Posture</span>
              <Activity className="h-4 w-4 text-emerald-400" />
            </div>
            <div className="mt-2 text-xl font-semibold text-emerald-300">
              0 Autonomous Workers
            </div>
            <p className="mt-2 text-xs text-slate-400">
              Manual-only foundation. No wallet signing, swap submission, or background strategies active.
            </p>
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-[#0c1324] p-6">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Market Data Provider Readiness
              </h2>
              <p className="text-xs text-slate-400">
                Reused read-only / quote-only clients loaded from the backend foundation
              </p>
            </div>
            <span className="text-xs text-slate-500">
              {providers ? `${providers.providers.length} clients registered` : "—"}
            </span>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {(providers?.providers ?? []).map((provider) => (
              <div
                key={provider.name}
                className="rounded-lg border border-slate-800/90 bg-[#080d1a] p-4"
              >
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium capitalize text-slate-100">
                    {provider.name}
                  </span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                      provider.configured
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {provider.configured
                      ? "Configured"
                      : provider.requires_api_key
                        ? "API Key Missing"
                        : "Ready"}
                  </span>
                </div>
                <p className="mt-1.5 truncate text-[11px] text-slate-500" title={provider.base_url}>
                  {provider.base_url}
                </p>
                <div className="mt-3 flex flex-wrap gap-1">
                  {provider.capabilities.map((cap) => (
                    <span
                      key={cap}
                      className="rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300"
                    >
                      {cap}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </section>

        <section className="grid gap-4 md:grid-cols-2">
          <div className="rounded-xl border border-dashed border-slate-800 bg-[#090f1d] p-5">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Step 2 &middot; Upcoming
            </h3>
            <p className="mt-1 text-sm font-medium text-slate-200">
              Discovery &amp; Market Intelligence
            </p>
            <p className="mt-1 text-xs text-slate-500">
              Token discovery feeds, safety screening, OHLCV charts, and intelligence overlays will attach to these provider clients in Step 2.
            </p>
          </div>
          <div className="rounded-xl border border-dashed border-slate-800 bg-[#090f1d] p-5">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Steps 3 &amp; 4 &middot; Upcoming
            </h3>
            <p className="mt-1 text-sm font-medium text-slate-200">
              Manual Trading, Position Protection &amp; Final Terminal UI
            </p>
            <p className="mt-1 text-xs text-slate-500">
              User-initiated execution workflows, user-configured position protection rules, and the full trading workstation UI are intentionally deferred.
            </p>
          </div>
        </section>
      </main>
    </div>
  );
}
