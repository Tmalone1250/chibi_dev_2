# J7Tracker API Feasibility Audit & Social Feed Exploration

**Date:** 2026-12-03 | **Environment:** `j7tracker-research/` (isolated `.venv`, Python 3.14, `python-socketio 5.19.0`) | **Scope:** Read-only research audit; zero CHIBI backend/DB/config changes, zero trades, zero commits.

**Evidence Classification:**
- **Documented:** Verified in `https://docs.j7tracker.io/docs/*` and `llms-full.txt`.
- **Experimentally verified:** Directly observed via authenticated REST (`core.j7tracker.io`) and 10-minute Socket.IO capture (`dfw.j7tracker.io`, `21:30:21Z–21:40:21Z`).
- **Unobserved:** Documented or queried features not seen in the 10-minute window.
- **Assumed / Unresolved:** Requires further testing or account-tier changes.

---

## 1. Environment, Git Hygiene & Authentication

- **Git isolation (Verified):** `j7tracker-research/.gitignore` excludes `.env` and `.venv/`. `git ls-files j7tracker-research` returned empty (no credentials or venv tracked). Raw event captures were written exclusively to `/tmp/j7_capture/` outside the Git repository.
- **Credential check (Verified):** `J7TRACKER_JWT` is present in `j7tracker-research/.env` (never printed or logged).
- **HTTP Health & Auth (Verified):**
  - `GET https://dfw.j7tracker.io/api/health` -> `200 OK` (`host_id: "dallas-server-io"`, `region: "na-central"`, `role: "replica"`).
  - `GET https://core.j7tracker.io/api/watched-accounts` with `Authorization: Bearer <jwt>` -> `200 OK`.
  - Socket.IO v4 (`https://dfw.j7tracker.io`, `transports=["websocket"]`, `auth={"token": jwt}` + `emit("user_connected", jwt)`) -> **connected cleanly**, `1` connect, `0` connect errors, `0` auth errors, `0` mid-session disconnects over `600s`. *(Note: sandbox `HTTP_PROXY`/`HTTPS_PROXY` env vars must be unset for WebSocket upgrade.)*

---

## 2. Watched-Account Inventory (`GET /api/watched-accounts`, Read-Only)

| Category | Count | Limit / Quota | Notes & Sample Handles |
|---|---:|---:|---|
| **X Main Feed (`x`)** | `1,493` | `1,500` (`7` remaining) | News/macro/tech/crypto media & KOLs (e.g., `CNBC`, `FirstSquawk`, `CoinDesk`, `OpenAIDevs`, `BitcoinMagazine`) |
| **X Custom (`custom`)** | `0` | `0` slots (`deployCount: 0`) | Requires `15+` J7Tracker deploys for free slots or purchased slots |
| **X Available Pool (`available`)** | `10,420` | Pool (free to add) | Accounts other users pay to track; not added to this account (`availableAccounts: 0`) |
| **X Hidden (`hidden`)** | `0` | — | `noAutoAddMainFeed: false` |
| **Truth Social (`truth`)** | `6` | `current: 6` | `devinnunes`, `donaldjtrumpjr`, `realdonaldtrump`, `trump`, `truthsocial`, `whitehouse` |
| **Instagram (`ig`)** | `63` | `65` | `a16z`, `apple`, `binance`, `changpengzhao`, `chatgpt`, `claudeai`, `pubity`, etc. |
| **Binance Square (`bsq`)** | `8` | `30` | `binance_angels`, `binancecn`, `binancesquarecn`, `binancewallet`, `cz`, `heyi`, `richardteng` |
| **TikTok (`tiktok`)** | `13` | `15` | `ansem`, `binance`, `elonmusk`, `fomo`, `mrbeast`, `pump.fun`, `pumpfun`, etc. |
| **YouTube (`youtube`)** | `12` | `15` | `RoaringKitty`, `pumpfun`, `BinanceYoutube`, `Coinbase`, `OpenAI`, `anthropic-ai`, etc. |

---

## 3. Ten-Minute Feed Observation & Quantitative Statistics

**Session window:** `2026-12-03T21:30:21.67Z` -> `21:40:21.95Z` (`600s`).
**Backlog separation:** `initialTweets` delivered `25` backlog items on connect (`is_backlog=True`), excluded from all live latency and rate calculations.

| Metric | Value | Notes |
|---|---:|---|
| **Total raw Socket.IO frames** | `922` | `1` `initialTweets` frame + `921` live frames |
| **Total expanded item records** | `946` | `25` backlog + `921` live |
| **Live events by documented type** | `tweet_update`: `246`, `tweet`: `183`, `quoted_tweet`: `54`, `following_update`: `10`, `follow_scan`: `10`, `tweet_deleted`: `8`, `external_message`: `7`, `unfollowing_update`: `3`, `token_meta`: `1`, `profile_update`: `1` | `affiliated_update` & `unaffiliated_update`: `0` observed |
| **Live unrecognized events (`sio.on("*")`)** | `ai_suggestion`: `192`, `ai_suggestion_update`: `192`, `follow_about`: `10`, `feed_groups_state`: `1`, `status`: `1`, `profile_spaces_update`: `1`, `user_settings_changed`: `1` | Undocumented internal UI/deploy-suggestion events |
| **Live items by platform** | `x`: `515`, `INSTAGRAM`: `6`, `TRUTH SOCIAL`: `1`, `unknown` (non-post/ai_suggestion): `399` | `bsq`, `tiktok`, `youtube`: `0` in this 10m window |
| **Unique live sources** | `122` | Predominantly breaking news/macro/tech (`CNBC`, `FirstSquawk`, `CoinDesk`, `pubity`, etc.) |
| **Events with Solana mints (all)** | `134` (`2,669` unique mints) | `133` were `ai_suggestion_update` / `token_meta` pair-matching cards, **not** caller posts |
| **Social posts with Solana mints** | **`1 / 436`** (`0.23%`) | `OpenAIDevs` retweet enriched with `tokenMeta` (`3QQQxazH...pump`), **not** a trading call |
| **Potential actionable trading calls** | **`0`** | No explicit "buy this CA" alpha calls observed in main feed |
| **Duplicate / multi-copy events** | `119` same-type dupes; `245` extra `tweet`/`tweet_update` copies | Expected per docs: fast `tweet` followed by hydrated `tweet_update`s keyed on `id` |
| **Live delivery latency (`tweet` only, `n=183`)** | Min `0.116s`, **Median `0.230s`**, **p95 `0.372s`**, Max `0.975s` | Measured as `received_epoch - createdAt` on live `tweet` events |
| **Live delivery latency (all valid live, `n=437`)** | Min `0.116s`, **Median `0.318s`**, **p95 `0.978s`**, Max `101.607s` | Tail driven by `external_message` / `tweet_update` hydration delays |
| **Errors / disconnects** | `0` auth errors, `0` connect errors, `0` mid-session drops | `1` expected disconnect at `600s` shutdown |

---

## 4. Specific Investigations: Telegram, AlphaWire, `token_meta`, & Signal Sources

### Telegram Availability Verdict
- **Documented:** **Not supported.** `WatchedAccountsResponse` only defines `x`, `truth`, `ig`, `bsq`, `tiktok`, `youtube`, `custom`, `available`, and `hidden`. `SocialPost` (`external_message`) only covers Truth Social, Instagram, TikTok, YouTube, and Binance Square.
- **Experimentally verified:** **0 Telegram channel messages** arrived in `external_message` or any unrecognized event during the 10-minute session (the 7 `"telegram"` string matches in the capture were X profile bios/tweet text mentioning `t.me/`).
- **Custom Telegram subscriptions:** **Not supported** via documented APIs.

### AlphaWire Availability Verdict
- **Documented:** **Not documented** in `docs.j7tracker.io` (`llms-full.txt` has 0 mentions of AlphaWire).
- **Experimentally verified:** **0 AlphaWire events** or `WebhookCard`s (`isWebhook: true`) arrived during the 10-minute session. Availability cannot be confirmed through documented interfaces.

### `token_meta` Correlation & Behavior
- Observed `1` `token_meta` event (`id="2128603541279318474"`, `mint="3QQQxazHaMb72d7N9iftT26vuk6A4Re31fYmkwA2pump"`, `symbol="PETS"`, `name="Codex Pets"`, `marketCapUsd=3858.36`, `market="pumpfun-amm"`, `at=1796333606829`, `provider="p_v1"`).
- **Correlation:** Arrived `146ms` after the originating `tweet` (`OpenAIDevs` at `21:33:26.695Z`) and `111ms` after `tweet_update` (`21:33:26.730Z`), keyed on the same post `id`.
- **Interpretation:** `token_meta` represents a freshly matched/deployed meme token triggered by the post (often sub-`$5K` MC on `pumpfun-amm`), **not** an endorsement by the post author.

### Signal Source Inventory (Main Feed)
- **News / Narrative Catalysts (`FirstSquawk`, `CNBC`, `OpenAIDevs`, `pubity`):** High speed (`~230ms` median), useful as **catalyst/narrative context**, not direct CA calls.
- **Automated Token-Deploy Suggestions (`ai_suggestion` / `ai_suggestion_update`, `192` each):** Internal J7Tracker ticker/pair suggestions (e.g., `USATODAY` tweet -> `ticker: "JH"`, `ai_ticker: "JENSEN"` + matching existing mints). High noise (`2,669` mints); **not** caller signals.
- **Explicit Alpha-Caller Posts:** `0` observed on the default main feed. Accessing alpha callers requires adding handles from the `10,420` `available` pool or using `custom` slots.

---

## 5. Representative Sanitized Payloads

- **`tweet`:**
  ```json
  {"id": "2128602772509786252", "createdAt": 1796333423150, "author": {"id": "3295423333", "handle": "FirstSquawk", "verified": true, "followersCount": 582670}, "type": "TWEET", "text": "CANADA'S PM CARNEY: ANY CHINESE AUTOMAKER SEEKING TO OPERATE IN CANADA WOULD HAVE TO FOLLOW HIGH LABOR STANDARDS."}
  ```
- **`external_message` (Instagram):**
  ```json
  {"id": "4044260336397825707", "createdAt": "2026-12-03T21:30:22Z", "type": "EXTERNAL", "source": "external", "isInstagram": true, "platform": "INSTAGRAM", "instagramPostType": "STORY"}
  ```
- **`token_meta`:**
  ```json
  {"id": "2128603541279318474", "mint": "3QQQxazHaMb72d7N9iftT26vuk6A4Re31fYmkwA2pump", "tokenMeta": {"symbol": "PETS", "name": "Codex Pets", "marketCapUsd": 3858.36, "marketCapSol": 55.87, "market": "pumpfun-amm", "at": 1796333606829}, "provider": "p_v1"}
  ```
- **`ai_suggestion` (unrecognized):**
  ```json
  {"tweet_url": "https://twitter.com/USATODAY/status/2128602764397760518", "prediction": "Jensen Huang", "ticker": "JH", "ai_ticker": "JENSEN", "backup_suggestion": false, "pair": "NVDA", "tweet_id": "2128602764397760518"}
  ```

---

## 6. Integration Requirements, Limitations & `SOCIAL_SIGNAL_ENTRY` Recommendations

- **Integration Requirements:** Supervised async `python-socketio` v4 client (`transports=["websocket"]`), `12h` JWT refresh (`POST https://core.j7tracker.io/api/auth/refresh`), `id`-based deduplication/merge (`tweet` + `tweet_update`, never overwriting non-empty fields with empty ones), and keeping `J7TRACKER_JWT` strictly in backend `.env`.
- **Technical Limitations:**
  1. **No Telegram or AlphaWire** via documented APIs.
  2. **Main feed is news-heavy, not caller-heavy:** Explicit CA calls are near-zero unless curated caller handles are added from `available` (`10,420` pool).
  3. **Token-meta / `ai_suggestion` traps:** Mints attached by J7Tracker's matcher (`$3.8K` MC new deploys) carry extreme rug/zero-liquidity risk and must **not** be treated as caller endorsements.
- **Recommendations for a Future Paper-Only `SOCIAL_SIGNAL_ENTRY` Experiment:**
  1. **Use J7Tracker as a discovery/catalyst feed, never a standalone buy trigger:** Require all existing CHIBI safety checks (`RugCheck` + `Jupiter Shield`), `$10,000+` liquidity, and `1.5%` entry price impact cap.
  2. **Separate signal classes:** Distinguish (a) curated X caller handles from `available` posting an explicit CA vs. (b) breaking news catalysts (`FirstSquawk`/`CNBC`) paired with Birdeye/DexScreener early-expansion confirmation. Ignore `ai_suggestion` mint lists by default.
  3. **Measure before trusting:** Log `source_handle`, `post_id`, `post_created_at`, `received_at`, and forward `+5m/+15m/+30m` returns per source handle in `research/telemetry.duckdb` before assigning any caller credibility.
