# J7Tracker Phase S1: Available Account Inventory and Memecoin Caller Discovery Audit

**Audit Date (UTC):** 2026-12-03  
**Scope:** Strictly read-only research within `chibi_dev_2/j7tracker-research/` building on `reports/j7tracker_api_feasibility_audit.md` (Phase S0).  
**Safety & Compliance:** No CHIBI backend files, trading strategies, production databases, runtime configurations, dashboards, or `j7tracker-research/collector.py` were modified. No J7Tracker accounts were added, removed, hidden, or modified. No credentials were printed, logged, or committed.

---

## 1. JWT Validity & Environment Verification

- **Credential Presence:** `J7TRACKER_JWT` is present in `j7tracker-research/.env` (length: `375` characters; value not logged or exposed).
- **Token Timing Claims (decoded locally without signature verification or secret logging):**
  - Claim keys: `['userId', 'username', 'ip', 'type', 'sid', 'iat', 'exp']`
  - `iat`: `1796332817` (`2026-12-03 21:20:17 UTC`)
  - `exp`: `1796376017` (`2026-12-04 09:20:17 UTC`, ~12-hour TTL; ~11.5 hours remaining at verification time)
- **Live Authenticated Check:** `GET https://core.j7tracker.io/api/watched-accounts` with `Authorization: Bearer <jwt>` and an explicit `User-Agent` header returned **`200 OK`** (`21,305` bytes).  
  - *Operational Note:* Using Python `urllib.request` with its default User-Agent returned `403 Forbidden`, whereas `requests` with a standard User-Agent succeeded with `200 OK`.

---

## 2. Watched-Account Inventory & Exact Response Schema

`GET https://core.j7tracker.io/api/watched-accounts` returned `success: true` with the following top-level keys:
`['success', 'x', 'truth', 'ig', 'bsq', 'tiktok', 'youtube', 'custom', 'available', 'hidden', 'hiddenTotal', 'groupHiddenTotal', 'xIds', 'feedPrefs', 'counts', 'publishedAt']`.

### 2.1 Platform Inventory Summary

| Section | Reported Total / Current | Plan / Limit | Returned Array Length | Truncated in API Response? |
| --- | --- | --- | --- | --- |
| `x` (Main Feed X) | `total: 1493`, `counts.xVisible: 1493`, `counts.main: 1493` | `limit: 1500`, `usage: 1493`, `remaining: 7` | `accounts: 20`, `visibleAccounts: 20` | **Yes** (only 20 of 1,493 returned) |
| `available` (Pool) | `total: 10423` | Free pool | `accounts: 20` (plus 20 `xIds` entries) | **Yes** (only 20 of 10,423 returned) |
| `custom` (Slot X) | `accounts: 0`, `availableAccounts: 0` | `maxAccounts: 0`, `deployCount: 0` | `0` | No |
| `hidden` | `hiddenTotal: 0`, `groupHiddenTotal: 0` | — | `0` | No |
| `truth` (Truth Social) | `current: 6` | `max: "?"` | `6` | No |
| `ig` (Instagram) | `current: 63` | `max: 65` | `63` | No |
| `bsq` (Binance Square) | `current: 8` | `max: 30` | `8` | No |
| `tiktok` (TikTok) | `current: 13` | `max: 15` | `13` (`expiresAt: 2027-01-07T00:33:44.388Z`) | No |
| `youtube` (YouTube) | `current: 12` | `max: 15` | `12` (`expiresAt: 1799361283`) | No |

`feedPrefs`: `{"noAutoAddMainFeed": false}`.

### 2.2 Exact Metadata Schema per Account Kind (No Fabricated Fields)

1. **`x.accounts` / `x.visibleAccounts` (Main-Feed X, 20 items returned):**
   - Fields present: `id` (string), `name` (string), `avatar` (string or `null`), `handle` (string), `badge` (`"BLUE"`, `"BUSINESS"`, or `null`), `affiliation` (`{"handle", "name", "icon"}` or `null`).
   - **Missing fields:** No `bio`, `followersCount`, `verified` boolean, `createdAt`, `location`, `website`, or `categories`.
2. **`available.accounts` (Available Pool, 20 items returned) + `xIds`:**
   - `available.accounts` is a flat list of handle strings (e.g., `"udiwertheimer"`).
   - `xIds` maps those exact 20 handles to numeric X user IDs (e.g., `"udiwertheimer": "14527699"`).
   - **Missing fields:** No display `name`, `avatar`, `badge`, `affiliation`, `bio`, `followersCount`, `verified`, or `categories`.
3. **Non-X Platforms (returned in full):**
   - `truth`: `name`, `handle`.
   - `ig`: `name`, `handle`.
   - `bsq`: `name`, `handle`, `avatar`.
   - `tiktok`: `name`, `handle`, `avatar`, `state`, `events`, `secUid`, `trackId`.
   - `youtube`: `name`, `handle`, `avatar`, `addedAt`, `channelId`, `removeKey`, `profileUrl`.
4. **Live Socket.IO `author` Schema (observed in Phase S0 `events.jsonl`):**
   - Unlike the REST inventory endpoint, live `tweet`, `tweet_update`, `quoted_tweet`, and `initialTweets` frames include rich `author` objects with keys:  
     `['avatar', 'badge', 'banner', 'bio', 'createdAt', 'followersCount', 'handle', 'id', 'location', 'name', 'parody', 'verified', 'verifiedType', 'website']`.
   - Across the 10-minute Phase S0 capture, **125 unique tweet/quote authors** (and additional handles in `following_update`, `unfollowing_update`, `follow_scan`, `profile_update`) were observed with `id`, `name`, `followersCount`, and sample text (though `bio` was empty `""` for most authors except e.g. `@Polymarket` and `@rawsalerts`).

### 2.3 Critical Inventory Discovery Limitation

The official `GET /api/watched-accounts` documentation (`https://docs.j7tracker.io/docs/accounts`) documents no pagination, cursor, offset, or search parameters (only `?fresh=1` to bypass the 10-second server cache). Because the live endpoint caps `x.accounts` at 20 objects (out of `1,493`) and `available.accounts` at 20 handle strings (out of `10,423`), **a complete offline census of the 1,493 main-feed accounts and 10,423 pool accounts is not possible from `GET /api/watched-accounts` alone**.

---

## 3. Classification & Preliminary Shortlist (Up to 50 Potentially Relevant Accounts)

> **Evidence Discipline:** Profitability is never inferred from follower counts, bios, badges, or popularity. Where `GET /api/watched-accounts` only provides a handle/ID/affiliation, evidence quality is marked `Low (handle/affiliation only)`. Where Phase S0 live tweets were observed, `followersCount` and observed tweet context are cited.

### 3.1 Category Overview (Observed Sample + Phase S0 Stream)

| Classification | Observed Count in Shortlist | Summary of Evidence |
| --- | --- | --- |
| **Explicit trading signal providers** | **0** | None observed in the 20 returned `x.accounts`, 20 `available.accounts`, or 10-minute Phase S0 capture (`0` Solana mints in tweet text). |
| **Memecoin traders** | **3** | `@blknoiz06` (observed in Phase S0), `@wsbtrenchooor` (handle-only), `@LCSHIB` (`degensafefun` affiliation). |
| **On-chain researchers** | **1** | `@austingriffith` (Ethereum/on-chain builder observed in Phase S0; no Solana memecoin calls observed). |
| **Narrative and catalyst accounts** | **26** | Solana/launchpad/DEX/prediction-market/crypto-news accounts (`@PumpfunCreators`, `@MeteoraEco`, `@toly`, `@mert`, `@KyleSamani`, `@Polymarket`, `@Kalshi`, `@WatcherGuru`, `@WuBlockchain`, `@CoinbaseMarkets`, `@CoinDesk`, etc., plus TikTok/YouTube/IG/BSQ launchpad & ecosystem accounts). |
| **Automated token alerts** | **0** | No pure automated token-CA alert bot observed in the 20-account REST sample or 10-minute Phase S0 tweet stream (1 `token_meta` socket event for `$PETS` arrived separately). |
| **General influencers** | **7** | `@udiwertheimer`, `@scottmelker`, `@TheFlowHorse`, `@farokh`, `@pete_rizzo_`, `@cb_doge`, `@SinoCrypto`. |
| **Unknown or insufficient evidence** | **8** | `@tjrquant`, `@launchonqpad`, `@hybridpad`, `@nave_hl`, `@leakersonduty`, `@hedgedotrip`, `@refuselessai`, `@motiondotxyz` (handles suggest trading/launchpads/research, but no bio or tweet evidence is available). |

### 3.2 Preliminary Shortlist (45 Accounts)

#### A. Main-Feed X Accounts (from `watched-accounts` `x.accounts` sample — already active, 0 slots)

| # | Handle | Account ID | Available Metadata | Classification | Reason for Selection | Evidence Quality | Feed Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `@PumpfunCreators` | `2114578820887920640` | `badge=BLUE`, `aff=@Pumpfun` | Narrative & catalyst | Official Pump.fun creators affiliation | Medium (affiliation) | Main feed |
| 2 | `@LCSHIB` | `1865737358320046080` | `badge=BLUE`, `aff=@degensafefun` | Memecoin traders | Affiliated with `degensafefun` launch/memecoin brand | Low (affiliation) | Main feed |
| 3 | `@MeteoraEco` | `1821377423759523840` | `badge=BLUE`, `aff=@MeteoraAG` | Narrative & catalyst | Solana Meteora DEX/liquidity ecosystem | Medium (affiliation) | Main feed |
| 4 | `@LaunchOnSF` | `1668095655905046529` | `badge=BLUE` | Narrative & catalyst | Launchpad-focused handle | Low (handle only) | Main feed |
| 5 | `@pepecoineth` | `1643286556730351616` | `badge=BLUE` | Narrative & catalyst | Major memecoin brand account | Low (handle only) | Main feed |
| 6 | `@wsbtrenchooor` | `2101972707483009025` | `badge=None` | Memecoin traders | Memecoin/trench trading persona handle | Low (handle only) | Main feed |
| 7 | `@tjrquant` | `2104914966780239872` | `badge=BLUE` | Unknown / insufficient | Quant-themed handle; no bio or tweets seen | Low (handle only) | Main feed |
| 8 | `@SinoCrypto` | `930237526412951552` | `badge=BLUE` | General influencers | Crypto commentary handle; no bio seen | Low (handle only) | Main feed |
| 9 | `@BinancePk` | `1330996514970345475` | `badge=BUSINESS`, `aff=@binance` | Narrative & catalyst | Regional Binance exchange account | Medium (affiliation) | Main feed |
| 10 | `@arc` | `1953277675533107200` | `badge=BUSINESS`, `aff=@circle` | Narrative & catalyst | Circle-affiliated account | Medium (affiliation) | Main feed |
| 11 | `@chan_akireddy` | `1020327228825931776` | `badge=BLUE`, `aff=@RobinhoodApp` | Narrative & catalyst | Robinhood-affiliated account | Low (affiliation) | Main feed |

#### B. Available Pool X Accounts (from `watched-accounts` `available.accounts` sample — requires `POST /api/accounts/available`, 0 slots)

| # | Handle | Account ID (`xIds`) | Available Metadata | Classification | Reason for Selection | Evidence Quality | Feed Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 12 | `@launchonqpad` | `2128479394960420865` | Handle + `xId` only | Unknown / insufficient | Launchpad-themed handle (`launchon...`) | Low (handle only) | Available pool |
| 13 | `@hybridpad` | `2127463414251315200` | Handle + `xId` only | Unknown / insufficient | Launchpad-themed handle (`...pad`) | Low (handle only) | Available pool |
| 14 | `@nave_hl` | `2119176350430842880` | Handle + `xId` only | Unknown / insufficient | `_hl` suffix (possible Hyperliquid trader) | Low (handle only) | Available pool |
| 15 | `@leakersonduty` | `1468064485063622659` | Handle + `xId` only | Unknown / insufficient | Rumor/leak-themed handle | Low (handle only) | Available pool |
| 16 | `@hedgedotrip` | `2128042218300854272` | Handle + `xId` only | Unknown / insufficient | Trading/hedge-themed handle | Low (handle only) | Available pool |
| 17 | `@udiwertheimer` | `14527699` | Handle + `xId` only | General influencers | Well-known crypto/Bitcoin commentator | Low (handle only) | Available pool |
| 18 | `@refuselessai` | `2107391931357790208` | Handle + `xId` only | Unknown / insufficient | AI-themed handle; no bio/tweets | Low (handle only) | Available pool |
| 19 | `@motiondotxyz` | `2127071513816043521` | Handle + `xId` only | Unknown / insufficient | `.xyz` crypto/web3-style handle | Low (handle only) | Available pool |

#### C. Main-Feed X Accounts Observed in Phase S0 Live Stream (`events.jsonl`)

| # | Handle | Account ID | Available Metadata | Classification | Reason for Selection | Evidence Quality | Feed Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 20 | `@toly` | `2327407569` | `fol=2,672,814`, 12 events | Narrative & catalyst | Solana co-founder; ecosystem catalyst source | High (live stream) | Main feed |
| 21 | `@mert` | `1309886201944473600` | `fol=2,276,595`, 5 events | Narrative & catalyst | Helius/Solana infra leader | High (live stream) | Main feed |
| 22 | `@KyleSamani` | `46332443` | `fol=243,747`, 4 events | Narrative & catalyst | Multicoin/Solana investor (`"Solana"` post) | High (live stream) | Main feed |
| 23 | `@blknoiz06` | `973261472` | `fol=1,439,597`, 2 events | Memecoin traders | Ansem; prominent Solana/memecoin trader | Medium (live stream) | Main feed |
| 24 | `@TheFlowHorse` | `936224248586211329` | `fol=285,841`, 3 events | General influencers | Crypto trader commentary | Medium (live stream) | Main feed |
| 25 | `@scottmelker` | `17351167` | `fol=1,080,667`, 6 events | General influencers | Crypto market commentary | Medium (live stream) | Main feed |
| 26 | `@WatcherGuru` | `1387497871751196672` | `fol=4,929,206`, 2 events | Narrative & catalyst | High-speed breaking crypto/macro alerts | High (live stream) | Main feed |
| 27 | `@CoinbaseMarkets` | `720487892670410753` | `fol=1,465,231`, 3 events | Narrative & catalyst | Exchange market & listing/research news | High (live stream) | Main feed |
| 28 | `@Polymarket` | `1261335549215989760` | `fol=2,100,593`, bio present, 5 events | Narrative & catalyst | Prediction market odds & event catalysts | High (live stream) | Main feed |
| 29 | `@PolymarketDevs` | `1965781090573893632` | `fol=23,355`, 1 event | Narrative & catalyst | Polymarket builder/trader ecosystem | Medium (live stream) | Main feed |
| 30 | `@Kalshi` | `1071484733543079936` | `fol=535,684`, 4 events | Narrative & catalyst | Regulated prediction market breaking news | High (live stream) | Main feed |
| 31 | `@WuBlockchain` | `111533746` | `fol=558,247`, 3 events | Narrative & catalyst | Crypto industry news & protocol updates | High (live stream) | Main feed |
| 32 | `@wublockchain12` | `1428246848301502464` | `fol=182,590`, 3 events | Narrative & catalyst | Chinese-language WuBlockchain feed | High (live stream) | Main feed |
| 33 | `@CoinDesk` | `1333467482` | `fol=4,057,365`, 3 events | Narrative & catalyst | Major crypto news outlet | High (live stream) | Main feed |
| 34 | `@Cointelegraph` | `2207129125` | `fol=2,923,018`, 1 event | Narrative & catalyst | Major crypto news outlet | High (live stream) | Main feed |
| 35 | `@DecryptMedia` | `993530753014054912` | `fol=228,165`, 1 event | Narrative & catalyst | Crypto news outlet | High (live stream) | Main feed |
| 36 | `@austingriffith` | `2024211` | `fol=69,624`, 3 events | On-chain researchers | On-chain developer/educator | Medium (live stream) | Main feed |
| 37 | `@ShytoshiKusama` | `1349928660136910851` | `fol=1,053,060`, 2 events | Narrative & catalyst | Shiba Inu ecosystem lead | Medium (live stream) | Main feed |
| 38 | `@farokh` | `3369243892` | `fol=445,439`, 2 events | General influencers | Crypto/NFT media personality | Medium (live stream) | Main feed |
| 39 | `@pete_rizzo_` | `341746855` | `fol=225,151`, 2 events | General influencers | Bitcoin/crypto news commentator | Medium (live stream) | Main feed |
| 40 | `@cb_doge` | `1389913567671975937` | `fol=1,899,614`, 3 events | General influencers | Doge/Elon-meme narrative amplifier | Medium (live stream) | Main feed |

#### D. Non-X Platform Accounts (from `watched-accounts` — already active)

| # | Handle (Platform) | Account ID / Key | Available Metadata | Classification | Reason for Selection | Evidence Quality | Feed Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 41 | `@ansem` (TikTok) | `trackId=d39d008d-...` | `state=armed`, `events=['upload','repost','live']` | Memecoin traders | Cross-platform TikTok tracking of Ansem | Medium (platform list) | Main feed (TikTok) |
| 42 | `@pump.fun` / `@pumpfun` (TikTok, YT) | YT `UCNhlTSfW69DtL6N-PRlqp0Q` | `state=armed` (TikTok); `name=Pumpfun` (YT) | Narrative & catalyst | Official Pump.fun multi-platform accounts | High (platform list) | Main feed (TikTok/YT) |
| 43 | `@solana` (TikTok, IG) | — | `state=armed` (TikTok) | Narrative & catalyst | Official Solana social channels | High (platform list) | Main feed (TikTok/IG) |
| 44 | `@official_bonk_inu` (IG) | — | `name=official_bonk_inu` | Narrative & catalyst | Official BONK Solana memecoin IG | Medium (platform list) | Main feed (IG) |
| 45 | `@RoaringKitty` (YouTube) | `UC0patpmwYbhcEUap0bTX3JQ` | `addedAt=2026-11-22T07:18:47Z` | Narrative & catalyst | High-impact retail/meme catalyst account | High (platform list) | Main feed (YouTube) |

---

## 4. Documented Account-Management Rules (`docs/accounts`)

From `https://docs.j7tracker.io/docs/accounts` (`llms-full.txt`):
- **Main feed:** Accounts J7 tracks for everyone; **0 slots**, already included in your feed.
- **`POST /api/accounts` (`{ handle }`):** Adds a **Custom** account using **1 slot** and starts tracking if nobody else was. If out of slots (`limit_reached` 403) *but* someone else already tracks the handle, it adds from the pool instead (`addedAsAvailable: true`, **0 slots**). If the handle is already in the main feed, it unhides it (`action: 'unhide'`, **0 slots**).
- **`POST /api/accounts/available` (`{ handles }`):** Adds **1 to 25,000** handles from `available.accounts`. **Free, never uses a slot.** Batch mode silently skips unavailable handles and returns `addedHandles`.
- **Slot Allocation & Costs:** Free slots scale with user deploys (`15+` deploys = 1 slot, `50+` = 2, `100+` = 3) plus purchased slots. Current account state: `custom.maxAccounts = 0`, `deployCount = 0` (`0` custom slots available).
- **Removal (`POST /api/remove-account`):** Frees a custom slot (`removed_custom`), removes an available copy (`removed_available`), or hides a main-feed account (`hidden`). If the last paying user removes a custom account, it leaves the pool immediately and J7 stops tracking it 1 hour later.
- **Feed Impact & Rate Limits:** Changes propagate to open Socket.IO feed connections within milliseconds without reconnecting. Rate limits: `GET /api/watched-accounts` = 30 / 10s (429 blocks 30s); `POST` account writes = 20 / 10s (429 blocks 45s), max 3 in-flight (429 `too_many_inflight`).

---

## 5. Phase S0 Event Reconciliation & `collector.py` Data Integrity Audit

### 5.1 Phase S0 Event Count Reconciliation (`922` vs `946`)

- `session_meta.json` `event_counts` sums to **`922` raw Socket.IO frames**: `1` `initialTweets` frame + `921` live event frames.
- `events.jsonl` contains **`946` JSONL records**: `collector.py` unpacks the single `initialTweets` frame (which contained `25` backlog tweet objects) into `25` individual JSONL lines (`25 + 921 = 946`).
- All `18` event types in `events.jsonl` reconcile identically with `session_meta.json` (`tweet_update: 246`, `ai_suggestion: 192`, `ai_suggestion_update: 192`, `tweet: 183`, `quoted_tweet: 54`, `initialTweets: 25` expanded from `1`, `following_update: 10`, `follow_about: 10`, `follow_scan: 10`, `tweet_deleted: 8`, `external_message: 7`, `unfollowing_update: 3`, `feed_groups_state: 1`, `status: 1`, `token_meta: 1`, `profile_spaces_update: 1`, `user_settings_changed: 1`, `profile_update: 1`).

### 5.2 `collector.py` Research Data Integrity Limitations (Audit Only — File Unmodified)

1. **Weak Base58 Address Validation (`_B58_RE`):** Matches any 32–44 character Base58-alphabet token containing at least one digit across the *entire* serialized JSON payload (`json.dumps(obj)`). It does not verify 32-byte Ed25519 decoded length or distinguish Solana mints from Twitter IDs, URL slugs, CDN hashes, or non-mint `pair` strings. Notably, `token_meta` contained mint `3QQQxazHaMb72d7N9iftT26vuk6A4Re31fYmkwA2pump`, while `sol_addresses` was `[]` on all `946` lines (confirming `extract_sol_addresses` / `sol_addresses` handling is not reliable as a mint filter).
2. **No Raw Payload Sanitization:** `_record()` writes `"payload": d` verbatim to `events.jsonl` without stripping or redacting potentially sensitive/oversized fields (e.g., `user_settings_changed` or user preference objects).
3. **Duplicate Event Recording:** `tweet` (`183`) and `tweet_update` (`246`) are appended as separate lines rather than deduplicated or merged by tweet `id`, inflating apparent message volume (`119` same-type duplicates and `245` cross-event copies in Phase S0).
4. **Heterogeneous Timestamp Accuracy:** `originating_ts` mixes epoch milliseconds, ISO-8601 strings, and missing `createdAt` fields across event types (`live_latency_s` reached `101.607s` across all live events vs `0.975s` for `tweet` events alone).
5. **Lack of Session Isolation:** `events.jsonl` is opened in append mode (`"a"`) with no `session_id` field or automatic rotation/truncation between runs.
6. **No Credential Renewal:** `J7TRACKER_JWT` (~12h TTL) is loaded once at startup with no `POST https://core.j7tracker.io/api/auth/refresh` (`__Host-j7_rt` cookie) renewal loop for multi-hour captures.

---

## 6. Assessment of `ai_suggestion` and `ai_suggestion_update`

- **Official Documentation Status:** **Undocumented.** Searching the entire `https://docs.j7tracker.io/llms-full.txt` (`125,440` bytes) yields **`0` occurrences** of `ai_suggestion` or `ai_suggestion_update`. There is no documented usage contract, SLA, or schema guarantee for these events.
- **Observed Payload Structure (from Phase S0 `events.jsonl`, `192` events each):**
  - `ai_suggestion`: `['tweet_url', 'prediction', 'ticker', 'ai_ticker', 'image_url', 'backup_suggestion', 'pair', 'tweet_id']`.
  - `ai_suggestion_update`: `['tweet_id', 'coins']`, where `coins` is a tabular structure (`cols`: `['mint', 'name', 'symbol', 'marketCapUsd', 'liquidityUsd', 'holders', 'createdAt', 'platform', 'badge', 'volume1hUsd', 'quote', 'tweetLink', 'otc']`, `rows`, `badges`, `quotes`).
- **Recommendation:** Treat `ai_suggestion` and `ai_suggestion_update` as undocumented, experimental feed-enrichment frames; do not build production dependencies on them without an official J7Tracker contract.
