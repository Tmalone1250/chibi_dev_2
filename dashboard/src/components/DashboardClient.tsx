"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ActiveTradesTable } from "@/components/ActiveTradesTable";
import { CandidateAndDecisionsRow } from "@/components/CandidateAndDecisionsRow";
import { ClosedLifecyclesTable } from "@/components/ClosedLifecyclesTable";
import { SelectedPositionPanel } from "@/components/SelectedPositionPanel";
import { PositionProtectionManager } from "@/components/terminal/PositionProtectionManager";
import {
  type ConnectionState,
  WorkstationHeader,
} from "@/components/WorkstationHeader";
import { TelemetryErrorPayload, TelemetryPayload } from "@/lib/types";
import {
  adaptTelemetryToWorkstation,
  selectStablePositionId,
} from "@/lib/workstation-adapter";

const BASE_POLL_MS = 3000;
const FAILURE_BACKOFF_MS = [5000, 10000, 15000];

export function DashboardClient() {
  const [payload, setPayload] = useState<TelemetryPayload | null>(null);
  const [connection, setConnection] = useState<ConnectionState>("connecting");
  const [errorDetail, setErrorDetail] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [lastPollAt, setLastPollAt] = useState<Date | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const hasSnapshotRef = useRef(false);
  const failureCountRef = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | null = null;

    async function poll() {
      let nextDelay = BASE_POLL_MS;
      try {
        const res = await fetch("/api/telemetry", {
          method: "GET",
          cache: "no-store",
          signal: controller.signal,
        });
        if (!res.ok) {
          const errBody: TelemetryErrorPayload = await res.json().catch(() => ({}));
          const detail = errBody.detail || `Telemetry returned HTTP ${res.status}.`;
          const code = errBody.code || `HTTP_${res.status}`;
          throw Object.assign(new Error(detail), { code });
        }

        const data: TelemetryPayload = await res.json();
        if (controller.signal.aborted) return;

        const adapted = adaptTelemetryToWorkstation(data);
        hasSnapshotRef.current = true;
        failureCountRef.current = 0;

        setPayload(data);
        setSelectedId((prev) => selectStablePositionId(adapted.positions, prev));
        setConnection("connected");
        setErrorDetail(null);
        setErrorCode(null);
        setLastPollAt(new Date());
      } catch (err) {
        if (controller.signal.aborted) return;
        const failIdx = Math.min(failureCountRef.current, FAILURE_BACKOFF_MS.length - 1);
        nextDelay = FAILURE_BACKOFF_MS[failIdx];
        failureCountRef.current += 1;

        const detail = err instanceof Error ? err.message : "Network error while fetching telemetry.";
        const code =
          err && typeof err === "object" && "code" in err && typeof err.code === "string"
            ? err.code
            : "NETWORK_ERROR";

        setErrorDetail(detail);
        setErrorCode(code);
        setConnection(hasSnapshotRef.current ? "stale" : "unavailable");
      } finally {
        if (!controller.signal.aborted) {
          timer = setTimeout(poll, nextDelay);
        }
      }
    }

    void poll();

    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, []);

  const vm = useMemo(
    () => (payload ? adaptTelemetryToWorkstation(payload) : null),
    [payload],
  );

  const selectedPosition = useMemo(() => {
    if (!vm || vm.positions.length === 0) return null;
    return vm.positions.find((p) => p.id === selectedId) ?? vm.positions[0];
  }, [vm, selectedId]);

  const isStale = connection === "stale";

  return (
    <main className="mx-auto flex min-h-screen min-w-0 max-w-7xl flex-col gap-4 overflow-x-clip px-4 py-5 text-slate-200 sm:px-6">
      <WorkstationHeader
        vm={vm}
        connection={connection}
        errorDetail={errorDetail}
        errorCode={errorCode}
        lastPollAt={lastPollAt}
      />

      {vm ? (
        <>
          <SelectedPositionPanel position={selectedPosition} vm={vm} stale={isStale} />

          {selectedPosition ? (
            <PositionProtectionManager
              mint={selectedPosition.mint}
              symbol={selectedPosition.symbol}
              openedAt={selectedPosition.openedAt ?? null}
            />
          ) : null}

          <ActiveTradesTable
            positions={vm.positions}
            selectedId={selectedPosition?.id ?? null}
            onSelect={setSelectedId}
            stale={isStale}
          />

          <CandidateAndDecisionsRow
            candidates={vm.candidates}
            decisions={vm.decisions}
            funnel={vm.discoveryFunnel}
            minConfidence={vm.aiDirectedMinConfidence}
            entryMode={vm.entryMode}
            minLiquidityUsd={vm.geminiAutonomousMinLiquidityUsd}
            stale={isStale}
          />

          <ClosedLifecyclesTable
            trades={vm.closedTrades}
            performance={vm.performance}
            stale={isStale}
          />
        </>
      ) : (
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 text-xs text-slate-400">
          {connection === "connecting"
            ? "Connecting to CHIBI telemetry..."
            : "Waiting for CHIBI telemetry service to respond."}
        </section>
      )}
    </main>
  );
}
