# Gemini Decision 1 — Entry Evaluation Audit

Scope: what Decision 1 actually evaluates when CHIBI decides to enter a trade in `GEMINI_AUTONOMOUS_ENTRY` (paper mode). Source audit only, no runtime changes. Commit audited: `8507ec5`.

Key files:
- [gemini_decisions.py](file:///home/tmalone1250/ToshibaDrive/Dev/Web3_Dev/chibi_dev_2/backend/src/chibi/clients/gemini_decisions.py) — `evaluate_autonomous_batch` (L652–1001), `needs_fresh_autonomous_reassessment` (L164)
- [alpha.py](file:///home/tmalone1250/ToshibaDrive/Dev/Web3_Dev/chibi_dev_2/backend/src/chibi/engine/alpha.py) — `run_alpha_node` (L592), `evaluate_gemini_autonomous_eligibility` (L44)
- [executor.py](file:///home/tmalone1250/ToshibaDrive/Dev/Web3_Dev/chibi_dev_2/backend/src/chibi/engine/executor.py) — post-approval execution gates

## 1. Summary

1. Decision 1 is a Gemini "decisions" API call (`DECISION_MODEL=gemini-decision-1`) that receives **one text line of market statistics per candidate** and answers four questions: `narrative_strength` (0–5), `momentum_quality` (0–5), `action` (BUY/WATCH/REJECT + confidence) and, since vampire mode is ADVISORY, `is_copycat_vamp`.
2. **Only `action` and its confidence gate entry.** Narrative, momentum and vampire scores are recorded but have no veto power in this mode.
3. The model sees **market microstructure only**. It does not see safety reports, holder data, social/metadata, raw candles, portfolio state or intended trade size.
4. Entry = fresh BUY with confidence ≥ 0.65, plus 10 mandatory gates evaluated outside the model, then executor-side quote/impact/capital checks.

## 2. Candidate pipeline before the model is called

| Step | Behavior |
|---|---|
| Universe | Watchlist entries that passed token safety (`safety_passed`) and are in the scanner's `safe_candidates`. Unsafe tokens never reach Gemini. |
| Batch selection | `select_fair_autonomous_batch`: up to `AI_CANDIDATE_BATCH_SIZE=10` per tick. Most slots go to the highest `rank_score` (legacy leg2 ranking); `GEMINI_AUTONOMOUS_FAIR_SHARE_SLOTS=3` slots go to never-assessed / least-recently-assessed tokens. |
| Reassessment skip | `needs_fresh_autonomous_reassessment` reuses the previous `gemini_live` decision (no API call) if it is ≤120s old **and** none of these moved: MC ≥10%, liquidity ≥10%, 1h volume ≥25%, 5m buy ratio ≥0.12 (needs ≥4 txns). Otherwise a fresh call is made. |
| OHLCV | Read from cache only (never blocks). Used only to derive RSI, distance from 1h high and breakout score, which are optional context. |

## 3. Exactly what is sent to Gemini

The model receives a fixed 4-line preamble plus one line per token, `[TOKEN_i (SYMBOL)] ...`. Only this text and the question schema are sent. The richer `supplied_context` dict is stored for telemetry, not transmitted.

**Preamble (paraphrased):** CHIBI is a short-duration Solana momentum agent in paper mode. You are the primary discretionary entry analyst. Safety, pool identity, liquidity minimum, quotes, slippage and capital limits are enforced separately. Do not force trades; choose BUY only when momentum, buyer participation, liquidity progression and structure support an asymmetric short-duration long entry right now.

**Per-token fields (always present unless noted):**

- Identity: name, mint, DEX id, discovery source, symbol (in tag).
- Size: market cap, liquidity.
- Volume: 5m volume, 1h volume, `accel = vol_5m × 12 / vol_1h`, `vol/liq = vol_1h / liquidity`.
- Flow: 5m buys/sells and buy ratio; 1h transaction count and buy ratio.
- Price: 5m and 1h price change %.
- Liquidity vs discovery: `liq_vs_disc` (if entry liquidity known).
- MC progression: `from_low` / `from_peak` since the bot began tracking (if both known).
- Age: pool age (minutes) and time tracked on the watchlist.
- Chart context, only if OHLCV cache is warm: `dist_1h_high`, `rsi5m`, `breakout=score/100(state)`; otherwise `ohlcv_indicators=<status>`.
- Sampled observations, if ≥2 samples: snapshot count, window, MC % and liquidity % change. Volume and price changes of the sampled series are computed but **not** put in the prompt line.
- Since-previous-assessment deltas (MC, liquidity, 1h volume, 5m buy ratio), when a prior assessment exists.

**Questions asked per token:**

| Question | Type | Role |
|---|---|---|
| `narrative_strength` | score 0–5 with rubric | "Contextual diagnostic" |
| `momentum_quality` | score 0–5 with rubric | "Contextual diagnostic" |
| `action` | choice BUY / WATCH / REJECT | **The decision.** BUY = constructive buyer flow, active participation, favorable risk/reward now. REJECT = deteriorating liquidity, sell dominance, exhausted tape. |
| `is_copycat_vamp` | probability ("noul") | "Secondary context", only if vampire mode ≠ DISABLED |

Confidence is taken from the model's `action.confidence`, falling back to the probability of the chosen action. It is not rescaled.

## 4. What Gemini does NOT see

- **Token safety:** RugCheck and Jupiter Shield results, mint/freeze authority, holder concentration, creator behavior. The model is told safety is handled elsewhere.
- **Narrative evidence:** no description, image, website, socials or news. The narrative score is judged from name/symbol alone, so it is largely a guess.
- **Raw candles:** only derived RSI, distance from high and breakout score, and only when the OHLCV cache is warm (new pools often have fewer than 12 closed 5m bars).
- **Vampire comparison evidence:** `evaluate_autonomous_batch` is called without `comparison_tokens_by_mint` (`alpha.py` L824). The copycat question is asked with no comparison data, so `vamp_evidence_status` is effectively always "no comparative evidence".
- **Execution context:** trade size (0.1 SOL), expected price impact or quote, pool depth beyond liquidity, SOL market regime, open positions, daily P&L, exit rules.
- **Whale/wallet signals.**
- **Outcome feedback:** no history of how past BUYs performed.
- **Volume/price change of sampled observations**, and the vampire score, are not shown to the model even though they are computed locally.

## 5. How the decision becomes an entry

`evaluate_gemini_autonomous_eligibility` (all MANDATORY, all must pass):

1. Paper mode only.
2. `GEMINI_AUTONOMOUS_ENTRY_ENABLED`.
3. Token safety passed.
4. Watchlist soak ≥ 30s.
5. Valid pinned pool address.
6. Provenance is fresh `gemini_live` (cache, fallback and API error are rejected).
7. Assessment age ≤ 120s.
8. Action == BUY.
9. Confidence ≥ 0.65.
10. Market data valid (finite MC > 0, liquidity > 0, volume ≥ 0).
11. Liquidity ≥ $10,000.
12. MC within $10K–$10M (paper observation bounds).

Explicitly **not** gating in this mode: narrative score, momentum score, vampire score (ADVISORY), absolute volume, breakout and scalper setups, legacy lane rules. `LOW_SCORE` eviction is skipped; vampire eviction only applies in ENFORCED mode.

After approval:
- **Winner selection:** if several tokens are approved in one tick, one wins, ordered by confidence, then narrative + momentum, then lower vampire score. Others are logged `DEFERRED_NOT_WINNER`.
- **Price and order:** the winner's price is re-pinned from DexScreener, then a `PendingOrder` of `TRADE_SIZE_SOL` is created. MANUAL mode suppresses it and ASSISTED mode turns it into a proposal.
- **Executor gates:** pool identity, Jupiter quote success, route status, slippage, `MAX_ENTRY_PRICE_IMPACT_PCT`, `MAX_OPEN_POSITIONS=6`, daily loss limit and capital reservation. Any failure releases the reservation and no trade occurs.

## 6. Findings and observations

1. **Narrative is effectively unconstrained.** With only a name/symbol, a 0–5 narrative score cannot reflect real attention. It is harmless today because it does not gate, but it also adds nothing to the decision.
2. **The BUY decision is purely market-statistics driven.** Only confidence ≥ 0.65 separates BUY from the rest, and BUY/WATCH/REJECT definitions are qualitative with no numeric thresholds. Confidence calibration is not validated against outcomes. This is the likely reason earlier investigation found few BUYs reaching 65%.
3. **Vampire advisory is blind.** Comparative evidence is never supplied in autonomous mode, so the vampire score is a name-only guess.
4. **Optional chart context is often missing for new pools.** The prompt then says `ohlcv_indicators=<status>`, so early-stage tokens are judged without structure. The recent 1m fallback and enrichment worker improve this but depend on the 8/60s GeckoTerminal budget.
5. **Execution cost is invisible to the model.** Price impact and quote quality are enforced after the model approves, so the model may BUY tokens the executor then rejects.
6. **Reuse window.** Within 120s and below the 10/10/25%/0.12 change thresholds, a prior BUY is reused without a new call. The assessment age gate (≤120s) is consistent with this, but market data used for the approval is up to 120s newer than what the model saw. The approval price itself is re-pinned live.
7. **Sampled-observation volume/price progression is computed but omitted from the prompt** (only MC and liquidity % are included), so a cheap improvement is available if desired.
8. **Small positives:** fail-closed provenance (no cache/fallback/error can authorize entry), non-fabricated deltas (missing values omitted), full prompt line and returned scores logged per decision for later analysis.

## 7. Possible follow-ups (not implemented)

- Pass comparison tokens or drop the vampire question until evidence is available.
- Add compact safety/holder summary and token metadata to the prompt if the operator wants Gemini to weigh them.
- Include sampled volume/price progression and a short candle summary.
- Calibrate confidence against forward outcomes using `reports/telemetry_archive/`.
