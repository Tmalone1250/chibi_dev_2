"""DexScreener discovery, batched token pair lookup, and strict pinned-pool selection."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import httpx

from chibi.config import TerminalConfig
from chibi.domain.models import CandidateToken
from chibi.domain.pool_identity import is_valid_pool_address

logger = logging.getLogger("chibi.clients.dexscreener")

DEXSCREENER_CHUNK_SIZE = 30


async def fetch_dexscreener_discovery_mints(
    client: httpx.AsyncClient,
    config: TerminalConfig,
) -> tuple[list[str], dict[str, float]]:
    """Fetch trending Solana mints from DexScreener boosts/profiles/takeovers."""
    base = config.DEXSCREENER_BASE_URL.rstrip("/")
    endpoints = [
        f"{base}/token-boosts/latest/v1",
        f"{base}/token-boosts/top/v1",
        f"{base}/token-profiles/latest/v1",
        f"{base}/community-takeovers/latest/v1",
    ]
    mints: list[str] = []
    seen: set[str] = set()
    boosts: dict[str, float] = {}

    for url in endpoints:
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code != 200:
                continue
            payload = resp.json()
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if str(item.get("chainId") or "").lower() != "solana":
                    continue
                mint = str(item.get("tokenAddress") or "").strip()
                if not mint:
                    continue
                amt = float(item.get("totalAmount") or item.get("amount") or 0.0)
                if amt > boosts.get(mint, 0.0):
                    boosts[mint] = amt
                if mint not in seen:
                    seen.add(mint)
                    mints.append(mint)
        except Exception as exc:
            logger.debug("DexScreener discovery %s error: %s", url, exc)
    return mints, boosts


async def fetch_dexscreener_pairs_batched(
    client: httpx.AsyncClient,
    config: TerminalConfig,
    mints: list[str],
) -> list[dict[str, Any]]:
    """Fetch Solana pairs for mints in chunks of 30 from /tokens/v1/solana/{csv}."""
    base = config.DEXSCREENER_BASE_URL.rstrip("/")
    unique_mints = list(dict.fromkeys(m.strip() for m in mints if m and m.strip()))
    pairs: list[dict[str, Any]] = []
    for i in range(0, len(unique_mints), DEXSCREENER_CHUNK_SIZE):
        chunk = unique_mints[i : i + DEXSCREENER_CHUNK_SIZE]
        url = f"{base}/tokens/v1/solana/{','.join(chunk)}"
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code != 200:
                continue
            data = resp.json()
            if isinstance(data, list):
                pairs.extend(p for p in data if isinstance(p, dict))
            elif isinstance(data, dict) and isinstance(data.get("pairs"), list):
                pairs.extend(p for p in data["pairs"] if isinstance(p, dict))
        except Exception as exc:
            logger.debug("DexScreener batch fetch error: %s", exc)
    return pairs


async def fetch_dexscreener_pair_by_address(
    client: httpx.AsyncClient,
    config: TerminalConfig,
    pair_address: str,
) -> Optional[dict[str, Any]]:
    """Fallback lookup by Solana pair address via /latest/dex/pairs/solana/{pair}."""
    base = config.DEXSCREENER_BASE_URL.rstrip("/")
    url = f"{base}/latest/dex/pairs/solana/{pair_address}"
    try:
        resp = await client.get(url, timeout=10.0)
        if resp.status_code != 200:
            return None
        data = resp.json()
        pairs = data.get("pairs") if isinstance(data, dict) else None
        if isinstance(pairs, list) and pairs and isinstance(pairs[0], dict):
            return pairs[0]
    except Exception:
        pass
    return None


def select_best_solana_pair(pairs: list[dict[str, Any]], mint: str) -> Optional[dict[str, Any]]:
    """Pick the highest-liquidity Solana pair for a mint."""
    matching = [
        p
        for p in pairs
        if str(p.get("chainId") or "").lower() == "solana"
        and str((p.get("baseToken") or {}).get("address") or "").strip() == mint
    ]
    if not matching:
        return None
    return max(matching, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0))


def select_pinned_dexscreener_pair(
    pairs: list[dict[str, Any]],
    *,
    mint: str,
    pair_address: Optional[str],
) -> tuple[Optional[dict[str, Any]], str]:
    """Strictly match (pairAddress, baseToken.address) without substituting other pools."""
    if not is_valid_pool_address(pair_address, mint):
        return None, "UNKNOWN_POOL_IDENTITY"
    assert pair_address is not None
    target_pair = pair_address.strip()

    if not pairs:
        return None, "POOL_UNAVAILABLE"

    for p in pairs:
        if str(p.get("pairAddress") or "").strip() == target_pair:
            base_addr = str((p.get("baseToken") or {}).get("address") or "").strip()
            if base_addr != mint:
                return None, "MISMATCHED_MINT"
            liq = float((p.get("liquidity") or {}).get("usd") or 0.0)
            if liq <= 0:
                return p, "ZERO_LIQUIDITY"
            txns_m5 = (p.get("txns") or {}).get("m5")
            if not isinstance(txns_m5, dict):
                return p, "INCOMPLETE_DATA"
            return p, "MATCHED"

    # Check if mint exists on another pool (migrated/mismatched)
    if any(str((p.get("baseToken") or {}).get("address") or "").strip() == mint for p in pairs):
        return None, "POOL_MIGRATED_OR_MISSING"
    return None, "MISMATCHED_PAIR"


def pair_to_candidate(
    pair: dict[str, Any],
    *,
    discovery_source: str = "DEXSCREENER",
    boost_amount: float = 0.0,
    now_ts: Optional[float] = None,
) -> CandidateToken:
    """Convert a DexScreener pair dict into a typed CandidateToken."""
    now = time.time() if now_ts is None else now_ts
    base_token = pair.get("baseToken") or {}
    mint = str(base_token.get("address") or "").strip()
    symbol = str(base_token.get("symbol") or "UNKNOWN").strip()
    name = str(base_token.get("name") or symbol).strip()

    txns = pair.get("txns") or {}
    m5 = txns.get("m5") or {}
    h1 = txns.get("h1") or {}
    vol = pair.get("volume") or {}
    pc = pair.get("priceChange") or {}
    liq = pair.get("liquidity") or {}

    created_ms = pair.get("pairCreatedAt")
    age_sec = max(0.0, now - (float(created_ms) / 1000.0)) if created_ms else 0.0

    price_native_raw = pair.get("priceNative")
    try:
        price_native = float(price_native_raw) if price_native_raw is not None else None
    except (TypeError, ValueError):
        price_native = None

    return CandidateToken(
        mint=mint,
        symbol=symbol,
        name=name,
        pair_address=str(pair.get("pairAddress") or "").strip(),
        dex_id=str(pair.get("dexId") or "").strip(),
        price_usd=float(pair.get("priceUsd") or 0.0),
        price_native=price_native,
        market_cap_usd=float(pair.get("marketCap") or pair.get("fdv") or 0.0),
        liquidity_usd=float(liq.get("usd") or 0.0),
        volume_5m_usd=float(vol.get("m5") or 0.0),
        volume_1h_usd=float(vol.get("h1") or 0.0),
        buys_5m=int(m5.get("buys") or 0),
        sells_5m=int(m5.get("sells") or 0),
        buys_1h=int(h1.get("buys") or 0),
        sells_1h=int(h1.get("sells") or 0),
        price_change_5m_pct=float(pc.get("m5") or 0.0),
        price_change_1h_pct=float(pc.get("h1") or 0.0),
        pair_age_seconds=round(age_sec, 1),
        boost_amount=float(boost_amount),
        discovery_source=discovery_source,
    )
