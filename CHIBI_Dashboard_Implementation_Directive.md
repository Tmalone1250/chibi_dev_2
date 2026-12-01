# CHIBI — Adaptive Dashboard Implementation Directive

Implement the new CHIBI dashboard in `Tmalone1250/chibi_dev_2` (https://github.com/Tmalone1250/chibi_dev_2). The reconstructed backend is the source of truth. Restore the adaptive trading workstation design previously developed in `solana-trading-agent/dev_3`, while binding it to the reconstructed system's actual data. This is a focused dashboard implementation task, not a trading-engine redesign, comprehensive audit, or new readiness process. Complete the implementation and focused frontend verification in one pass.

## 1. Reference implementation and target repository

The original adaptive dashboard is available at commit `bf7d45dd0ad078f19d5ce7740a483168b0a8edc6` in `Tmalone1250/solana-trading-agent`. Use the following as a design and component reference (not a backend to transplant):

- [AdaptiveDashboardClient.tsx](https://github.com/Tmalone1250/solana-trading-agent/blob/bf7d45dd0ad078f19d5ce7740a483168b0a8edc6/dashboard/src/components/AdaptiveDashboardClient.tsx)
- [Adaptive telemetry types and formatting](https://github.com/Tmalone1250/solana-trading-agent/blob/bf7d45dd0ad078f19d5ce7740a483168b0a8edc6/dashboard/src/lib/adaptive-telemetry.ts)
- [ActivePositionHero.tsx](https://github.com/Tmalone1250/solana-trading-agent/blob/bf7d45dd0ad078f19d5ce7740a483168b0a8edc6/dashboard/src/components/ActivePositionHero.tsx)
- [RecentTradesTable.tsx](https://github.com/Tmalone1250/solana-trading-agent/blob/bf7d45dd0ad078f19d5ce7740a483168b0a8edc6/dashboard/src/components/RecentTradesTable.tsx)

At the time of writing, the new repository's default branch is `master`. Confirm the current local branch and revision before editing; use the new repository, not the old worktree. The observed reconstructed implementation has:

| Existing file | Role |
|---|---|
| `backend/src/chibi/main.py` | Existing autonomous engine and Uvicorn lifecycle |
| `backend/src/chibi/api/telemetry.py` | Existing read-only `GET /api/telemetry` producer |
| `dashboard/src/app/page.tsx` | Dashboard entry point |
| `dashboard/src/components/DashboardClient.tsx` | Old dashboard orchestration to replace |
| `dashboard/src/lib/types.ts` | Existing telemetry types |
| `dashboard/src/lib/backend-proxy.ts` | Existing server-side upstream configuration/authentication |
| `dashboard/src/app/api/telemetry/route.ts` | Existing browser-facing telemetry route |
| `dashboard/.env.example` | Existing environment variable contract |
| `dashboard/vercel.json` | Existing Vercel configuration |

The reconstructed backend currently exposes legacy-shaped telemetry, including chart/whale lanes, watchlist scores and closed-trade summary. Do not assume it implements the previous adaptive runtime or its `/api/adaptive/telemetry` endpoint. Check only the current route, relevant types and producer fields necessary to wire the dashboard; no full codebase audit.

## 2. Deployment and connectivity — retain the working path

Use the existing Vercel project for the frontend and the existing host/tunnel for the backend. The Python engine, DuckDB and provider clients remain on their existing host. Vercel must not run the trading engine. Do not require a local frontend, new credentials, new infrastructure or a second trading process.

```text
Existing backend .env -> CHIBI engine + existing DB
                              |
                     GET /api/telemetry
                              |
                 Existing Cloudflare tunnel
                              |
                 Vercel server-side API proxy
                              |
                    New CHIBI dashboard
```

Reuse `dashboard/src/lib/backend-proxy.ts` and its existing server-only settings:

| Variable | Required behavior |
|---|---|
| `BACKEND_API_URL` | Configured backend origin; previously observed tunnel `https://solana-api.projectkami.net`. Confirm this still targets the reconstructed engine. |
| `SOLANA_AGENT_URL` | Existing compatibility fallback, only if configured |
| `BACKEND_API_KEY` | Existing optional Bearer credential, matching backend `TELEMETRY_API_KEY` when enabled |
| `BACKEND_TIMEOUT_MS` | Existing timeout setting; default 8000 ms |

Use the same-origin browser route `/api/telemetry` and the actual current upstream `/api/telemetry`. If the current checkout has subsequently introduced an adaptive endpoint, use it only after confirming it exists and matches the current producer. Do not hardcode the previous `/api/adaptive/telemetry` contract or route to a retired agent. No production localhost fallback: on Vercel a missing backend origin should return a sanitized configuration error, not try `127.0.0.1:8002`. Keep local HTTP fallback only for local development. Require HTTPS for remote upstreams, keep credentials server-side, reject embedded credentials and redirects for authenticated telemetry, and preserve existing access control. No arbitrary browser-supplied upstream URLs. If authenticated telemetry is configured, do not strip its authentication or expose private data through an unauthenticated proxy. Never expose or log secret values or raw upstream error bodies. Reuse existing deployment protection if configured.

Fetch telemetry with `cache: "no-store"` and return no-store headers. Distinguish upstream HTTP failures, timeout, invalid JSON, invalid schema and missing configuration with sanitized diagnostic codes. Do not collapse a valid legacy-shaped response into a false 503 merely because it lacks an old adaptive provenance field. Validate against the reconstructed contract instead. Verify both the actual tunnel route and the Vercel same-origin route once. Keep the existing Vercel project, dashboard root and environment configuration; check which branch/repository it actually builds before deployment. If access to change the Vercel project is unavailable, provide the single required operator action rather than rebuilding deployment infrastructure.

## 3. Visual direction — CHIBI trading workstation

Restore the adaptive dashboard's compact dark slate design. Keep the CHIBI identity and existing logo (`dashboard/public/chibi_agent.png`), but replace the old strategy-centric page with an operator-focused workstation. Use near-black/slate surfaces, restrained borders, cool blue/cyan selection accents, emerald positive values, rose negative values and amber warnings. Use tabular numerals and monospace for identifiers, timestamps and financial values. Avoid excessive gradients, animations, huge empty cards and decorative meters. Keep dense, legible tables with sticky headers and independent vertical scrolling. Mobile must be usable without whole-page horizontal scrolling; allow horizontal scrolling inside tables or use stacked rows. The operator should see the state of the agent at a glance.

Desktop layout (suggested):

```text
+---------------------------------------------------------------------+
| CHIBI logo | Adaptive Trading | PAPER | connection | last update    |
+---------------------------------------------------------------------+
| Cash SOL | Exposure SOL | Open / Max | Daily PnL | Net exit equity  |
+------------------------------------------+--------------------------+
| Selected active position                 | Runtime / entry status   |
| Token, identity, entry, PnL, protection   | Risk / provider status   |
+------------------------------------------+--------------------------+
| Active Trades (scrollable, selectable by stable position identity)  |
+------------------------------------------+--------------------------+
| Candidate pipeline / discovery           | AI decisions & events    |
+------------------------------------------+--------------------------+
| Recent closed lifecycles / performance                              |
+---------------------------------------------------------------------+
```

On mobile, stack status and balance first, selected position and active trades next, then candidate/decision feed and closed history. Make secondary diagnostics collapsible, not the primary trading view. Keep active trade selection stable across polling and sorting. Empty positions must display a genuine "No open positions" state, never a placeholder trade.

## 4. Data mapping to the reconstructed engine

Implement a small typed presentation adapter between current telemetry and the dashboard view model. Do not rename or alter the engine's underlying state or financial calculations to fit old UI types. Do not make the frontend infer actual trades or provider activity from unrelated metrics.

### Header and portfolio

| Dashboard item | Current source / behavior |
|---|---|
| Execution mode | `execution_mode`; prominently label PAPER when paper. Never override a different backend value. |
| Runtime focus / lane | `focus_state`, `hunting_lane`; secondary metadata, not connection health |
| Cash | `sol_balance` (or authoritative `cash_sol` if a current adaptive producer exists) |
| Open positions | `active_positions`, with chart/whale arrays as compatible fallback; avoid double counting |
| Capacity | `max_chart_positions`, `max_whale_positions` for applicable lanes; label by lane unless authoritative aggregate capacity exists |
| Daily PnL | `daily_pnl_sol` |
| Daily loss halt | `daily_max_loss_hit`; use actual risk limit if available, do not assume the old adaptive limit |
| Timestamp | `updated_at` is snapshot generation time, not necessarily market evidence freshness; display last successful poll separately |
| Exposure | Remaining invested basis of unique open positions, only if complete and well defined; otherwise unavailable |
| Equity / net liquidation | Only authoritative net exit estimates with adequate freshness/coverage; otherwise show unavailable or clearly labeled indicative mark equity, never pretend marks are executable quotes |

### Selected position hero and Active Trades table

Use `active_positions` as the primary reconstructed list. Each row must show symbol, mint (copyable or explorer link), lane/strategy where applicable, entry SOL, remaining cost basis, current marked value if valid, reported PnL SOL / %, protection flags and available holding time. Include entry/exit quote estimates, quote age/source, current AI assessment, pending exit and lifecycle ID only when the current producer actually supplies them. Prefer canonical mint and pinned pair/DEX when available. Select using `lifecycle_id` if present; otherwise use a stable backend position identifier or documented composite slot/mint identity, not array index. If multiple positions share that identity, require a unique backend ID rather than merging rows. Highlight the selected position and retain selection across refresh. Use the current value semantics, label mark-based PnL distinctly from net executable PnL, and never derive net PnL from absent costs. Unknown is not zero. The old producer uses zero defaults for some fields; verify underlying availability before interpreting those values as real market marks.

### Candidate pipeline / discovery

Use `active_watchlist` for the currently tracked candidates. Display symbol, mint, pool, discovery source, observed market cap/liquidity (when available), current stage/status, time tracked, last evaluation and available rejection/block reason. Show `scores.action`, `scores.approved`, actual decision rationale and source timestamps where supplied. The reconstructed system has `SOAKING`, `READY`, `BLOCKED`, `APPROVED` states; render them truthfully rather than invent adaptive ENTER/WATCH/PASS outcomes. If the running engine exposes adaptive candidate events, show its actual DISCOVERED/ENTRY_BLOCKED/ENTER/WATCH/PASS/INSUFFICIENT_EVIDENCE statuses instead. Never translate a blocked token into a completed trade. If a field is not available, omit it or show unknown. Move the old Breakout Meter, whale roster, insider-scanner controls and strategy-specific panels out of the primary workstation. Preserve useful existing read-only views as optional secondary tabs if they are still relevant; do not remove backend strategies or functionality.

### AI decisions and event feed

Use `latest_decision_1_rationale` and `decision_1_rationales` (inspect actual row type). Display newest-first with timestamp, token identity, decision/action, rationale and confidence only if emitted by the model. Keep safety, eligibility and provider denials visually distinct from AI decisions. If current runtime offers `candidate_session.events`, use the actual event fields: `status`, `observed_at`, `mint`, `pool`, `dex`, `reason`, `evidence_at`, `evidence_status`, `evidence_source`. Do not create synthetic AI explanations or confidence scores, or mistake a rejected candidate for an AI decision. Use a bounded scrollable feed; show the last event age without claiming it is the last successful provider request.

### Recent closed lifecycles and performance

Use `recent_trades` and `closed_trades_summary` (or current adaptive `closed_trades` if actually exposed). Preserve backend lifecycle identity and authoritative net accounting. Show token, entry SOL, exit SOL, realized net PnL SOL / %, total known fees, hold time, exit reason and close timestamp when supplied. Newest first, sticky headers and a reasonable visible row count (about 15); retain access to existing history/export if available. Display total closed lifecycles, wins, losses, known/unknown PnL count and win rate only using the proper known-complete lifecycle denominator. Do not count partial exits as separate wins/losses or label gross profit as net. If summary is incomplete or only a recent subset is available, label the scope and do not imply all-time performance. No trades means win rate N/A, not 0% failure. A PnL chart is optional only if genuine timestamped equity/lifecycle data supports it; do not generate a fictional historical chart.

### Runtime, safety and provider usage

Expose actual entry-halt reasons, protection state, pending exits, unresolved exposure, clock/evidence freshness, provider backoff, and ordinary/protected budgets if the reconstructed engine supplies those. For a genuine adaptive producer, these live under `candidate_session` with `budget.usage`, `entry_halt`, `protection`, `protection_degraded`, `pending_exit`, `unresolved_exposure`, `safety`, `latest_settlement` and `clock_status`. Render used/remaining per provider and lane, distinguish internal rolling limits from external 429, and preserve null cutoffs for ongoing operations. Do not hardcode the previous 205-attempt experiment, 3 SOL balance, one position, 15-minute horizon or historical safety rules as current values. The new engine may use different limits. Existing `x_discovery` and `whale_discovery` are feature telemetry, not general API usage counters. If no general provider counters are exposed, display "Provider usage not reported" rather than inventing counts. Do not add provider requests for dashboard diagnostics. A small read-only telemetry extension is acceptable only when the data already exists in the runtime and can be exposed without changing trading behavior, adding network calls or accessing an active DB through another owner. Otherwise defer that field.

## 5. Polling, formatting and operational states

- Poll the same-origin telemetry endpoint approximately every 3 seconds after the preceding request completes; no overlapping requests. Cancel on unmount, back off on failures (e.g. 5–15 seconds), and recover automatically. No market-provider calls from the browser or dashboard proxy beyond the existing backend telemetry request.
- Distinguish connecting, connected, stale/unavailable, runtime stopped and entries halted. HTTP 200 is connectivity, not proof that the agent is trading. A running but halted engine must show both facts.
- On failure, clear live numbers or retain a clearly labeled last-known snapshot with its timestamp; never leave stale numbers styled as live. Do not reset to fictional defaults. Repeated successful polls of unchanged events do not imply new trading activity.
- Use SOL consistently; do not interpret USD market cap or native quote values as SOL. Format percent units according to the producer (percentage vs fraction), preserve sign, and distinguish zero, null and undefined. Use UTC internally and readable local time with timezone indication in the UI.
- Keep the dashboard read-only. Do not add start/stop, manual buy/sell, webhook sync or live-mode controls to the primary screen. Existing operational controls are outside this task.

## 6. Implementation sequence and acceptance

1. Confirm the new repository and actual current telemetry route/type contract. Inspect only the relevant backend producer and frontend proxy/types. Retrieve the old adaptive components as visual reference, then implement against the new system rather than copying the old backend.
2. Replace the old dashboard page/component with the workstation layout. Add a typed adapter and reusable status, portfolio, position, candidate, decision and history components where useful. Preserve logo, existing framework and dependencies where possible.
3. Wire the existing Vercel proxy and environment configuration. Fix only dashboard-related 503 causes, including schema mismatch and wrong upstream route. Keep backend credentials and trading configuration unchanged.
4. Run the existing frontend type check/build and focused UI/adapter tests. Test a valid current snapshot, empty positions/history, active position selection, unknown valuation, entry halted, unavailable endpoint and mobile layout. Fixtures are for testing only, never production fallback data.
5. Prepare the dashboard deployment in the existing Vercel project using the new repository and correct root/branch. If authorized and accessible, publish/deploy the dashboard changes; otherwise give the exact minimal step the operator needs. Verify direct tunnel telemetry and deployed same-origin telemetry using bounded read-only checks. No full backend audit, no timed trading smoke test, no forced trades, no reset of database/budgets, no migration, no new provider calls for validation. Preserve current running engine.
6. Report briefly: changed files, frontend build result, commit SHA/branch if published, deployed URL if available, actual telemetry route and any real remaining blockers. The operator's visual review of the working Vercel dashboard is the acceptance step.

**Definition of done:** The Vercel dashboard uses the new CHIBI workstation design, displays the reconstructed engine's real paper telemetry, shows live connectivity and truthful empty/halted/unavailable states, and correctly renders positions, candidates, decisions and closed trades as they arrive. No manual credential re-entry, no duplicate local frontend, and no strategy or runtime redesign. If a feature from the old adaptive dashboard has no equivalent current producer field, identify that limitation clearly rather than fabricating the data or delaying the whole dashboard.
