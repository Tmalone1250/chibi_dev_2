# CHIBI — Birdeye integration reference

**Prepared:** 2026-12-02 | **Scope:** Early Expansion Intelligence V1, Solana paper trading | **Repository:** `Tmalone1250/chibi_dev_2`

This is a project-specific implementation reference, not a copy of the provider documentation. The purchased plan, remaining credits, billing reset date and endpoint entitlements must be confirmed in the operator's account before enabling automated calls. No authenticated API tests were performed in preparing this document.

## 1. Canonical documentation

Use the new documentation portal rather than relying on older SDK examples:

- [Documentation overview](https://data.birdeye.so/docs/getting-started)
- [AI-readable complete index](https://data.birdeye.so/docs/llms.txt)
- [REST OpenAPI JSON](https://data.birdeye.so/docs/openapi/data/openapi_docs.json)
- [Authentication](https://data.birdeye.so/docs/authentication)
- [Solana trading bot data layer](https://data.birdeye.so/docs/use-cases/complete-build/solana-trading-bot-api)
- [Pricing](https://data.birdeye.so/docs/guides/payment/pricing)
- [Endpoint access by package](https://data.birdeye.so/docs/guides/data-accessibility-by-packages)
- [Compute-unit cost table](https://data.birdeye.so/docs/guides/what-is-compute-unit-cost)
- [Rate limiting](https://data.birdeye.so/docs/guides/api-access/rate-limiting/index)
- [Overage policy](https://data.birdeye.so/docs/guides/payment/overage-charge-rule)
- [API error handling](https://data.birdeye.so/docs/guides/error-handling)
- [Birdeye MCP](https://data.birdeye.so/docs/agents/birdeye-mcp) — optional IDE research interface; not a dependency of the runtime.

Fetch the index and relevant endpoint pages before implementation. Verify actual request parameters, response schema, units, time semantics, pagination and entitlement from the OpenAPI spec and a minimal authenticated sample. Some individual reference pages could not be retrieved during preparation; the endpoint inventory below is grounded in the official index, cost table and access matrix, not a verified live API contract.

## 2. Connection

REST origin: `https://public-api.birdeye.so`. Headers: `X-API-KEY` and `x-chain: solana`. Generate the key in the account dashboard's Security section. Keep it only in the backend environment, never in Git or browser code.

Proposed environment settings (implement against existing config conventions; these are not claimed to exist yet):

```dotenv
BIRDEYE_API_KEY=
BIRDEYE_ENABLED=true
BIRDEYE_CHAIN=solana
# Set after checking actual account entitlement:
# BIRDEYE_MONTHLY_CU_LIMIT=
# BIRDEYE_MAX_RPS=
BIRDEYE_WS_ENABLED=false
```

A minimal smoke test, from an environment where the key is already loaded:

```python
import os
import httpx

r = httpx.get(
    'https://public-api.birdeye.so/defi/price',
    params={'address': 'So11111111111111111111111111111111111111112'},
    headers={'X-API-KEY': os.environ['BIRDEYE_API_KEY'], 'x-chain': 'solana'},
    timeout=10,
)
r.raise_for_status()
print(r.json())
```

Never print headers or key-bearing WebSocket URLs. Use the existing async HTTP client conventions in the actual agent.

## 3. Endpoint map and cost priorities

Paths are relative to the REST origin. All costs below are from the official CU table as retrieved on the preparation date; verify before enabling. Access varies by tier. In particular, several batch stats endpoints are Premium+ in the published matrix, and Starter Plus is not separately enumerated in that matrix. Do not infer entitlement merely from the plan name.

| Priority | REST route (GET unless specified) | Role in CHIBI | CU cost |
|---|---|---|---|
| P0 | `/defi/v2/tokens/new_listing` | Discover recently listed assets | 25 |
| P0 | `/defi/v3/token/list` | Filter discovery universe | 50 |
| P0 | `/defi/v2/markets` | Resolve actual pool identity | 25 |
| P0 | `/defi/v3/ohlcv/pair` | Pool-specific chart history | 25 for up to 100 records; higher tiers by depth |
| P0 | `/defi/v3/token/trade-data/single` | Token trading activity | 12 |
| P0 | `/defi/txs/pair` | Recent pool swaps | 10 |
| P0 | `/defi/txs/pair/seek_by_time` | Historical pool swap backfill | 12 |
| P1 | `/defi/v3/token/txs` | Token-level swap history | 12 |
| P1 | `/defi/multi_price` | Batch mark refresh, up to 100 tokens | ceil(3 × sqrt(n)) |
| P1 | `/defi/v3/token/trade-data/multiple` | Batch trading activity, up to 20 tokens | ceil(12 × sqrt(n)) |
| P1 | `/defi/v3/token/market-data/multiple` | Batch valuation, liquidity, supply, up to 20 tokens | ceil(10 × sqrt(n)) |
| P1 | `/defi/v3/liquidity/ohlc/pair` | Liquidity history | Resolution-dependent; verify |
| P1 | `/defi/v3/token/meme/list` | Meme-specific discovery | Verify |
| P1 | `/defi/token_security` | Supplemental token risk evidence | Verify |
| P2 | `/defi/v3/token/holder` | Holder concentration | Verify |
| P2 | `/holder/v1/distribution` | Holder distribution | Verify |
| P2 | `/token/v1/holder-profile` | Holder category evidence | Verify |
| P0 | `/utils/v1/credits` | Account usage reconciliation | Verify |

Relevant API reference sections: [price and candles](https://data.birdeye.so/docs/data-api/price-ohlcv/index), [stats](https://data.birdeye.so/docs/data-api/stats/index), [transactions](https://data.birdeye.so/docs/data-api/transactions/index), [holders](https://data.birdeye.so/docs/data-api/holder/index), [discovery](https://data.birdeye.so/docs/data-api/tokenmarket-list/index), [meme tokens](https://data.birdeye.so/docs/data-api/meme/index).

Use 1-minute pair candles initially; V3 also lists 1s, 15s and 30s resolutions and up to 5,000 records. Request only the needed history. Missing candles are not zero-volume fabricated bars. Token-wide statistics and pair-specific statistics must remain distinct.

## 4. WebSocket mode (only if entitled)

Consult the [official WebSocket references](https://data.birdeye.so/docs/websockets/tokenpair-transactions) and these stream pages:

- [New token listing](https://data.birdeye.so/docs/websockets/new-token-listing)
- [New pair](https://data.birdeye.so/docs/websockets/new-pair)
- [Token/pair transactions](https://data.birdeye.so/docs/websockets/tokenpair-transactions)
- [Token/pair OHLCV](https://data.birdeye.so/docs/websockets/subscribe-price-ohlcv)
- [Token stats](https://data.birdeye.so/docs/websockets/token-stats)
- [Meme stats](https://data.birdeye.so/docs/websockets/meme-stats)

Implement bounded subscriptions, heartbeats, reconnection, resubscription, event deduplication and gap detection. Backfill missed events when budget permits. Prioritize open positions and emerging candidates, not every discovered mint. Confirm message schema, subscription limits, byte-based costs, and authentication before use. Do not assume REST quotas cover unlimited streaming. If streaming is unavailable, use adaptive REST enrichment and existing providers.

## 5. Thirty-day compute-unit budget

The current pricing guide lists Lite: $39 / 2.5M CU / 15 RPS; Starter: $99 / 8M CU / 15 RPS; Starter Plus: $125 / 10M CU / 15 RPS with streaming; Premium: $199 / 20M CU / 50 RPS with streaming. Published prices are USD; paid plans can incur overages. Confirm the actual account's package and reset date.

Suggested operational budget: reserve 20% of included CU for research backfills, unexpected consumption and uncertainty. Remaining 80% / 30 days:

| Plan | Planned CU/day | Planned CU/minute (24h average) |
|---|---:|---:|
| Lite | 66,667 | 46.30 |
| Starter | 213,333 | 148.15 |
| Starter Plus | 266,667 | 185.19 |
| Premium | 533,333 | 370.37 |

Illustrative fixed-cost workloads (30 days continuously):

- One new-listing call every five minutes: 216,000 CU.
- One pair OHLCV request (up to 100 records) per minute: 1,080,000 CU.
- One pair swaps call every 30 seconds: 864,000 CU.
- Ten pairs polled for swaps every five seconds: 51,840,000 CU — unaffordable on the listed smaller plans.

These are independent examples, not an approved combined schedule. A successful RPS limiter does not prevent monthly quota exhaustion. Use persisted credit reservations, rate limits, measured account usage and a hard local ceiling; stop optional Birdeye requests before exceeding the configured allowance. Recalculate the sustainable daily budget from remaining credits and billing days. Do not enable overage or paid upgrades. Existing providers continue operating when optional Birdeye enrichment pauses. For streaming, measure actual consumption rather than extrapolating REST costs.

## 6. CHIBI implementation mapping

Retain the existing MarketSnapshotStore, scanner, Gemini client, Jupiter execution, independent protection worker, paper ledger, Trading Terminal and archive scheduler. Integrate Birdeye as the preferred detailed evidence provider, not a second execution engine.

1. Discovery: merge by mint, resolve pool, keep dormant candidates under bounded low-frequency observation. Avoid ranking solely by large past gains.
2. Enrichment: maintain event-time and receive-time history, coverage and provider identity. Compute recent returns, pullbacks, recovery, volume slope, buy/sell notional imbalance, distinct wallets, large trades and liquidity changes. Distinct wallets do not establish distinct humans or organic demand. Rolling volume changes are not raw interval volume. Adjust for AMM price-driven liquidity changes only where model assumptions apply.
3. Market state: describe DORMANT, EMERGING, EARLY_EXPANSION, CONTINUATION, OVEREXTENDED, DISTRIBUTION or INSUFFICIENT_EVIDENCE. States guide ranking, not hard entry gates.
4. Decision 1: transmit actual compact structured trajectory evidence plus timestamps, coverage, execution costs and market state. Ask about continuation, timing, exhaustion and cost-adjusted BUY/WATCH/REJECT. Retain discretionary authority; do not turn these questions into independent mandatory gates.
5. Execution: Jupiter remains the executable quote authority. Preserve configured paper-only safety, capital, loss limits and position protection. Price-impact limit is experimental; verify units and effective configuration, do not silently change it.
6. Telemetry: display provider health, current CU consumption, remaining budget, projected runway, data freshness, stream status and actual submitted AI context. Record intelligence revision and entry outcomes in the existing research archive.

### Acceptance checks

- Account entitlement and cost configuration verified without exposing the key.
- Actual Solana data flows into pool-specific market history; optional missing evidence remains explicitly unavailable.
- Decision 1 receives trajectory evidence, not just a static snapshot.
- No new blocking network calls in deterministic protection loop.
- Rate limits, budget enforcement and fallback tested; no uncontrolled spending.
- Existing paper positions, balances and history preserved; dashboard functioning.

## 7. One-month research plan

Start collecting as soon as the integration is operational; do not spend the first week auditing instead of paper trading. Week 1: observe data quality, consumption, early-entry timing and functionality. Week 2: compare winners, losers and watched opportunities using pre-decision evidence only. Week 3: make targeted evidence-supported changes and record configuration cohorts. Week 4: evaluate net expectancy, drawdown, tail losses, entry impact, missed opportunities and provider cost against the prior baseline. Keep the current 0.10 SOL / 65% paper experiment unless the operator authorizes a change. No profitability guarantee or automatic transition to live execution.

## 8. Copy-ready instruction for Antigravity

Use this document and the official Birdeye `llms.txt` index as the reference for the already authorized Early Expansion Intelligence V1 implementation. Verify the actual subscribed package with the operator's local account configuration, implement the entitled market-data capabilities, and enforce a sustainable billing-period CU budget. Prefer existing CHIBI infrastructure, avoid unrelated redesigns, preserve paper trading, and publish the implementation and a concise runtime verification. Do not expose credentials or purchase additional capacity. Report unavailable endpoints and actual measured CU consumption. No additional audit phase is required.
