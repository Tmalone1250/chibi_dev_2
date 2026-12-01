"""Shadow candidate outcome tracker (1m, 5m, 15m, 30m, MFE, MAE)."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Optional

import httpx

from chibi.clients.dexscreener import fetch_dexscreener_pairs_batched, select_best_solana_pair
from chibi.config import AgentConfig
from chibi.storage.database import AgentDatabase, utc_now

logger = logging.getLogger("chibi.lanes.outcomes")

MAX_TRACKED_OUTCOMES = 90
DEDUP_WINDOW_SECONDS = 900.0
FINALIZE_AFTER_SECONDS = 1800.0
OUTCOME_POLL_INTERVAL_SECONDS = 60.0


class OutcomeTracker:
    """In-memory bounded forward price tracker flushing to DuckDB candidate_outcomes."""

    def __init__(self, db: AgentDatabase) -> None:
        self._db = db
        self._active: dict[str, dict[str, Any]] = {}
        self._last_seen_by_mint: dict[str, float] = {}

    def record_candidate(
        self,
        *,
        mint: str,
        symbol: str = "",
        source: str = "SCANNER",
        decision: str = "WATCH",
        decision_reason: str = "",
        strategy: str = "",
        entry_price_usd: Optional[float] = None,
        entry_mc_usd: Optional[float] = None,
        entry_liq_usd: Optional[float] = None,
        breakout_score: Optional[int] = None,
        breakout_state: Optional[str] = None,
        leg2_score: Optional[float] = None,
        vamp_score: Optional[float] = None,
        rsi: Optional[float] = None,
        whale_sol_flow: Optional[float] = None,
        triggering_wallet: Optional[str] = None,
    ) -> Optional[str]:
        now_ts = time.time()
        last = self._last_seen_by_mint.get(mint, 0.0)
        if (now_ts - last) < DEDUP_WINDOW_SECONDS:
            return None

        if len(self._active) >= MAX_TRACKED_OUTCOMES:
            oldest_id = min(self._active.items(), key=lambda kv: kv[1]["_ts"])[0]
            oldest = self._active.pop(oldest_id)
            oldest["finalized"] = True
            self._db.upsert_candidate_outcome(oldest)

        oid = f"out-{uuid.uuid4().hex[:12]}"
        rec: dict[str, Any] = {
            "id": oid,
            "mint": mint,
            "symbol": symbol,
            "source": source,
            "discovered_at": utc_now().isoformat(),
            "decision": decision,
            "decision_reason": decision_reason,
            "strategy": strategy,
            "entry_price_usd": entry_price_usd,
            "entry_mc_usd": entry_mc_usd,
            "entry_liq_usd": entry_liq_usd,
            "breakout_score": breakout_score,
            "breakout_state": breakout_state,
            "leg2_score": leg2_score,
            "vamp_score": vamp_score,
            "rsi": rsi,
            "whale_sol_flow": whale_sol_flow,
            "triggering_wallet": triggering_wallet,
            "price_1m_pct": None,
            "price_5m_pct": None,
            "price_15m_pct": None,
            "price_30m_pct": None,
            "mfe_pct": None,
            "mae_pct": None,
            "finalized": False,
            "_ts": now_ts,
        }
        self._active[oid] = rec
        self._last_seen_by_mint[mint] = now_ts
        self._db.upsert_candidate_outcome(rec)
        return oid

    async def poll_once(self, config: AgentConfig, http_client: httpx.AsyncClient) -> int:
        if not self._active:
            return 0
        mints = list({r["mint"] for r in self._active.values()})
        pairs = await fetch_dexscreener_pairs_batched(http_client, config, mints)
        now_ts = time.time()
        updated = 0
        to_finalize: list[str] = []

        for oid, rec in list(self._active.items()):
            pair = select_best_solana_pair(pairs, rec["mint"])
            if pair:
                price = float(pair.get("priceUsd") or 0.0)
                if price > 0:
                    if not rec.get("entry_price_usd"):
                        rec["entry_price_usd"] = price
                        rec["entry_mc_usd"] = float(pair.get("marketCap") or pair.get("fdv") or 0.0)
                        rec["entry_liq_usd"] = float((pair.get("liquidity") or {}).get("usd") or 0.0)
                    entry_p = float(rec["entry_price_usd"])
                    pct = round(((price - entry_p) / entry_p) * 100.0, 2)
                    elapsed = now_ts - float(rec["_ts"])

                    rec["mfe_pct"] = pct if rec["mfe_pct"] is None else max(float(rec["mfe_pct"]), pct)
                    rec["mae_pct"] = pct if rec["mae_pct"] is None else min(float(rec["mae_pct"]), pct)
                    if elapsed >= 60 and rec["price_1m_pct"] is None:
                        rec["price_1m_pct"] = pct
                    if elapsed >= 300 and rec["price_5m_pct"] is None:
                        rec["price_5m_pct"] = pct
                    if elapsed >= 900 and rec["price_15m_pct"] is None:
                        rec["price_15m_pct"] = pct
                    if elapsed >= FINALIZE_AFTER_SECONDS:
                        rec["price_30m_pct"] = pct
                        rec["finalized"] = True
                        to_finalize.append(oid)
                    self._db.upsert_candidate_outcome(rec)
                    updated += 1
            elif (now_ts - float(rec["_ts"])) >= FINALIZE_AFTER_SECONDS:
                rec["finalized"] = True
                self._db.upsert_candidate_outcome(rec)
                to_finalize.append(oid)

        for oid in to_finalize:
            self._active.pop(oid, None)
        return updated


async def run_outcome_tracker_loop(
    tracker: OutcomeTracker,
    config: AgentConfig,
    http_client: httpx.AsyncClient,
) -> None:
    while True:
        try:
            await tracker.poll_once(config, http_client)
        except Exception as exc:
            logger.debug("Outcome tracker poll error: %s", exc)
        await asyncio.sleep(OUTCOME_POLL_INTERVAL_SECONDS)
