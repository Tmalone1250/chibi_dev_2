"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ActivePositionHero } from "@/components/ActivePositionHero";
import { FocusStateHeader } from "@/components/FocusStateHeader";
import { RecentTradesTable } from "@/components/RecentTradesTable";
import { WatchlistTable } from "@/components/WatchlistTable";
import { WhaleListCard } from "@/components/WhaleListCard";
import { TelemetryPayload } from "@/lib/types";

const POLL_INTERVAL_MS = 3000;

export function DashboardClient() {
  const [telemetry, setTelemetry] = useState<TelemetryPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastFetchedAt, setLastFetchedAt] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const fetchTelemetry = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const res = await fetch("/api/telemetry", {
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data: TelemetryPayload = await res.json();
      setTelemetry(data);
      setError(null);
      setLastFetchedAt(
        new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        }),
      );
    } catch (err) {
      if (err instanceof Error && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Network error");
    }
  }, []);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const loop = async () => {
      if (!active) return;
      await fetchTelemetry();
      if (active) {
        timer = setTimeout(loop, POLL_INTERVAL_MS);
      }
    };
    loop();

    return () => {
      active = false;
      if (timer) clearTimeout(timer);
      abortRef.current?.abort();
    };
  }, [fetchTelemetry]);

  return (
    <main className="mx-auto flex min-h-screen max-w-7xl flex-col gap-5 px-4 py-6 sm:px-6 lg:px-8">
      <FocusStateHeader
        telemetry={telemetry}
        error={error}
        lastFetchedAt={lastFetchedAt}
      />

      <ActivePositionHero telemetry={telemetry} />

      <WatchlistTable slots={telemetry?.active_watchlist ?? []} />

      <WhaleListCard
        whale={telemetry?.whale_discovery}
        onSynced={fetchTelemetry}
      />

      <RecentTradesTable
        trades={telemetry?.recent_trades ?? []}
        summary={telemetry?.closed_trades_summary}
      />
    </main>
  );
}
