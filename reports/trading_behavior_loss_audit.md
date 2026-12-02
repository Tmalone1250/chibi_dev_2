# Trading Behavior & Loss-Rate Audit (paper, 2026-12-02)

**Sources:** `backend/data/research/telemetry.duckdb` (read-only: `closed_trades`, `agent_actions`, `ai_assessments`, `decision_events`, `monitor_ticks`), `reports/research/*.csv|json`, the existing [protective exit investigation](file:///home/tmalone1250/ToshibaDrive/Dev/Web3_Dev/chibi_dev_2/reports/research/protective_exit_five_losses_2026_12_02.md), and the entry/exit code in `engine/alpha.py`, `engine/executor.py`, `engine/monitor.py`, `config.py`.
**Window:** 2026-12-02 00:32 → 20:05 UTC. **Mode:** paper, 0.1 SOL/trade, `PAPER_TX_FEE_SOL=0.001` per side.

> [!IMPORTANT]
> Sample size is small (21 autonomous trades). Every statement below about *which* features predict losses is **hypothesis-grade**, not proof. Section 7 says how to firm these up.

## 1. Headline numbers

| Cohort | Trades | Win rate | Net SOL | Avg % | Median % |
|---|---:|---:|---:|---:|---:|
| All closed | 29 | 34% | −0.208 | −5.5 | −10.5 |
| **GEMINI_AUTONOMOUS_ENTRY** | **21** | **33%** | **−0.224** | **−8.6** | **−12.6** |
| Manual entries | 8 | 38% | +0.016 | +2.9 | −5.1 |

Profit factor (all) 0.48, expectancy −0.0072 SOL/trade.

**By exit reason (autonomous trades):**

| Exit | n | Win | Net SOL | Avg % |
|---|---:|---:|---:|---:|
| HARD_STOP_LOSS | 11 | **0%** | **−0.313** | −24.6 |
| TRAILING_TP | 8 | 75% | +0.072 | +9.0 |
| EXODUS_LIQ_DROP | 2 | 50% | +0.018 | +8.8 |

**The system already exits winners reasonably; the damage is concentrated in hard-stop trades, and 8 of those 11 never showed any gain (MFE ≈ 0).** They were underwater from the fill.

Break-even math: autonomous winners average ≈ +16.9% and losers ≈ −15.4% (excluding the −99% outlier). Break-even win rate ≈ 48%; actual is 33%.

## 2. What the losing trades have in common

| # | Finding | Evidence |
|---|---|---|
| 1 | **Every autonomous entry bought the local high.** | 21 of 21 had `mc_from_peak_pct ≈ 0` (two within −0.5%/−11%). Median 5m price change at entry **+38.6%** (range +6.8% to +194%), 1h change up to +150%. |
| 2 | **High entry price impact is the single strongest separator.** | Entries with Jupiter price impact > 1.5%: **12 trades, 17% win, −0.203 SOL**. Entries ≤ 1.5%: **9 trades, 56% win, −0.021 SOL**. `MAX_ENTRY_PRICE_IMPACT_PCT` is `None` (no limit). Two entries absorbed −14.4% and −8.9% impact up front. |
| 3 | **Losses are immediate.** | 10 of 14 losers closed within 120s; median hold of all trades is 100s. Hard-stop trades median hold 95s. |
| 4 | **The model never had chart structure.** | `ohlcv_status` was `unavailable_*` or `insufficient_5m_1m_queued` for **21 of 21** entries (GeckoTerminal backoff/budget). RSI, distance from 1h high and breakout score were never supplied. |
| 5 | **Tiny pools.** | MC $42K–$205K, liquidity $13–35K. A 0.1 SOL order is large relative to depth, which drives impact and exit slippage. |
| 6 | **One tail event dominates.** | `croccat`: −99.1% (−0.099 SOL) = **44% of all autonomous losses**. +5% at 17:32:50, hard stop fired at −97.1% by 17:33:24, a ~34s gap, i.e. a liquidity pull / collapse that no 10% stop can catch. |
| 7 | **Fees matter.** | Round-trip fee = 0.002 SOL = 2% of a 0.1 SOL trade. ≈ −0.042 SOL over 21 trades (~19% of net loss). Gross (ex-fee) PnL is still −0.181 SOL, so fees are a multiplier, not the cause. |

### Confidence is not predictive
| Confidence | n | Win | Avg % |
|---|---:|---:|---:|
| 65–67% | 7 | 43% | −2.4 |
| 67–70% | 10 | 30% | −15.1 |
| ≥70% | 4 | 25% | −3.5 |

No monotonic relationship. Gemini BUY confidence mostly sits at 0.40–0.60; only ~1% of fresh BUY assessments reach 0.65, so the 65% threshold selects a thin tail whose calibration is unvalidated. Raising the threshold alone is unlikely to fix the loss rate.

### Other splits (n small, directional only)
- Pool age < 10 min: 12 trades, 25% win, −0.209 SOL (most of the loss). Older pools: 9 trades, roughly flat.
- Vol/liq < 2: 4 trades, 0% win. Vol accel 2–6×: 7 trades, 14% win. Buy ratio 0.58–0.65: 14% win.
- Cohort drift: the 8 trades in the older untagged cohort were net +0.010 SOL (56% win); later deployments `a3a6260` → `38425e6` were −0.079, −0.029, −0.125 SOL (win 29% / 0% / 0%). That points to market conditions and/or entry-timing changes rather than a single code defect, and is the "spiked losing rate" you are seeing.

## 3. Execution and monitoring (already partly fixed)

- **Monitoring latency (resolved):** the earlier five-loss investigation showed 12–36s tick gaps from the scan/safety/Gemini batch running in the same graph tick. After `6ff4dc5` the latest `monitor_ticks` show `inter_tick_interval_s ≈ 5.00`, drift ≈ 0.001s. Post-fix stops fired at −10.0 to −11.2% (floor −10%), i.e. only 1–2% overshoot. Overall summary still shows 19 missed deadlines out of 72 ticks, mostly from the older cohort.
- **Protective-exit fills:** `trigger_to_quote_ms` 580–870ms, execution delay 1.1–1.5s, quote deterioration small (~0 to −0.0009 SOL). Exit machinery is now a minor contributor.
- **Decision→fill delay:** BUY follows the Decision 1 timestamp by ~3.5–10s. On tokens already up 30–190% in 5 minutes, this delay plus soak is meaningful.
- **Hard stop is a net-of-slippage −12 to −14% in practice**, because the stop is evaluated on mid price (`jupiter_price_v3`), the fill then pays impact on the exit and the 0.001 SOL fee.
- **Positive:** AI EXIT is gated at 65% confidence (`AI_POSITION_MIN_EXIT_CONFIDENCE`). In lifecycle 43 a 46% EXIT at −9% was suppressed and the trade later stopped at −24%. This threshold is worth revisiting for *protective* signals.
- **Daily loss breaker:** `.env` has `DAILY_MAX_LOSS_PCT=0.40` (code default 0.20). Realized day PnL is −0.208 SOL against an equity of roughly 0.7 SOL at the start of the day, so roughly 30%. The breaker has not tripped.

## 4. Decision funnel context

- Evaluation events 18,305; unique mints 777; fresh assessments ≈ 7,821.
- BUY assessments (ENTRY phase): 521 total, only 131 with confidence ≥ 0.65 (includes cached/legacy); 21 executed (100% of qualifying fresh BUYs executed).
- 35 events were `BLOCKED_CACHE_OR_FALLBACK`; remaining non-executions were soak, liquidity ($11–24K at the time, below the autonomous $10K floor only in some rows), and MC range.
- The pipeline is not over-filtering; it is **choosing a particular type of setup** (parabolic, just-pumped micro-caps) and paying a lot to enter them.

## 5. Root-cause assessment (ranked)

1. **Adverse selection at entry (high confidence):** buying tokens at their local high after huge short-term pumps, on thin liquidity, with no chart structure. Losses arrive within ~100s.
2. **Uncapped entry price impact / order size vs depth (high confidence on association, medium on causation):** the cheapest observed separator in the data.
3. **Tail-risk exposure to rug/liquidity pulls (medium):** one −99% trade = 44% of losses. Safety gate passes RugCheck/Shield but cannot detect a fast pull; Decision 1 never sees holder data.
4. **Edge not demonstrated (medium):** Gemini confidence has no visible calibration, and the model's BUY criteria are qualitative.
5. **Cost model (low–medium):** 2% round-trip fee assumption plus real slippage requires a ~48% win rate just to break even.
6. **Exit latency (low now):** fixed by the monitor isolation; remaining overshoot is 1–2%.

## 6. Recommended changes (not implemented; paper-only, ordered by expected value)

1. **Cap entry price impact.** Set `MAX_ENTRY_PRICE_IMPACT_PCT` (start ~1.5%). In-sample this would have skipped 12 trades that lost −0.203 SOL while keeping 9 that lost only −0.021. The executor already enforces it once set (`executor.py` L239–248).
2. **Scale size to pool depth.** E.g. cap order at ~0.5–1% of liquidity (0.1 SOL is ~1% of a $15K pool at current SOL price). Shrink size for MC < $75K or liquidity < $20K rather than skipping entirely.
3. **Add anti-chase confirmation.** Require either a pullback/consolidation (e.g. `mc_from_peak` ≤ −3% and still above entry-of-impulse) or a second fresh BUY ≥ N seconds later with price still holding, before entering. Do this as a deterministic mandatory gate or as an additional question to Gemini with explicit "just broke out" guidance.
4. **Give Gemini structure.** Replace the missing GeckoTerminal OHLCV with the sampled DexScreener series (add sampled volume and price change to the prompt; today only MC/liquidity % are included) and fetch candles only for tokens that are actually about to be assessed by priority.
5. **Rug-tail controls.** Consider (a) exit on liquidity drop of ≥10% within a tick regardless of confirmation ticks for young pools, (b) holder-concentration/creator checks in the safety gate, (c) reduced size for pool age < 10 minutes (12 trades, −0.209 SOL).
6. **Revisit the AI protective-exit threshold.** A 65% confidence floor for *EXIT* suppressed a useful warning. Use a lower threshold for a *tighten stop* action rather than full exit.
7. **Review the fee model.** Keep conservative, but report gross and net separately. The measured effect of 2% round trip on a 0.1 SOL size is large and may mask or exaggerate edge.
8. **Do not tune on thresholds alone.** Confidence band and score filters showed no consistent separation; avoid raising the 65% floor as a fix.

## 7. How to confirm (so the next change is evidence-based)

- Hold config constant (a tagged cohort) until ≥ 100 autonomous trades. At n=21 a 33% win rate has a 95% interval of roughly 15–57%.
- Run forward-outcome analysis on all fresh BUYs between 0.50 and 0.65 and on WATCH/REJECT entries, using `discovery_events` and `monitor_ticks`, to calibrate Gemini confidence against realized 5/15/30-minute returns.
- A/B in paper: same candidates with (a) impact cap, (b) pullback gate, (c) half size, logging counterfactual fills.
- Fix data hygiene issues below before relying on joins.

## 8. Data caveats

- 9 autonomous trades belong to the `UNKNOWN_HISTORICAL` config cohort; trade size and model id are not captured per cohort.
- `agent_actions` contains duplicated rows for some BUY/SELL events (`record_conflicts` = 19,610). Counts above come from `closed_trades`, not action rows.
- Entry context was joined as the latest BUY assessment before `opened_at` per mint; for mints traded twice (BIBBLOOP, AICOIN) MFE/MAE joins may be ambiguous.
- `provider_health_observations` is nearly empty because `/api/telemetry` does not emit provider health keys, so API-induced degradation cannot be correlated.
- Manual trades are included only for context; R.I.P-Buffett (+61%) is a one-off and should not drive conclusions.
