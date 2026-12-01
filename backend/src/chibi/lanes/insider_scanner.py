"""Pre-breakout Insider Scanner using DexScreener + GeckoTerminal + Helius SWAP pagination."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

from chibi.clients.dexscreener import (
    fetch_dexscreener_pair_by_address,
    fetch_dexscreener_pairs_batched,
    select_best_solana_pair,
)
from chibi.clients.geckoterminal import parse_gecko_ohlcv_payload
from chibi.clients.helius import IGNORED_BASE_MINTS, HeliusClient, estimate_sol_flow
from chibi.config import AgentConfig

POST_BREAKOUT_BUFFER_SECONDS = 120
MAX_CANDIDATES_RETURNED = 25


class InsiderScanRequest(BaseModel):
    mint: str = Field(..., min_length=10)
    breakout_ts: Optional[int] = None
    lookback_mins: int = Field(default=30, ge=1, le=240)
    min_sol: float = Field(default=1.0, gt=0.0)


async def run_insider_scan(
    req: InsiderScanRequest,
    *,
    config: AgentConfig,
    http_client: httpx.AsyncClient,
    helius: HeliusClient,
) -> dict[str, Any]:
    target = req.mint.strip()
    if not target:
        raise ValueError("mint or pool address is required")

    # 1. Resolve pool & symbol via DexScreener
    pairs = await fetch_dexscreener_pairs_batched(http_client, config, [target])
    pair = select_best_solana_pair(pairs, target)
    if pair is None:
        pair = await fetch_dexscreener_pair_by_address(http_client, config, target)
    if pair is None:
        raise ValueError(f"Could not resolve Solana pool for {target}")

    resolved_mint = str((pair.get("baseToken") or {}).get("address") or target).strip()
    symbol = str((pair.get("baseToken") or {}).get("symbol") or "UNKNOWN").strip()
    pool_address = str(pair.get("pairAddress") or "").strip()
    if not pool_address:
        raise ValueError("Resolved DexScreener pair has no pairAddress")

    # 2. Breakout timestamp (auto-detect highest-volume green 5m candle if omitted)
    breakout_ts = int(req.breakout_ts) if (req.breakout_ts and req.breakout_ts > 0) else 0
    if breakout_ts <= 0:
        url = (
            f"{config.GECKOTERMINAL_BASE_URL.rstrip('/')}"
            f"/networks/solana/pools/{pool_address}/ohlcv/minute?aggregate=5&limit=48&currency=usd"
        )
        try:
            resp = await http_client.get(url, timeout=10.0)
            if resp.status_code == 200:
                candles = parse_gecko_ohlcv_payload(resp.json())
                greens = [c for c in candles if c.close >= c.open]
                pool_c = greens or candles
                if pool_c:
                    best = max(pool_c, key=lambda c: (c.volume, c.timestamp))
                    breakout_ts = int(best.timestamp)
        except Exception:
            pass
    if breakout_ts <= 0:
        breakout_ts = int(time.time())

    # 3. Scan Helius SWAP transactions in [breakout_ts - lookback, breakout_ts + 120s]
    gte_time = breakout_ts - (req.lookback_mins * 60)
    lte_time = breakout_ts + POST_BREAKOUT_BUFFER_SECONDS
    txs, pages_scanned = await helius.fetch_pool_swaps(
        http_client,
        pool_address=pool_address,
        gte_time=gte_time,
        lte_time=lte_time,
    )

    roster = set(await helius.fetch_tracked_wallets(http_client))
    by_wallet: dict[str, dict[str, Any]] = {}

    for tx in txs:
        if str(tx.get("type") or "").upper() != "SWAP":
            continue
        buyer = str(tx.get("feePayer") or "").strip()
        if not buyer or buyer == pool_address or buyer in IGNORED_BASE_MINTS:
            continue
        net_tok = 0.0
        for tt in tx.get("tokenTransfers") or []:
            if not isinstance(tt, dict) or tt.get("mint") != resolved_mint:
                continue
            amt = float(tt.get("tokenAmount") or 0.0)
            if tt.get("toUserAccount") == buyer:
                net_tok += amt
            if tt.get("fromUserAccount") == buyer:
                net_tok -= amt
        if net_tok <= 0:
            continue
        sol_spent = estimate_sol_flow(tx, buyer, "BUY")
        if sol_spent < req.min_sol:
            continue
        ts = int(tx.get("timestamp") or breakout_ts)
        entry = by_wallet.get(buyer)
        if entry is None:
            by_wallet[buyer] = {"wallet": buyer, "total_sol_spent": sol_spent, "buy_count": 1, "first_buy_ts": ts}
        else:
            entry["total_sol_spent"] += sol_spent
            entry["buy_count"] += 1
            entry["first_buy_ts"] = min(entry["first_buy_ts"], ts)

    ordered = sorted(
        by_wallet.values(),
        key=lambda x: (x["first_buy_ts"], -x["total_sol_spent"]),
    )
    candidates = [
        {
            "wallet": item["wallet"],
            "wallet_label": config.resolve_wallet_label(item["wallet"]),
            "total_sol_spent": round(item["total_sol_spent"], 4),
            "buy_count": item["buy_count"],
            "first_buy_ts": item["first_buy_ts"],
            "first_buy_utc": datetime.fromtimestamp(item["first_buy_ts"], tz=timezone.utc).isoformat(),
            "mins_before_breakout": round((breakout_ts - item["first_buy_ts"]) / 60.0, 2),
            "already_in_roster": item["wallet"] in roster,
            "gmgn_url": f"https://gmgn.ai/sol/address/{item['wallet']}",
            "solscan_url": f"https://solscan.io/account/{item['wallet']}",
        }
        for item in ordered[:MAX_CANDIDATES_RETURNED]
    ]

    return {
        "mint": resolved_mint,
        "symbol": symbol,
        "pool_address": pool_address,
        "breakout_ts": breakout_ts,
        "breakout_utc": datetime.fromtimestamp(breakout_ts, tz=timezone.utc).isoformat(),
        "lookback_mins": req.lookback_mins,
        "min_sol": req.min_sol,
        "pages_scanned": pages_scanned,
        "total_candidates": len(by_wallet),
        "candidates": candidates,
    }
