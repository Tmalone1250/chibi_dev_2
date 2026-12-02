"""Jupiter API client: Token v2 discovery/enrichment, Price v3, Ultra Shield, and Swap V2."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

import httpx

from chibi.config import AgentConfig
from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID, USDC_MINT, USDT_MINT, WSOL_MINT
from chibi.storage.memory_guard import prune_timestamped_cache

logger = logging.getLogger("chibi.clients.jupiter")

IGNORED_MAJOR_MINTS = frozenset(
    {
        WSOL_MINT,
        USDC_MINT,
        USDT_MINT,
        SYSTEM_PROGRAM_ID,
        "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So",   # mSOL
        "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",  # jitoSOL
        "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1",   # bSOL
        "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",   # JUP
    }
)

MAX_DISCOVERY_CACHE_TOKENS = 100
MAX_MINT_CACHE_ENTRIES = 256


class JupiterClient:
    """Unified client for Jupiter Token v2, Price v3, Shield, and Swap V2."""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._discovery_cache: dict[str, Any] = {"tokens": [], "fetched_at": 0.0, "backoff_until": 0.0}
        self._mint_cache: dict[str, dict[str, Any]] = {}
        self._price_backoff_until: float = 0.0
        self._price_429_count: int = 0

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._config.JUPITER_API_KEY} if self._config.JUPITER_API_KEY else {}

    @staticmethod
    def _normalize_token_meta(item: dict[str, Any]) -> dict[str, Any]:
        audit = item.get("audit") or {}
        return {
            "mint": str(item.get("id") or item.get("address") or "").strip(),
            "symbol": str(item.get("symbol") or "").strip(),
            "name": str(item.get("name") or "").strip(),
            "mcap": float(item.get("mcap") or item.get("fdv") or 0.0),
            "organic_score": float(item.get("organicScore") or 0.0),
            "is_verified": bool(item.get("isVerified", False)),
            "holder_count": int(item.get("holderCount") or 0),
            "is_sus": bool(audit.get("isSus", False)),
            "mint_authority_disabled": bool(audit.get("mintAuthorityDisabled", False)),
            "freeze_authority_disabled": bool(audit.get("freezeAuthorityDisabled", False)),
            "top_holders_pct": audit.get("topHoldersPercentage"),
        }

    async def fetch_discovery_mints(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        if not self._config.ENABLE_JUPITER_DISCOVERY:
            return []
        now = time.time()
        if (now - float(self._discovery_cache["fetched_at"])) < self._config.JUPITER_POLL_CACHE_SECONDS:
            return list(self._discovery_cache["tokens"])
        if now < float(self._discovery_cache["backoff_until"]):
            return list(self._discovery_cache["tokens"])

        base = self._config.JUPITER_TOKENS_V2_BASE_URL.rstrip("/")
        endpoints = [f"{base}/toporganicscore/5m", f"{base}/toptrending/5m"]
        max_mc = min(50_000_000.0, max(self._config.MAX_MC_USD, self._config.OBSERVATION_MAX_MC_USD))
        out: list[dict[str, Any]] = []
        seen: set[str] = set()

        for idx, url in enumerate(endpoints):
            if idx > 0:
                await asyncio.sleep(self._config.JUPITER_REQUEST_DELAY_SECONDS)
            try:
                resp = await client.get(url, headers=self._headers(), timeout=10.0)
                if resp.status_code == 429:
                    self._discovery_cache["backoff_until"] = time.time() + 60.0
                    logger.warning("[Jupiter] HTTP 429 on discovery %s — backing off 60s", url)
                    break
                if resp.status_code != 200:
                    continue
                items = resp.json()
                if not isinstance(items, list):
                    continue
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    meta = self._normalize_token_meta(raw)
                    mint = meta["mint"]
                    if not mint or mint in seen or mint in IGNORED_MAJOR_MINTS:
                        continue
                    if meta["mcap"] > max_mc:
                        continue
                    if meta["organic_score"] < self._config.JUPITER_MIN_ORGANIC_SCORE:
                        continue
                    seen.add(mint)
                    out.append(meta)
                    self._mint_cache[mint] = {"meta": meta, "fetched_at": time.time()}
                    if len(out) >= MAX_DISCOVERY_CACHE_TOKENS:
                        break
            except Exception as exc:
                logger.debug("Jupiter discovery %s error: %s", url, exc)

        self._discovery_cache = {"tokens": out[:MAX_DISCOVERY_CACHE_TOKENS], "fetched_at": time.time(), "backoff_until": 0.0}
        return list(self._discovery_cache["tokens"])

    async def enrich_mints(
        self,
        client: httpx.AsyncClient,
        mints: list[str],
        *,
        force_refresh: bool = False,
    ) -> dict[str, dict[str, Any]]:
        now = time.time()
        prune_timestamped_cache(
            self._mint_cache,
            max_entries=MAX_MINT_CACHE_ENTRIES,
            ttl_seconds=max(300.0, self._config.JUPITER_POLL_CACHE_SECONDS * 2.0),
            now=now,
        )
        results: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for m in dict.fromkeys(mints):
            cached = self._mint_cache.get(m)
            if not force_refresh and cached and (now - float(cached["fetched_at"])) < self._config.JUPITER_POLL_CACHE_SECONDS:
                results[m] = cached["meta"]
            else:
                missing.append(m)

        base = self._config.JUPITER_TOKENS_V2_BASE_URL.rstrip("/")
        for i in range(0, len(missing), 100):
            if i > 0:
                await asyncio.sleep(self._config.JUPITER_REQUEST_DELAY_SECONDS)
            chunk = missing[i : i + 100]
            try:
                resp = await client.get(
                    f"{base}/search",
                    params={"query": ",".join(chunk)},
                    headers=self._headers(),
                    timeout=10.0,
                )
                if resp.status_code == 429:
                    break
                if resp.status_code != 200:
                    continue
                items = resp.json()
                if isinstance(items, list):
                    for raw in items:
                        if not isinstance(raw, dict):
                            continue
                        meta = self._normalize_token_meta(raw)
                        if meta["mint"]:
                            self._mint_cache[meta["mint"]] = {"meta": meta, "fetched_at": time.time()}
                            results[meta["mint"]] = meta
            except Exception as exc:
                logger.debug("Jupiter enrich error: %s", exc)
        return results

    async def fetch_prices_in_sol(
        self,
        client: httpx.AsyncClient,
        mints: list[str],
    ) -> tuple[dict[str, float], dict[str, int]]:
        """Fetch batched Jupiter Price v3 returning (sol_per_token_by_mint, decimals_by_mint)."""
        now = time.time()
        if now < self._price_backoff_until or not mints:
            return {}, {}
        ids = list(dict.fromkeys([WSOL_MINT, *mints]))
        try:
            resp = await client.get(
                self._config.JUPITER_PRICE_V3_URL,
                params={"ids": ",".join(ids)},
                headers=self._headers(),
                timeout=10.0,
            )
            if resp.status_code == 429:
                self._price_429_count += 1
                backoff = min(120.0, 5.0 * (2 ** (self._price_429_count - 1)))
                self._price_backoff_until = time.time() + backoff
                return {}, {}
            if resp.status_code != 200:
                return {}, {}
            self._price_429_count = 0
            self._price_backoff_until = 0.0
            payload = resp.json()
            data = payload.get("data", payload) if isinstance(payload, dict) else {}
            sol_entry = data.get(WSOL_MINT) or {}
            sol_usd = float(sol_entry.get("usdPrice") or sol_entry.get("price") or 0.0)
            if sol_usd <= 0:
                return {}, {}

            prices_sol: dict[str, float] = {}
            decimals: dict[str, int] = {}
            for m in mints:
                entry = data.get(m)
                if not isinstance(entry, dict):
                    continue
                tok_usd = float(entry.get("usdPrice") or entry.get("price") or 0.0)
                if tok_usd > 0:
                    prices_sol[m] = tok_usd / sol_usd
                if entry.get("decimals") is not None:
                    try:
                        decimals[m] = int(entry["decimals"])
                    except (TypeError, ValueError):
                        pass
            return prices_sol, decimals
        except Exception as exc:
            logger.debug("Jupiter Price v3 error: %s", exc)
            return {}, {}

    async def fetch_shield(self, client: httpx.AsyncClient, mint: str) -> Optional[dict[str, Any]]:
        return await self.fetch_shield_batch(client, [mint])

    async def fetch_shield_batch(
        self, client: httpx.AsyncClient, mints: list[str]
    ) -> Optional[dict[str, Any]]:
        unique = list(dict.fromkeys(m.strip() for m in mints if m and m.strip()))
        if not unique:
            return None
        try:
            resp = await client.get(
                self._config.JUPITER_SHIELD_URL,
                params={"mints": ",".join(unique)},
                headers=self._headers(),
                timeout=10.0,
            )
            if resp.status_code == 429:
                logger.warning("[Jupiter] HTTP 429 on Shield batch (%d mints)", len(unique))
                return None
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.debug("Jupiter Shield batch error: %s", exc)
            return None

    async def fetch_swap_order(
        self,
        client: httpx.AsyncClient,
        *,
        input_mint: str,
        output_mint: str,
        amount_atomic: int,
        taker: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        params: dict[str, Any] = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(int(amount_atomic)),
        }
        if taker:
            params["taker"] = taker
        url = f"{self._config.JUPITER_SWAP_V2_BASE_URL.rstrip('/')}/order"
        try:
            resp = await client.get(url, params=params, headers=self._headers(), timeout=10.0)
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.debug("Jupiter Swap V2 order error: %s", exc)
            return None

    async def execute_swap_order(
        self,
        client: httpx.AsyncClient,
        *,
        signed_transaction: str,
        request_id: str,
    ) -> Optional[dict[str, Any]]:
        url = f"{self._config.JUPITER_SWAP_V2_BASE_URL.rstrip('/')}/execute"
        try:
            resp = await client.post(
                url,
                json={"signedTransaction": signed_transaction, "requestId": request_id},
                headers=self._headers(),
                timeout=20.0,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.debug("Jupiter Swap V2 execute error: %s", exc)
            return None
