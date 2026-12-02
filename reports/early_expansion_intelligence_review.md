# Early-Expansion Intelligence Review — Technical & Quantitative Opinion

**Scope:** Read-only research review of CHIBI's autonomous entry pipeline, `research/telemetry.duckdb`, `reports/telemetry_archive/`, and prior audits. No application code, configuration, prompts, balances, positions, or running services were modified.

**Evidence Classification:**
- **Verified:** Directly observed in source code (commit `8507ec5` / `c8df8b7`) or exact timestamped rows in `telemetry.duckdb` / `chibi_discovery_telemetry.csv`.
- **Statistical association:** Observed in `n=21` autonomous trades, `n=2,004` forward-tracked assessments, or `n=16` cohort triggers; **not** proof of causation.
- **Hypothesis:** Proposed mechanism or expected effect requiring prospective paper testing.
- **Missing information:** Data not captured by the current runtime.

---

## Executive Summary

Your core diagnosis is **supported by the code and telemetry, with one critical caveat**.

1. **CHIBI's pipeline systematically favors already-established/spiking momentum over emerging expansion.** This is not just a Gemini prompt issue; it is built into `compute_candidate_rank_score()`, `select_fair_autonomous_batch()` (7 of 10 slots go to highest `rank_score`), the 15-minute `STALE_WATCH` eviction, and the single-snapshot prompt compression in `evaluate_autonomous_batch()`.
2. **However, "entering earlier" alone is not a magic win-rate fix.** Testing a `R.I.P-Buffett`-like early-expansion rule (`v1h < $2K` growing to `>= $4K` and `MC +15%` within 15m) across `telemetry.duckdb` yielded `9` forward-tracked triggers: **33% (3/9) became clean `+25%+` runners**, and **33% (3/9) suffered `-15%+` drawdowns** (median 20m max upside `+10.9%`, max drawdown `-4.5%`). Early-stage Solana micro-caps have a high base failure rate.
3. **Where early-expansion intelligence *can* create a real edge is entry asymmetry and execution cost, not just raw win rate:** entering at `$35K–$50K` MC with `<1.5%` price impact before a `+40%` 5m candle vs. entering at the top of a `+38.6%` 5m candle with `-2.5%` to `-14.4%` impact (where `>1.5%` impact trades won `17%` vs `56%` for `<=1.5%` impact).
4. **Architecture recommendation:** Do **not** replace Gemini Decision 1, and do **not** add numerous mandatory hard gates. Instead, add a **lightweight deterministic market-state tracker** (multi-point progression, pullback/higher-low structure, volume trajectory, and estimated execution impact) that feeds **structured temporal state** into Decision 1, while shifting `rank_score` away from saturating on 5m spikes.

---

## 1. Pre-Entry Reconstruction: `R.I.P-Buffett` vs. Autonomous Winners & Losers

### `R.I.P-Buffett` (`9dAgTkaZueD6FvNebDPSJEzG3dUSLcYLoKUgPKJVpump`) — Verified Timeline
All 11 pre-entry observations come from `discovery_events` (`OBSERVATION_FILTER` / `ALPHA_DECISION_1`) and `chibi_decisions.csv`:

| UTC Time | Stage / Event | MC ($) | Liq ($) | 1h Vol ($) | Vol/Liq | Pool Age | Notes |
|---|---|---:|---:|---:|---:|---:|---|
| `02:53:46` | `OBSERVATION_FILTER` | 32,371 | 11,566 | 412 | 0.04 | 45s | Admitted (`rank_score=83.51`) |
| `02:54:02` | Fresh Gemini `ENTRY` | 32,371 | 11,566 | 412 | 0.04 | 45s | `WATCH` 53.6% (`N=2.56, M=2.19`), `SOAKING (29/30s)` |
| `02:54:56` | Cached `DECISION_1` #1 | 34,498 | 11,981 | 570 | 0.05 | 117s | Cached `BUY` 77%, blocked `LOW_LIQUIDITY (<$25K)` |
| `02:57:33` | Cached `DECISION_1` #3 | 32,128 | 11,520 | 1,311 | 0.11 | 214s | **Pullback to `-6.9%` off local high**, vol still rising |
| `03:00:16` | Cached `DECISION_1` #6 | 39,625 | 12,921 | 2,562 | 0.20 | 391s | Higher high; `v1h` 6.2x discovery |
| `03:00:44` | Cached `DECISION_1` #7 | 37,195 | 12,481 | 3,182 | 0.25 | 465s | **Second pullback (`-6.1%`)** while volume kept accelerating |
| `03:01:55` | Cached `DECISION_1` #8 | 45,352 | 13,917 | 4,132 | 0.30 | 494s | Breakout to new high |
| `03:03:29` | Cached `DECISION_1` #9 | 42,376 | 13,413 | 5,561 | 0.41 | 573s | **Third pullback (`-6.6%`)**, `v1h` 13.5x discovery |
| `03:04:41` | `MANUAL_MARKET_BUY` | *(entry)* | 15,151 | — | — | ~645s | Operator 0.10 SOL (`-1.10%` impact). Realized **+61.44%** over 29m. |

*Post-entry note:* `R.I.P-Buffett` later reached `$704,372` MC (`$122,786` 1h vol). Even during its ascent (`03:36Z–04:44Z`, MC `$119K–$646K`), 5 subsequent fresh `gemini_live` calls still rated it `REJECT` (48–51%) or `WATCH` (44–58%).

### Comparison Against Autonomous Winners & Losers (Verified from `telemetry.duckdb`)

| Token (Trade ID) | Outcome | Pre-Entry Tracked | MC Progression | Pullbacks >=4% | 1h Vol Progression | Entry Impact |
|---|---|---:|---|---:|---|---:|
| `R.I.P-Buffett` (#11, Manual) | **+61.4%** | 10.9m (11 obs) | `$32.4K -> $42.4K` (+31%) | **3** (max `-8.8%`) | `$412 -> $5.6K` (13.5x) | `-1.10%` |
| `RIP.BUFFETT` (#13, Auto) | **-10.5%** | 7.2m (9 obs) | `$34.9K -> $41.6K` (+19%) | **0** (max `-1.7%`) | `$939 -> $5.3K` (5.6x) | `-1.69%` |
| `Blueberry` (#41, Auto) | **+14.4%** | 11.5m (24 obs) | `$26.5K -> $52.3K` (+98%) | **3** (max `-21.2%`) | `$745 -> $71.6K` (96.1x) | `-0.43%` |
| `4M` (#43, Auto) | **-31.7%** | 14.6m (30 obs) | `$26.5K -> $63.1K` (+138%) | **4** (max `-41.2%`) | `$8.3K -> $70.0K` (8.5x) | `-0.67%` |
| `Social` (#30, Auto) | **+45.6%** | 4.4m (7 obs) | `$29.7K -> $47.7K` (+61%) | 1 (max `-10.8%`) | `$12.3K -> $35.0K` (2.8x) | `-1.54%` |
| `AICOIN` (#45, Auto) | **-30.7%** | 3.9m (7 obs) | `$30.1K -> $53.0K` (+76%) | 1 (max `-28.6%`) | `$18.7K -> $62.3K` (3.3x) | **`-14.38%`** |
| `HEYCLAUDIA` (#55, Auto) | **-14.4%** | 5.9m (12 obs) | `$41.1K -> $49.3K` (+20%) | 1 (max `-10.3%`) | `$5.2K -> $82.0K` (15.8x) | **`-4.48%`** |
| `croccat` (#57, Auto) | **-99.1%** | 5.7m (11 obs) | `$36.2K -> $46.0K` (+27%) | 2 (max `-9.7%`) | `$14.5K -> $56.8K` (3.9x) | `-1.71%` |

---

## 2. Measurable Evidence of Early Expansion Before `R.I.P-Buffett`

**Yes — measurable early-expansion evidence existed in the raw `discovery_events` stream, even though CHIBI did not synthesize it into a state representation:**
1. **Continuous volume expansion through pullbacks:** `vol_1h_usd` grew monotonically across 10 consecutive observations (`$412 -> $5,561`, `13.5x`), including *during* the `-6.9%` (`02:57:33Z`) and `-6.1%` (`03:00:44Z`) price pullbacks.
2. **Constructive higher-low structure:** MC formed rising lows (`$32.1K -> $37.2K -> $42.4K`) and rising highs (`$35.2K -> $39.6K -> $45.4K`) over 10 minutes rather than a single vertical spike.
3. **Organic liquidity growth (caveat):** Liquidity rose `+16.0%` (`$11,566 -> $13,413`, and `$15,151` at manual fill). **Quantitative caveat:** Across `141` tracked young pools in `telemetry.duckdb`, the log-log slope of `ln(liq)` vs `ln(mc)` has median `0.559` (IQR `0.526–0.594`, `91%` within `0.35–0.65`). In constant-product AMMs (PumpSwap/Raydium), pool USD liquidity automatically scales roughly as $\sqrt{\text{MC}}$ when token price rises against SOL. Thus, `+16%` liquidity on `+31%` MC is **mostly mechanical AMM price appreciation** ($\sqrt{1.31} \approx 1.145$), not independent LP addition. True LP inflows show up only as *excess* liquidity growth above $\sqrt{\text{MC}/\text{MC}_0} - 1$.

**Missing pre-entry information for `R.I.P-Buffett`:** At `02:54–03:04Z`, CHIBI did not yet persist `supplied_context_json` for cached evaluations, nor individual 5m buy/sell counts or OHLCV bars in `discovery_events`.

---

## 3. Does CHIBI's Current Pipeline Favor Established Momentum Over Emerging Momentum?

**Yes — verified across four stages of the codebase:**

1. **Discovery ranking (`compute_candidate_rank_score`, `scanner.py:34–81`):**
   - `mom_5m = min(20.0, price_change_5m_pct * 0.8)` rewards 5m gains linearly up to `+25%` and saturates there with **zero penalty for `+50%` to `+200%` overextension**.
   - `accel_pts = min(30.0, vol_accel * 10.0)` gives maximum points (`30/100`) to sudden `>=3.0x` 5m-vs-1h spikes.
   - `prev_mc_usd` gives a `+6.0` bonus simply for `mc > prev_mc * 1.05` (no distinction between early breakout vs. blow-off top).
2. **Batch scheduling (`select_fair_autonomous_batch`, `alpha.py:261–299`):**
   - `AI_CANDIDATE_BATCH_SIZE=10`, `GEMINI_AUTONOMOUS_FAIR_SHARE_SLOTS=3`. Seven of ten Decision 1 slots go to the highest `rank_score` (spiking tokens). Note also that `select_fair_autonomous_batch` sorts by `leg2_breakdown.rank_score` (the raw `scanner.py` score), *not* `leg2_score` (which actually penalizes `5m > 25%`).
3. **Watchlist eviction (`STALE_WATCH`, `scanner.py:173–176`):**
   - Tokens are evicted and put on cooldown after **15 minutes** (25m only if `liq >= $40K`, `vamp < 0.65`, `dist_1h_high <= 0.05`). Emerging `$10K–$25K` liquidity tokens that take 15–30 minutes to form a base are evicted before expansion completes.
4. **Decision 1 context compression (`evaluate_autonomous_batch`, `gemini_decisions.py:675–823`):**
   - Sends a single-line snapshot (`mc`, `liq`, `vol_5m`, `vol_1h`, `accel`, `vol/liq`, `5m_flow`, `price_chg 5m/1h`).
   - `sampled_observations` computes `sampled_vol_1h_change_pct` and `sampled_price_change_pct`, **but omits both from the prompt line** (only `mc=` and `liq=` are printed, L807–808).
   - Because OHLCV was unavailable on `21/21` autonomous entries, Decision 1 had **no** RSI, distance from 1h high, or candle structure, and judged momentum from raw 5m/1h snapshot changes where `+30%` to `+70%` spikes look "strong" under `MOMENTUM_RUBRIC`.

### Empirical Base Rates (`telemetry.duckdb`, `n=2,004` forward-tracked eligible `gemini_live` assessments)
Linking `ai_assessments` to `+10m..+13m` forward `discovery_events` MC (`liq >= $10K`, `MC $10K–$10M`):

| Cohort (`p5m` at assessment) | Assessments | With +10–13m Obs | Median Fwd | Mean Fwd | `>= +20%` Rate | `<= -15%` Rate |
|---|---:|---:|---:|---:|---:|---:|
| `< 0%` | 903 | 300 | 0.0% | -2.2% | 8.0% | 15.7% |
| `0% – 10%` | 4,254 | 1,052 | +0.1% | +0.4% | 3.2% | 4.4% |
| `10% – 25%` | 1,399 | 350 | -1.0% | -0.6% | 9.1% | 14.6% |
| `25% – 50%` | 554 | 178 | -3.5% | +5.1% | 16.9% | 29.8% |
| **`>= 50%`** | **355** | **124** | **-18.1%** | **-5.3%** | 18.5% | **52.4%** |

*Statistical association:* Once `p5m >= 50%`, **52.4%** of tokens dump `>= 15%` within 10–13 minutes (and `60.5%` when own-sampled 5m MC gain `>= 30%`). Meanwhile, `pool_age 5–10m` had the strongest `+20%` rate (`33.3%`, mean `+22.1%`), whereas `<5m` had `-42.2%` median forward return (`54.7%` dump rate).

---

## 4. Critique of Decision 1's Current Questions & Context

1. **`narrative_strength` (0–5) & `is_copycat_vamp` are blind:** Decision 1 sees only `name` and `symbol` (no socials, description, or comparison tokens). They add noise/tokens without real signal.
2. **Qualitative `BUY` criteria encourage late-momentum interpretation:** `"constructive buyer flow, active participation, and favorable risk/reward"` without exhaustion, pullback, or execution-cost context causes the model to score already-pumped `+30–70%` tokens highest.
3. **Missing decision dimensions for early expansion:** Decision 1 is not asked to distinguish **(a) emerging base/expansion** vs. **(b) extended parabolic climax**, nor is it given **estimated entry price impact** (`0.1 SOL` vs. pool depth) or **risk-reward headroom**.
4. **Confidence calibration is unvalidated:** Only `131/521` ENTRY `BUY`s (and `21` fresh `gemini_live` in the autonomous window) reached `>= 0.65`, and across `0.65–0.76` higher confidence did **not** improve win rate.

---

## 5. Continuous Market-State Representation & Data Gaps (Questions 5 & 6)

Maintaining a continuous per-`(mint, pair_address)` market-state summary across tracking ticks is **feasible with zero new providers** and directly fixes the "static snapshot" problem:

| Category | Status in Codebase |
|---|---|
| **Already collected, NOT sent to Decision 1** | `sampled_vol_1h_change_pct`, `sampled_price_change_pct` (`market_snapshots.py`); full sample series (to count pullbacks, higher-lows, time-since-local-high, and volume-slope during pullbacks); `jup_organic_score` / `jup_meta` (`scanner.py:510`); Jupiter Shield / RugCheck summary details; `rank_score`. |
| **Derivable from existing providers (zero new APIs)** | Excess liquidity growth above mechanical $\sqrt{\text{MC}/\text{MC}_0}$ AMM scaling; transaction velocity (`txns_5m / 5`); average trade size (`vol_5m / txns_5m`); estimated `0.1 SOL` price impact proxy ($\approx \text{order\_usd} / \text{liq\_usd}$) before calling Jupiter quote; `ohlcv` indicators if GeckoTerminal's 8/60s budget is reserved strictly for top un-cached `to_assess` candidates. |
| **Genuinely requires external data** | Sub-minute/1m candles for brand-new `<10m` pools under heavy load; individual swap sizes & distinct maker wallet counts (detecting wash volume vs. broad participation); top-holder concentration & dev/creator wallet sells. |

---

## 6. Evaluation of Birdeye (Question 7)

**Where Birdeye would materially help:**
1. **Distinct maker wallets & individual swap stream:** DexScreener gives aggregate `buys_5m/sells_5m`, which cannot tell 100 organic buyers apart from 2 bots wash-trading. Wallet-level participation is one of the strongest real-world differentiators between sustainable early expansion and fake volume.
2. **Reliable 1m/15s OHLCV:** Eliminates the `21/21` `ohlcv_status=unavailable_*` blind spot caused by GeckoTerminal's `8 req / 60s` ceiling.
3. **Holder / creator telemetry:** Helps catch `croccat`-style (`-99.1%`) fast liquidity/supply rugs that pass initial RugCheck/Shield.

**Where Birdeye is NOT a silver bullet (and risks):**
- Feeding higher-resolution Birdeye data into a pipeline that still ranks by 5m spikes and ignores price impact will only make bad entries faster.
- Cost, rate-limits, and latency: Birdeye should **never** be polled synchronously for 50 watchlist tokens or inside the `position_monitor` loop; if adopted, it should be gated to **tracked/admitted candidates** as async enrichment.

---

## 7. Should Gemini Decision 1 Remain Primary Authority? (Question 8)

**Yes — keep Gemini Decision 1 as primary discretionary authority, paired with a lightweight deterministic market-state layer (hybrid).**
- **Why not pure deterministic rules?** Micro-cap expansion has non-linear interactions (e.g., `+25%` MC on `10x` rising volume with 2 pullbacks is healthy; `+25%` MC on falling volume and 10 sells is exhaustion). Rigid thresholds either over-filter (`0` trades) or get gamed.
- **Why not raw Gemini alone?** As shown in Section 3, raw snapshot compression + missing OHLCV leaves Gemini blind to *trajectory* and *execution cost*.
- **Role split:** The deterministic layer should **not** add hard entry vetoes; it should compute a structured **Market-State Summary** (e.g., `phase=BASE|EARLY_EXPANSION|EXTENDED|EXHAUSTED`, `pullbacks_count`, `vol_expansion_ratio`, `excess_liq_pct`, `est_impact_pct`, `sampled_p5m/v1h_slopes`) and pass it to Decision 1 so Gemini can exercise informed discretion.

---

## 8. Challenging Assumptions (Question 10)

1. **Hindsight bias check on `R.I.P-Buffett`:** Looking at `RIP.BUFFETT` (#13, `-10.5%`), `4M` (#43, `-31.7%`), and `croccat` (#57, `-99.1%`), several losing trades looked *remarkably similar* on aggregate stats (`$35K–$45K` MC, `$13K–$17K` liq, `5x–16x` volume expansion). `R.I.P-Buffett` did have 3 clean pullbacks with rising volume (`RIP.BUFFETT` had 0 pullbacks), which is a plausible structural differentiator — **but** `4M` also had 4 pullbacks and lost `-31.7%`.
2. **Cohort test of the `R.I.P-Buffett` pattern (`n=16` triggers, `n=9` with post-trigger telemetry):**
   - Trigger: first seen with `v1h < $2K` & `MC $20K–$60K`, then within 15m reaching `v1h >= $4K`, `MC >= 1.15x`, `liq >= $10K`.
   - Outcome over next 20m: **33% (3/9) clean `+25%+` runners**, **33% (3/9) `-15%+` losers** (median max up `+10.9%`, max down `-4.5%`).
   - **Takeaway:** Early-expansion detection improves *where on the curve you enter* (avoiding `-14%` impact and `+50%` spike tops), **not** by magically eliminating micro-cap failure rates.
3. **Disagreement with an "early-expansion-only" thesis:** Notice that `Social` (`+45.6%`) and `MI` (`+32.3%`) were entered on `+43%` and `+59%` 5m moves and still won big. Meanwhile, **entry price impact `> 1.5%`** separated winners from losers more cleanly than any other single variable (`17%` win / `-0.203 SOL` for `>1.5%` impact vs. `56%` win / `-0.021 SOL` for `<=1.5%` impact). Fixing **execution cost & overextension awareness** is at least as important as shifting discovery earlier.

---

## 9. How to Measure Improvement Without Buying Noise (Question 9)

Track these cohort metrics in `research/telemetry.duckdb` over **>= 100 autonomous trades** (fixed config):
1. **Entry timing vs. local curve:** Distribution of `mc_from_peak_pct`, `p5m` at entry, and **realized `jupiter_price_impact_raw`** (target: median impact `< 1.5%`, fewer `MFE = 0%` immediate stops).
2. **Early-signal precision vs. noise:** Forward `+5m / +15m / +30m` returns of *all* `EARLY_EXPANSION` states (both entered and `WATCH`ed) to verify the state classifier actually beats the `33%` base rate.
3. **Cost-adjusted expectancy & tail loss:** Gross vs. net profit factor, win rate, and `%` of trades stopped out within `<= 120s`.

---

## 10. Most Practical Next Experimental Step

Before adding Birdeye or rewriting prompts, run a **2-step paper experiment** (each isolated in its own `config_id` cohort):
1. **Step A (Immediate, zero-provider-cost):** Set `MAX_ENTRY_PRICE_IMPACT_PCT=1.5` (already supported by `executor.py`) and expose `sampled_price_change_pct`, `sampled_vol_1h_change_pct`, pullback count, and estimated `0.1 SOL` impact in Decision 1's prompt context. Rebalance `compute_candidate_rank_score()` so `p5m > 35%` no longer outranks emerging `5–25%` expansion.
2. **Step B (After ~50–100 Step A trades):** Evaluate whether Birdeye (1m OHLCV + distinct maker wallets/top-holder concentration) is needed to solve remaining false breakouts and rug-tails like `croccat`.
