"""Optional budgeted X (TwitterAPI.io) discovery worker with Solana mint extraction."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from chibi.config import AgentConfig
from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID, USDC_MINT, USDT_MINT, WSOL_MINT
from chibi.storage.database import AgentDatabase, utc_now

logger = logging.getLogger("chibi.lanes.x_discovery")

IGNORED_MINTS = frozenset({WSOL_MINT, USDC_MINT, USDT_MINT, SYSTEM_PROGRAM_ID})
_PUMP_RE = re.compile(r"pump\.fun/(?:coin/)?([1-9A-HJ-NP-Za-km-z]{32,44})")
_DEX_RE = re.compile(r"dexscreener\.com/solana/([1-9A-HJ-NP-Za-km-z]{32,44})")
_B58_RE = re.compile(r"\b([1-9A-HJ-NP-Za-km-z]{32,44})\b")


def extract_solana_mints(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for pat in (_PUMP_RE, _DEX_RE, _B58_RE):
        for match in pat.findall(text or ""):
            if match in seen or match in IGNORED_MINTS:
                continue
            if not any(ch.isdigit() for ch in match):
                continue
            seen.add(match)
            found.append(match)
    return found


async def poll_x_once(
    config: AgentConfig,
    db: AgentDatabase,
    http_client: httpx.AsyncClient,
) -> int:
    if not config.ENABLE_X_DISCOVERY or not config.TWITTERAPI_IO_KEY.strip():
        return 0
    now_dt = utc_now()
    if db.count_x_tweets_today(now=now_dt) >= config.X_DAILY_TWEET_CAP:
        return 0

    headers = {"X-API-Key": config.TWITTERAPI_IO_KEY.strip()}
    base = config.TWITTERAPI_IO_BASE_URL.rstrip("/")
    since_dt = now_dt - timedelta(minutes=max(10.0, config.X_POLL_INTERVAL_MINUTES))
    tweets: list[dict[str, Any]] = []

    for list_id in config.x_list_ids_list():
        try:
            resp = await http_client.get(
                f"{base}/twitter/list/tweets",
                params={"listId": list_id, "includeReplies": "false", "sinceTime": int(since_dt.timestamp())},
                headers=headers,
                timeout=10.0,
            )
            if resp.status_code in (401, 402, 429):
                return 0
            if resp.status_code == 200:
                tweets.extend((resp.json() or {}).get("tweets") or [])
        except Exception as exc:
            logger.debug("X list poll error: %s", exc)

    if config.X_SEARCH_QUERY.strip() and (db.count_x_tweets_today(now=now_dt) + len(tweets)) < config.X_DAILY_TWEET_CAP:
        since_str = since_dt.strftime("%Y-%m-%d_%H:%M:%S_UTC")
        try:
            resp = await http_client.get(
                f"{base}/twitter/tweet/advanced_search",
                params={"query": f"{config.X_SEARCH_QUERY} since:{since_str}", "queryType": "Latest"},
                headers=headers,
                timeout=10.0,
            )
            if resp.status_code == 200:
                tweets.extend((resp.json() or {}).get("tweets") or [])
        except Exception as exc:
            logger.debug("X search poll error: %s", exc)

    by_mint: dict[str, list[dict[str, Any]]] = {}
    recorded = 0
    for tw in tweets:
        if not isinstance(tw, dict):
            continue
        tid = str(tw.get("id") or "").strip()
        text = str(tw.get("text") or "")
        if not tid:
            continue
        mints = extract_solana_mints(text)
        author = tw.get("author") or {}
        uname = str(author.get("userName") or author.get("username") or "")
        followers = int(author.get("followers") or 0)
        likes = int(tw.get("likeCount") or 0)
        retweets = int(tw.get("retweetCount") or 0)
        if db.record_x_tweet(
            tweet_id=tid,
            author_username=uname,
            author_followers=followers,
            like_count=likes,
            text=text,
            extracted_mints=mints,
            now=now_dt,
        ):
            recorded += 1
            for m in mints:
                by_mint.setdefault(m, []).append(
                    {"author": uname, "likes": likes, "retweets": retweets, "text": text[:200]}
                )

    for mint, items in by_mint.items():
        snippets = sorted(items, key=lambda x: x["likes"] + x["retweets"], reverse=True)[:5]
        db.upsert_social_signal(
            mint=mint,
            mention_count=len(items),
            unique_authors=len({x["author"] for x in items if x["author"]}),
            total_likes=sum(x["likes"] for x in items),
            top_snippets=snippets,
            last_seen_utc=now_dt.isoformat(),
        )

    db.set_x_last_poll_utc(now_dt.isoformat())
    return recorded


async def run_x_discovery_loop(
    config: AgentConfig,
    db: AgentDatabase,
    http_client: httpx.AsyncClient,
) -> None:
    while True:
        try:
            await poll_x_once(config, db, http_client)
        except Exception as exc:
            logger.warning("X discovery tick error: %s", exc)
        await asyncio.sleep(max(60.0, config.X_POLL_INTERVAL_MINUTES * 60.0))
