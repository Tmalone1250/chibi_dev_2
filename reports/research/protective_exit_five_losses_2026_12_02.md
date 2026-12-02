# Protective Exit Latency & Execution Quality Investigation (2026-12-02 15:04–15:57 UTC)

**Scope:** Read-only forensic reconstruction of five consecutive autonomous paper losses in `backend/data/research/telemetry.duckdb` (cohort `config_id=74bb08525bbe848e`, `deployment_revision=a3a6260`, `TRADE_SIZE_SOL=0.1` override in runtime state, `PAPER_TX_FEE_SOL=0.001`).

> **Evidence Classification:** All timestamps, PnL figures, scores, and market snapshots below are **verified** from `telemetry.duckdb` (`closed_trades`, `decision_events`, `ai_assessments`, `agent_actions`, `discovery_events`) and source code (`backend/src/chibi/`). **Unavailable** telemetry (not persisted by the current runtime) is explicitly marked as `UNAVAILABLE`—no timestamps or quotes are fabricated.

---

## 1. Executive Summary & Root Cause Attribution

| Lifecycle ID | Mint | Net PnL | Gross PnL | Fee Drag | Trigger Reason | Primary Loss Drivers |
|---|---|---:|---:|---:|---|---|
| **43** | `QKZVRmVfD4YhsumtPx8nvGjD3Wj5CEQLfEFmzojpump` | **-31.66%** | -29.67% | -1.99 pp | `HARD_STOP_LOSS (-23.9%)` | Monitoring latency (`15.2s` last gap) + AI `EXIT` suppressed (`46% < 65%`) + `-5.77 pp` trigger-to-fill quote deterioration |
| **45** | `AB7z2wm4Yg12vxnR2RJH478RjHpKNWBubPbvNy4HYWFf` | **-30.72%** | -28.72% | -2.00 pp | `HARD_STOP_LOSS (-28.2%)` | Severe entry price impact (`-14.38%`) on thin Raydium pool + `29.0s` / `15.4s` monitoring gaps |
| **48** | `7cCDK5WV2qgdNgSeVhVnJSFeyD4EwyTJdh2nsNhMpump` | **-17.93%** | -15.93% | -2.00 pp | `HARD_STOP_LOSS (-15.8%)` | Peak-chasing entry (`mc_from_peak=0.0%`) + `15.7s` final monitoring gap |
| **49** | `9jNEeuEN9Q1AEuZz5CZnvFz8ZBFr8t8gvhLHds2Fpump` | **-12.58%** | -10.58% | -2.00 pp | `HARD_STOP_LOSS (-10.6%)` | Peak-chasing entry (`mc_from_peak=0.0%`) + `15.5s` final monitoring gap |
| **51** | `93gE6KLJW7kyM7uGoaTBNVV2VZs9jKNzC7d8ojkopump` | **-11.84%** | -9.84% | -2.00 pp | `TRAILING_TP (-13.8% from peak)` | Severe entry price impact (`-8.95%`) + `15.1s` final monitoring gap (`-13.8%` vs `-6.0%` trail target) |

### Why Losses Exceeded 30% on ID 43 and ID 45
- **ID 43 (`QKZVRmVf...`, `-31.66%` net):** Three compounding failures:
  1. At `15:05:22.096Z` (`-9.07%` observed PnL), Gemini recommended `EXIT` at `45.87%` confidence, which `run_position_monitor_node` suppressed because `45.87% < AI_POSITION_MIN_EXIT_CONFIDENCE (65%)`.
  2. Immediately after, `route_after_monitor` ran a 10-candidate `scanner -> safety_gate -> alpha` batch (`15:05:26.774Z`), delaying the next `position_monitor` pass by **`15.2s`** (vs `5.0s` target).
  3. At `15:05:41.967Z`, `HARD_STOP_LOSS` triggered at **`-23.9%`** (`MAE = -23.92%`), and Jupiter's paper sell quote settled at **`-29.67%` gross** (`-31.66%` net after `0.002 SOL` round-trip fees)—a **`-5.77 pp` trigger-to-fill deterioration** (either intra-second dump or `jupiter_price_v3` spot valuation lagging executable sell liquidity).
- **ID 45 (`AB7z2wm4...`, `-30.72%` net):** Two compounding failures:
  1. **Unfavorable entry execution:** `BUY` executed on `raydium` via `metis` with `jupiter_price_impact_raw = -0.143795` (**`-14.38%`** immediate price impact), leaving `MFE = 0.0%` and `-2.81%` mark by `+6.6s`.
  2. **Monitoring latency:** Only one `POSITION_DECISION` ran (`15:32:34.193Z`), followed by two 10-candidate `ENTRY` batches (`21.5s` and `29.0s` gaps) and a `15.4s` gap to close (`15:33:40.077Z`). The `-10.0%` floor was breached unseen between `15:32:34Z` and `15:33:40Z`, triggering at **`-28.2%`** (`MAE = -28.19%`) and settling at `-28.72%` gross / `-30.72%` net.

### Primary Cause Assessment
1. **Monitoring Latency (Verified, Systemic):** Configured `MONITOR_POLL_SECONDS = 5.0s`, but actual inter-tick intervals during these holds were **`11.8s–35.9s`** (last-tick-to-close **`15.1s–15.7s`** on all five), causing every protective trigger to overshoot its threshold (`-10.6%` to `-28.2%` vs `-10.0%` SL; `-13.8%` vs `-6.0%` trail).
2. **Unfavorable Entry Selection & Price Impact (Verified):** All 5 entries were micro-caps (`$44.9k–$67.7k` MC, `$14.0k–$18.0k` liquidity, `6.0m–16.0m` pool age) with **unavailable OHLCV candles** (`unavailable_queued`, `unavailable_backoff`, or `insufficient_5m_1m_queued`). Four of five were bought at `mc_from_peak_pct = 0.0%` after `+28%` to `+194%` 5m pumps; ID 45 (`-14.38%`) and ID 51 (`-8.95%`) absorbed extreme entry price impact.
3. **Quote / Market Deterioration (Verified on ID 43):** `-5.77 pp` gap between trigger (`-23.9%`) and realized gross fill (`-29.67%`).
4. **Protective Exit Implementation Defects (Verified Partial Contributors):**
   - `EXIT_LOW_CONF` suppression at `65%` blocked an AI `EXIT` on ID 43 at `-9.07%` PnL.
   - `route_after_monitor` shares the sequential tick with `scanner/safety_gate/alpha`.
   - `execute_pending_order` does not log `jupiter_price_impact_raw`, `monitor_sol_value`, `price_source`, or quote timestamps on `SELL` actions.

---

## 2. Lifecycle Reconstructions (Identified by Lifecycle ID & Mint)

### Lifecycle ID 43 — `QKZVRmVfD4YhsumtPx8nvGjD3Wj5CEQLfEFmzojpump` (`-31.66%` net)
1. **Fresh Gemini Entry Assessment & Context:** `15:03:56.708Z` (`DE`) / `15:03:57.202Z` (`assessed_at`), `gemini-decision-1`, `BUY` conf `68.36%` (`N=2.42, M=4.29, V=0.42`, `leg2_score=88.26`). Context: `mc=$63,133`, `liq=$16,756.59` (`+62.27%` vs discovery), `vol_5m=$13,429.81`, `vol_1h=$70,045.28`, `5m=102B/76S (br=0.573)`, `price_chg_5m=+28.47%`, `1h=+109.0%`, `mc_from_peak=0.0%`, `mc_from_low=+305.66%`, `pool_age=960.4s`, `ohlcv_status=unavailable_queued`, `sampled_obs=30pts/708.2s` (latest age `3.3s`).
2. **Entry Quote, Fill & Structure:** `opened_at=15:04:07.121Z`, `BUY` action `15:04:07.459Z` (`0.1 SOL`, `94,565,583,814` atomic), `dex=pumpswap`, `router=metis`, `pool_route_status=UNCHECKED`, `jupiter_price_impact_raw=-0.00672` (`-0.67%`).
3. **Position Monitoring Observations:**
   - `15:04:13.792Z` (`+6.7s`): `POSITION_HOLD` (`conf=83.34%`, `pnl=-2.35%`)
   - `15:05:01.512Z` (`+54.4s`): `POSITION_HOLD` (`conf=79.77%`, `pnl=+1.37%`)
   - `15:05:22.096Z` (`+75.0s`): `POSITION_EXIT` suppressed as `EXIT_LOW_CONF (46% < 65%)` (`conf=45.87%`, `pnl=-9.07%`)
   - *(Deterministic ticks without AI `POSITION_DECISION` are not logged; `ENTRY` clusters occurred at `15:04:20.528Z`, `15:04:45.978Z`, `15:05:06.584Z`, `15:05:26.774Z`.)*
4. **MFE / MAE:** `MFE = +1.64%`, `MAE = -23.92%`.
5. **Effective Protection:** `HARD_STOP_LOSS_PCT = 10.0%`, `TRAIL_ARM_PCT = 12.0%`, `TRAIL_PULLBACK_PCT = 6.0%` (never tightened/armed).
6. **First Observed Threshold Breach:** `UNAVAILABLE` prior to exit (last observed PnL was `-9.07%` at `15:05:22.318Z`).
7. **Protective Exit Decision Timestamp:** `15:05:41.967Z` (`closed_trades.timestamp`), `HARD_STOP_LOSS (-23.9%)`.
8. **Exit Quote Request / Response Timestamps:** `UNAVAILABLE` (not persisted by `executor.py`).
9. **Final Execution & Net PnL:** `SELL` logged `15:05:42.481Z` (`+0.514s` write lag); `exit_sol=0.070335`, `pnl_sol=-0.031665`, **net `-31.66%`** (`-29.67%` gross).
10. **Freshness / Intervals / Errors / Latency:** Tick gaps `6.7s, 6.7s, 25.5s, 15.5s, 5.1s, 15.5s, 4.7s, 15.2s`. `ENTRY` `assessed_at - DE = +0.494s`; `BUY` followed `DE` by `10.41s`. Provider errors: `UNAVAILABLE`.

### Lifecycle ID 45 — `AB7z2wm4Yg12vxnR2RJH478RjHpKNWBubPbvNy4HYWFf` (`-30.72%` net)
1. **Fresh Gemini Entry Assessment & Context:** `15:32:17.002Z` (`DE`) / `15:32:17.461Z` (`assessed_at`), `gemini-decision-1`, `BUY` conf `65.32%` (`N=2.56, M=4.26, V=0.74`, `leg2_score=80.07`). Context: `mc=$52,974`, `liq=$16,979.14`, `vol_5m=$50,313.71`, `vol_1h=$62,348.83`, `5m=524B/379S (br=0.5803)`, `price_chg_5m=+194.0%`, `1h=+75.25%`, `mc_from_peak=-10.99%`, `pool_age=521.5s`, `ohlcv_status=unavailable_backoff`, `sampled_obs=6pts/215.8s` (latest age `11.5s`).
2. **Entry Quote, Fill & Structure:** `opened_at=15:32:27.571Z`, `BUY` action `15:32:27.920Z` (`0.1 SOL`, `149,823,574,444` atomic), `dex=raydium`, `router=metis`, `pool_route_status=UNCHECKED`, `jupiter_price_impact_raw=-0.143795` (**`-14.38%`**).
3. **Position Monitoring Observations:**
   - `15:32:34.193Z` (`+6.6s`): `POSITION_HOLD` (`conf=83.50%`, `pnl=-2.81%`)
   - *(Subsequent `ENTRY` clusters at `15:32:55.682Z` and `15:33:24.713Z`; no further `POSITION_DECISION` logged.)*
4. **MFE / MAE:** `MFE = 0.0%`, `MAE = -28.19%`.
5. **Effective Protection:** `HARD_STOP_LOSS_PCT = 10.0%` (never tightened).
6. **First Observed Threshold Breach:** `UNAVAILABLE` prior to exit.
7. **Protective Exit Decision Timestamp:** `15:33:40.077Z`, `HARD_STOP_LOSS (-28.2%)`.
8. **Exit Quote Request / Response Timestamps:** `UNAVAILABLE`.
9. **Final Execution & Net PnL:** `SELL` logged `15:33:40.606Z` (`+0.529s`); `exit_sol=0.071282`, `pnl_sol=-0.030718`, **net `-30.72%`** (`-28.72%` gross).
10. **Freshness / Intervals / Errors / Latency:** Tick gaps `6.6s, 21.5s, 29.0s, 15.4s`. `ENTRY` `assessed_at - DE = +0.459s`; `BUY` followed `DE` by `10.57s`. OHLCV in backoff (`unavailable_backoff`).

### Lifecycle ID 48 — `7cCDK5WV2qgdNgSeVhVnJSFeyD4EwyTJdh2nsNhMpump` (`-17.93%` net)
1. **Fresh Gemini Entry Assessment & Context:** `15:46:23.867Z` (`DE`) / `15:46:24.315Z` (`assessed_at`), `gemini-decision-1`, `BUY` conf `65.66%` (`N=2.50, M=4.20, V=0.72`, `leg2_score=88.64`). Context: `mc=$50,734`, `liq=$15,040.95`, `vol_5m=$20,517.09`, `vol_1h=$26,450.61`, `5m=565B/362S (br=0.6095)`, `price_chg_5m=+47.46%`, `1h=+74.24%`, `mc_from_peak=0.0%`, `pool_age=583.7s`, `ohlcv_status=insufficient_5m_1m_queued`, `sampled_obs=16pts/538.0s` (latest age `18.1s`).
2. **Entry Quote, Fill & Structure:** `opened_at=15:46:33.962Z`, `BUY` action `15:46:34.306Z` (`0.1 SOL`, `150,810,935,731` atomic), `dex=pumpswap`, `router=okx`, `pool_route_status=UNCHECKED`, `jupiter_price_impact_raw=-0.018354` (`-1.84%`).
3. **Position Monitoring Observations:**
   - `15:46:40.527Z` (`+6.6s`): `POSITION_HOLD` (`conf=87.01%`, `pnl=-1.14%`)
   - `15:47:47.548Z` (`+73.6s`): `POSITION_HOLD` (`conf=76.14%`, `pnl=-7.16%`)
   - `15:48:23.242Z` (`+109.3s`): `POSITION_HOLD` (`conf=81.68%`, `pnl=-2.74%`)
4. **MFE / MAE:** `MFE = +0.47%`, `MAE = -15.76%`.
5. **Effective Protection:** `HARD_STOP_LOSS_PCT = 10.0%` (never tightened).
6. **First Observed Threshold Breach:** `UNAVAILABLE` prior to exit.
7. **Protective Exit Decision Timestamp:** `15:48:56.367Z`, `HARD_STOP_LOSS (-15.8%)`.
8. **Exit Quote Request / Response Timestamps:** `UNAVAILABLE`.
9. **Final Execution & Net PnL:** `SELL` logged `15:48:56.888Z` (`+0.521s`); `exit_sol=0.084075`, `pnl_sol=-0.017925`, **net `-17.93%`** (`-15.93%` gross).
10. **Freshness / Intervals / Errors / Latency:** Tick gaps `6.6s, 20.5s, 30.8s, 15.6s, 19.0s, 16.7s, 17.4s, 15.7s`. `ENTRY` `assessed_at - DE = +0.448s`; `BUY` followed `DE` by `10.10s`.

### Lifecycle ID 49 — `9jNEeuEN9Q1AEuZz5CZnvFz8ZBFr8t8gvhLHds2Fpump` (`-12.58%` net)
1. **Fresh Gemini Entry Assessment & Context:** `15:48:06.582Z` (`DE`) / `15:48:07.065Z` (`assessed_at`), `gemini-decision-1`, `BUY` conf `66.99%` (`N=1.63, M=4.43, V=0.78`, `leg2_score=69.35`). Context: `mc=$67,722`, `liq=$18,013.92`, `vol_5m=$43,094.67`, `vol_1h=$72,827.19`, `5m=733B/631S (br=0.5374)`, `price_chg_5m=+70.95%`, `1h=+133.0%`, `mc_from_peak=0.0%`, `pool_age=359.0s`, `ohlcv_status=unavailable_backoff`, `sampled_obs=8pts/265.7s` (latest age `18.5s`).
2. **Entry Quote, Fill & Structure:** `opened_at=15:48:16.599Z`, `BUY` action `15:48:16.950Z` (`0.1 SOL`, `109,210,785,726` atomic), `dex=pumpswap`, `router=metis`, `pool_route_status=UNCHECKED`, `jupiter_price_impact_raw=-0.007747` (`-0.77%`).
3. **Position Monitoring Observations:**
   - `15:48:23.242Z` (`+6.6s`): `POSITION_HOLD` (`conf=80.65%`, `pnl=-0.19%`)
   - `15:49:02.632Z` (`+46.0s`): `POSITION_HOLD` (`conf=72.34%`, `pnl=-3.90%`)
4. **MFE / MAE:** `MFE = 0.0%`, `MAE = -10.58%`.
5. **Effective Protection:** `HARD_STOP_LOSS_PCT = 10.0%` (never tightened).
6. **First Observed Threshold Breach:** `UNAVAILABLE` prior to exit.
7. **Protective Exit Decision Timestamp:** `15:49:35.948Z`, `HARD_STOP_LOSS (-10.6%)`.
8. **Exit Quote Request / Response Timestamps:** `UNAVAILABLE`.
9. **Final Execution & Net PnL:** `SELL` logged `15:49:36.663Z` (`+0.715s`); `exit_sol=0.089423`, `pnl_sol=-0.012577`, **net `-12.58%`** (`-10.58%` gross).
10. **Freshness / Intervals / Errors / Latency:** Tick gaps `6.6s, 17.4s, 22.0s, 17.8s, 15.5s`. `ENTRY` `assessed_at - DE = +0.483s`; `BUY` followed `DE` by `10.02s`. OHLCV in backoff.

### Lifecycle ID 51 — `93gE6KLJW7kyM7uGoaTBNVV2VZs9jKNzC7d8ojkopump` (`-11.84%` net)
1. **Fresh Gemini Entry Assessment & Context:** `15:55:30.512Z` (`DE`) / `15:55:30.929Z` (`assessed_at`), `gemini-decision-1`, `BUY` conf `69.33%` (`N=2.46, M=4.41, V=0.65`, `leg2_score=96.03`). Context: `mc=$44,862`, `liq=$13,958.92`, `vol_5m=$24,812.92`, `vol_1h=$82,298.15`, `5m=699B/441S (br=0.6132)`, `price_chg_5m=+34.51%`, `1h=+48.25%`, `mc_from_peak=0.0%`, `pool_age=417.7s`, `ohlcv_status=unavailable_backoff`, `sampled_obs=10pts/296.9s` (latest age `3.8s`).
2. **Entry Quote, Fill & Structure:** `opened_at=15:55:34.018Z`, `BUY` action `15:55:34.363Z` (`0.1 SOL`, `133,658,479,768` atomic), `dex=pumpswap`, `router=metis`, `pool_route_status=UNCHECKED`, `jupiter_price_impact_raw=-0.089484` (**`-8.95%`**).
3. **Position Monitoring Observations:**
   - `15:55:40.649Z` (`+6.6s`): `POSITION_HOLD` (`conf=59.50%`, `pnl=+9.17%`)
   - `15:56:45.067Z` (`+71.0s`): `POSITION_PROTECT` (`conf=46.97%`, `pnl=+8.72%`, `PROTECT_TIGHTENED (SL=-5%, TRAIL=ON)`)
4. **MFE / MAE:** `MFE = +11.0%`, `MAE = -4.28%`.
5. **Effective Protection:** Tightened at `15:56:45.067Z` to **`SL = -5.0%`** and **`trail_armed = True`** (`TRAIL_PULLBACK_PCT = 6.0%`, since `partial_tp_taken = False`).
6. **First Observed Threshold Breach:** `UNAVAILABLE` prior to exit (`+8.72%` at `15:56:45Z`).
7. **Protective Exit Decision Timestamp:** `15:57:12.042Z`, `TRAILING_TP (-13.8% from peak)` (Priority 3; `-13.8%` from `+11.0%` MFE corresponds to `-9.84%` gross PnL, which also breached the tightened `-5.0%` SL).
8. **Exit Quote Request / Response Timestamps:** `UNAVAILABLE`.
9. **Final Execution & Net PnL:** `SELL` logged `15:57:12.720Z` (`+0.679s`); `exit_sol=0.090164`, `pnl_sol=-0.011836`, **net `-11.84%`** (`-9.84%` gross).
10. **Freshness / Intervals / Errors / Latency:** Tick gaps `6.6s, 13.7s, 35.9s, 14.9s, 11.8s, 15.1s`. `ENTRY` `assessed_at - DE = +0.417s`; `BUY` followed `DE` by `3.51s`. OHLCV in backoff.

---

## 3. Codepath Verification: What Delays Open-Position Monitoring?

- **Autonomous Scanning, Safety Requests & Gemini Inference (YES — Direct Sequential Blocking):**
  In `backend/src/chibi/engine/graph.py` (`route_after_monitor`, lines 212–221), when `position_monitor` does not emit a `pending_order` and `chart_open < MAX_CHART_POSITIONS` (`3`), the graph routes directly into `scanner -> safety_gate -> alpha` **within the same `compiled.ainvoke(initial_state)` tick** before `main.py` sleeps `MONITOR_POLL_SECONDS` (`5.0s`). Thus, every `10`-candidate scan + Jupiter Shield safety batch + Gemini inference batch directly delays the next `position_monitor` tick by `12s–36s`.
- **GeckoTerminal Background Enrichment (NO direct loop blocking; indirect backoff only):**
  `run_gecko_enrichment_worker` runs in a separate `asyncio.Task` (`chibi-gecko-enrichment-worker` in `backend/src/chibi/main.py`, lines 237–244), so it does not block `run_autonomous_loop`. However, shared GeckoTerminal rate-limit backoff caused `ohlcv_status=unavailable_backoff` on IDs 45, 49, and 51.

---

## 4. Why `reports/research/provider_health.csv` Contains No Observations

Verified in code:
- `ResearchDatabase.record_provider_health()` (`backend/src/chibi/storage/research_db.py`, lines 501–519) extracts `geckoterminal_health`, `gemini_health`, `jupiter_health`, `helius_health`, or `provider_health` from the `/api/telemetry` JSON payload.
- `GET /api/telemetry` (`backend/src/chibi/api/telemetry.py`, line 87) **does not emit any of those keys**, so `provider_health_observations` has `0` rows and `reports/research/provider_health.csv` exports only its header.
