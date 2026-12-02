import assert from "node:assert/strict";
import test from "node:test";
import {
  adaptTelemetryToWorkstation,
  selectStablePositionId,
} from "../src/lib/workstation-adapter.ts";
import {
  isSameOriginMutation,
  isValidReconstructedTelemetry,
  ProxyConfigError,
  resolveBackendOrigin,
} from "../src/lib/backend-proxy.ts";
import type { TelemetryPayload } from "../src/lib/types.ts";

function makeBasePayload(overrides: Partial<TelemetryPayload> = {}): TelemetryPayload {
  return {
    focus_state: "SCANNING",
    execution_mode: "paper",
    hunting_lane: "momentum_runners",
    active_mint: null,
    active_symbol: null,
    chart_positions: [],
    whale_positions: [],
    active_positions: [],
    max_chart_positions: 3,
    max_whale_positions: 3,
    active_watchlist: [],
    live_jupiter_pnl: null,
    sol_balance: 0.7,
    daily_pnl_sol: 0.0,
    daily_max_loss_hit: false,
    latest_decision_1_rationale: "",
    decision_1_rationales: [],
    recent_trades: [],
    closed_trades_summary: {
      total_trades: 0,
      known_trades: 0,
      unknown_trades: 0,
      wins: 0,
      losses: 0,
      win_rate_pct: null,
      net_pnl_sol: null,
    },
    active_cooldowns: [],
    updated_at: "2026-12-01T22:00:00+00:00",
    ...overrides,
  };
}

test("empty positions and history produce truthful empty/N/A states", () => {
  const vm = adaptTelemetryToWorkstation(makeBasePayload());
  assert.equal(vm.executionMode, "paper");
  assert.equal(vm.cashSol, 0.7);
  assert.equal(vm.exposureSol, 0);
  assert.equal(vm.indicativeMarkEquitySol, 0.7);
  assert.equal(vm.positions.length, 0);
  assert.equal(vm.performance.winRatePct, null);
  assert.equal(vm.performance.netPnlSol, null);
  assert.equal(selectStablePositionId(vm.positions, "old-id"), null);
});

test("valid snapshot with open positions, stable selection, and entry halt", () => {
  const payload = makeBasePayload({
    focus_state: "IN_POSITION",
    daily_pnl_sol: -0.15,
    daily_max_loss_hit: true,
    active_positions: [
      {
        slot: "chart_slot",
        mint: "MINT_A",
        symbol: "ALPHA",
        strategy: "BREAKOUT_IGNITION",
        triggering_wallets: [],
        entry_sol: 0.5,
        initial_entry_sol: 0.5,
        remaining_cost_basis_sol: 0.5,
        partial_tp_taken: false,
        realized_partial_pnl_sol: 0,
        current_sol_value: 0.58,
        peak_sol_value: 0.6,
        pnl_sol: 0.08,
        pnl_pct: 16.0,
        breakeven_armed: true,
        trail_armed: true,
        retrace_low_sol: null,
        run_peak_sol: null,
        watch_started_at: null,
        last_5m_buy_ratio: 0.72,
        last_5m_sell_ratio: 0.28,
        last_liquidity_usd: 85000,
      },
      {
        slot: "whale_slot",
        mint: "MINT_B",
        symbol: "BETA",
        strategy: "WHALE_SCALP",
        triggering_wallets: ["W1"],
        entry_sol: 0.25,
        initial_entry_sol: 0.25,
        remaining_cost_basis_sol: 0.25,
        partial_tp_taken: false,
        realized_partial_pnl_sol: 0,
        current_sol_value: 0.24,
        peak_sol_value: 0.26,
        pnl_sol: -0.01,
        pnl_pct: -4.0,
        breakeven_armed: false,
        trail_armed: false,
        retrace_low_sol: null,
        run_peak_sol: null,
        watch_started_at: null,
        last_5m_buy_ratio: null,
        last_5m_sell_ratio: null,
        last_liquidity_usd: null,
      },
    ],
  });

  const vm = adaptTelemetryToWorkstation(payload);
  assert.equal(vm.dailyMaxLossHit, true);
  assert.equal(vm.chartOpenCount, 1);
  assert.equal(vm.whaleOpenCount, 1);
  assert.equal(vm.exposureSol, 0.75);
  assert.equal(Number(vm.indicativeMarkEquitySol?.toFixed(4)), 1.52);

  // Selection stays locked on second position across polls
  const secondId = vm.positions[1].id;
  assert.equal(selectStablePositionId(vm.positions, secondId), secondId);
  assert.equal(selectStablePositionId(vm.positions, "removed-id"), vm.positions[0].id);
});

test("unknown valuation (zero default current_sol_value) marks equity and PnL unavailable", () => {
  const payload = makeBasePayload({
    focus_state: "IN_POSITION",
    active_positions: [
      {
        slot: "chart_slot",
        mint: "MINT_Z",
        symbol: "ZERO",
        strategy: "SCALPER",
        triggering_wallets: [],
        entry_sol: 0.5,
        initial_entry_sol: 0.5,
        remaining_cost_basis_sol: 0.5,
        partial_tp_taken: false,
        realized_partial_pnl_sol: 0,
        current_sol_value: 0.0,
        peak_sol_value: 0.0,
        pnl_sol: -0.5,
        pnl_pct: -100.0,
        breakeven_armed: false,
        trail_armed: false,
        retrace_low_sol: null,
        run_peak_sol: null,
        watch_started_at: null,
        last_5m_buy_ratio: null,
        last_5m_sell_ratio: null,
        last_liquidity_usd: null,
      },
    ],
  });

  const vm = adaptTelemetryToWorkstation(payload);
  assert.equal(vm.positions[0].markedValueSol, null);
  assert.equal(vm.positions[0].markedPnlSol, null);
  assert.equal(vm.indicativeMarkEquitySol, null);
  assert.match(vm.equityCoverageNote, /Unavailable/);
});

test("proxy rejects missing config in production and validates reconstructed telemetry schema", () => {
  const prevVercel = process.env.VERCEL;
  const prevUrl = process.env.BACKEND_API_URL;
  const prevFallback = process.env.SOLANA_AGENT_URL;
  try {
    process.env.VERCEL = "1";
    delete process.env.BACKEND_API_URL;
    delete process.env.SOLANA_AGENT_URL;
    assert.throws(
      () => resolveBackendOrigin(),
      (err: unknown) => err instanceof ProxyConfigError && err.code === "MISSING_CONFIG",
    );

    process.env.BACKEND_API_URL = "http://solana-api.projectkami.net";
    assert.throws(
      () => resolveBackendOrigin(),
      (err: unknown) => err instanceof ProxyConfigError && err.code === "INVALID_CONFIG",
    );

    process.env.BACKEND_API_URL = "https://solana-api.projectkami.net";
    assert.equal(resolveBackendOrigin().origin, "https://solana-api.projectkami.net");
  } finally {
    if (prevVercel === undefined) delete process.env.VERCEL;
    else process.env.VERCEL = prevVercel;
    if (prevUrl === undefined) delete process.env.BACKEND_API_URL;
    else process.env.BACKEND_API_URL = prevUrl;
    if (prevFallback === undefined) delete process.env.SOLANA_AGENT_URL;
    else process.env.SOLANA_AGENT_URL = prevFallback;
  }

  assert.equal(isValidReconstructedTelemetry(makeBasePayload()), true);
  assert.equal(isValidReconstructedTelemetry({ detail: "nope" }), false);
  assert.equal(isValidReconstructedTelemetry(null), false);
});

test("AI decisions feed deduplicates by mint and keeps latest metrics", () => {
  const payload = makeBasePayload({
    decision_1_rationales: [
      {
        timestamp: "2026-12-01T22:05:00+00:00",
        mint: "MINT_DUP",
        symbol: "OFFCUT",
        phase: "ENTRY",
        action: "BUY",
        confidence: 0.78,
        rationale: "[Cache] narr=2.0 vamp=0.49 live_mom=3.4",
      },
      {
        timestamp: "2026-12-01T22:04:00+00:00",
        mint: "MINT_DUP",
        symbol: "OFFCUT",
        phase: "ENTRY",
        action: "WATCH",
        confidence: 0.55,
        rationale: "[Cache] narr=2.0 vamp=0.49 live_mom=1.9",
      },
      {
        timestamp: "2026-12-01T22:03:00+00:00",
        mint: "MINT_OTHER",
        symbol: "JIMMY",
        phase: "ENTRY",
        action: "WATCH",
        confidence: 0.55,
        rationale: "[Cache] narr=2.2 vamp=0.67 live_mom=1.3",
      },
    ],
  });

  const vm = adaptTelemetryToWorkstation(payload);
  assert.equal(vm.decisions.length, 2);
  assert.equal(vm.decisions[0].mint, "MINT_DUP");
  assert.equal(vm.decisions[0].action, "BUY");
  assert.equal(vm.decisions[0].confidence, 0.78);
  assert.equal(vm.decisions[1].mint, "MINT_OTHER");
});

test("operator proxy CSRF check allows same-origin and rejects cross-origin mutations", () => {
  const sameOriginPost = new Request("http://localhost:3000/api/terminal/mode", {
    method: "POST",
    headers: { host: "localhost:3000", origin: "http://localhost:3000" },
  });
  assert.equal(isSameOriginMutation(sameOriginPost), true);

  const crossOriginPost = new Request("http://localhost:3000/api/terminal/mode", {
    method: "POST",
    headers: { host: "localhost:3000", origin: "https://evil.example.com" },
  });
  assert.equal(isSameOriginMutation(crossOriginPost), false);

  const crossSiteFetch = new Request("http://localhost:3000/api/terminal/mode", {
    method: "POST",
    headers: { host: "localhost:3000", "sec-fetch-site": "cross-site" },
  });
  assert.equal(isSameOriginMutation(crossSiteFetch), false);

  const getReq = new Request("http://localhost:3000/api/terminal/state", {
    method: "GET",
    headers: { host: "localhost:3000", origin: "https://evil.example.com" },
  });
  assert.equal(isSameOriginMutation(getReq), true);
});
