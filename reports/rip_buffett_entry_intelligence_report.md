# CHIBI Autonomous Entry Intelligence Investigation (`R.I.P-Buffett` Case Study)

**Scope**: Read-only forensic investigation using live telemetry (`/api/telemetry`, `/api/export/*.csv`) and cumulative archives (`reports/telemetry_archive/`). No code, configuration, database state, balances, positions, or running services were modified.

---

## 1. Case Study: `R.I.P-Buffett` (`9dAgTkaZueD6FvNebDPSJEzG3dUSLcYLoKUgPKJVpump`)

### Pre-Entry Timeline (`2026-12-02T02:53:46Z` – `03:04:41Z`)
- **`02:53:46.11Z` (`OBSERVATION_FILTER`)**: Admitted (`OBSERVATION_ELIGIBLE`) at MC `$32,371`, Liquidity `$11,565.74`, 1h Vol `$411.73`.
- **`02:54:02.34Z` (Fresh Gemini `ENTRY` #1)**: `gemini-decision-1` (`from_narrative_cache=False`) returned **`WATCH` (53.6% confidence)**, `narrative_strength=2.56`, `momentum_quality=2.19`, `is_copycat_vamp=0.46 (CLEAR)`. Blocked by `SOAKING (29/30s)` (plus `AI_ACTION_WATCH`, `LOW_CONFIDENCE`).
- **`02:54:55.58Z` – `03:03:02.94Z` (9 Cached `ENTRY` Evaluations)**: Using cached `narrative_strength=2.56` and `vamp=0.46`, `compute_live_momentum_and_action()` locally recomputed `momentum_quality` (`2.76` -> `3.07`) and emitted **9 consecutive cached `BUY` recommendations (`76%–78%` confidence)**.
- **Exact Reason CHIBI Did Not Enter**: Every one of those 9 cached `BUY` evaluations failed the **mandatory `MIN_LIQUIDITY_USD` (`$25,000`) gate** (`$11,520`–`$13,917` observed). Because `LOW_LIQUIDITY` failed *before* fresh verification, `R.I.P-Buffett` **never triggered a `force_refresh=True` fresh Gemini verification** (it did **not** experience a cached-BUY-to-WATCH/REJECT transition).

### Pre-Entry Evidence vs. Subsequent Performance
- **Pre-Entry Progression (`02:53:46Z` -> `03:03:29Z`)**: MC rose `+30.9%` (`$32,371` -> `$42,376`), liquidity rose `$11,566` -> `$13,413` (`$15,151.22` at manual BUY at `03:04:41Z`), and 1h volume accelerated `13.5x` (`$411.73` -> `$5,560.70`).
- **Operator Manual Entry (`03:04:40.13Z`)**: `0.10 SOL` (`MANUAL_MARKET`) at `$0.00005287` (`liq=$15,151.22`, still below `$25,000`).
- **Subsequent Position Performance**: Appreciated **+82.58%** (`$0.00005287` -> `$0.00009733`, peak `0.091289 SOL` on `0.05 SOL` remaining basis, `MAE=0.0%`).

### Position Management Attribution
- **Deterministic Protection (`chart_exits.py` / `monitor.py`)**:
  - `03:15:50.02Z`: `PARTIAL_SELL` (`PARTIAL_TP_50PCT (+24.5%)`, realizing `+0.011282 SOL`).
  - Armed **breakeven** (`breakeven_armed=True`, `stop_loss_price_usd=$0.00005287`) and **trailing protection** (`trail_armed=True`, `effective_hard_stop_pct=0.05`).
- **Fresh Gemini `POSITION` Assessments (`21` total, `03:05:24Z` – `03:29:25Z`)**:
  - **16 `HOLD`** assessments (`46%–62%` confidence, including `55.5%` at `+82.6%` PnL).
  - **5 `PROTECT`** assessments (`45%–56%` confidence, tightening SL to `-5%` and enabling trail).

---

## 2. Entry Telemetry Counts

| Metric | Post-`2d17bef` (`n=180`, `03:15Z–03:30Z`) | Full `decisions.csv` Window (`n=1,053`, `01:50Z–03:30Z`) |
| --- | ---: | ---: |
| Fresh Gemini `BUY` recommendations | **2** (`43%`, `47%` conf) | **18** (`17` < 65%, `1` at `72%` while `SOAKING`) |
| Cached / locally calculated `BUY` (logged pre-refresh) | **8** | **104** (+ **137** overwritten by `FRESH_RECHECK`) |
| Deterministic fallback `BUY` | **0** | **0** |
| `BUY` recommendations meeting `>= 65%` confidence | **8** (all cached) | **105** (`104` cached + `1` fresh `BUFFET` at `72%`) |
| Fresh verification attempts (`FRESH_RECHECK:*`) | **22** | **137** |
| Fresh verification `BUY -> WATCH` transitions | **15** | **92** |
| Fresh verification `BUY -> REJECT` transitions | **7** | **38** |
| Successful fresh verification approvals | **0** | **0** |
| Mandatory eligibility failures (in `decisions_log`) | **166** (+14 `EVICTED:LOW_SCORE`) | `N/A` (pre-`2d17bef` lacked `blocking_reasons`) |
| Approved orders (`approved=True`) | **0** | **0** |
| Autonomous executions (`BUY`) | **0** | **0** |
| Manual executions (`MANUAL_MARKET`) | **0** (in `03:15Z–03:30Z`) | **5** (`R.I.P-Buffett`, `CatBoy`, `WEIRDCORE` x2, `Warren`) |

---

## 3. Funnel Accuracy & Principal Bottleneck

- **Dashboard `0` Approvals Is Factually Accurate**: Verified both against `decisions.csv` (`0` rows with `approved=True`), `discovery_telemetry` (`0` `ALPHA_DECISION_1 APPROVED`), `action_log` (`0` autonomous `BUY`s), and an `:memory:` DuckDB check confirming `json_extract_string('{"approved": true}', '$.approved') == 'true'`.
- **Principal Autonomous Entry Bottleneck — Model Calibration & Cache/Fresh-Gemini Mismatch (Two-Part)**:
  1. **Cached vs. Fresh Gemini Divergence**: `compute_live_momentum_and_action()` in `gemini_decisions.py` deterministically outputs `BUY` at `73%–95%` confidence whenever `narrative >= 2.0` and `momentum >= 2.5`. In contrast, live `gemini-decision-1` rejected or downgraded **100% (137/137)** of fresh re-checks (`92 WATCH`, `38 REJECT`, `7 BUY` at `42%–52%` confidence).
  2. **Fresh Gemini `BUY` Confidence Calibration**: Across `1,053` `ENTRY` evaluations, fresh `gemini-decision-1` emitted `BUY` only `18` times (`1.7%`), and **17 of 18** were at `42%–58%` confidence (below the `65%` floor). The sole `>= 65%` fresh `BUY` (`BUFFET`, `72%`) occurred at `21s/30s` soak.
  3. **Secondary Observation-vs-Execution Liquidity Gap (Case-Specific)**: Early-stage runners like `R.I.P-Buffett` (`$11.5K–$15.1K` liquidity) are admitted for observation (`>= $5K`) but cannot pass the `$25K` mandatory `MIN_LIQUIDITY_USD` execution gate.

---

## 4. Artifacts Generated
- Transition history CSV: `reports/entry_assessment_transitions.csv` (`1,053` rows)
- Investigation report: `reports/rip_buffett_entry_intelligence_report.md`
