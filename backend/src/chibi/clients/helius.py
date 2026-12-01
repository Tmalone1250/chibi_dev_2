"""Helius Enhanced Webhook auth, wallet roster sync, SWAP parser, and pool tx pagination."""

from __future__ import annotations

import hmac
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.config import AgentConfig
from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID, USDC_MINT, USDT_MINT, WSOL_MINT

logger = logging.getLogger("chibi.clients.helius")

IGNORED_BASE_MINTS = frozenset({WSOL_MINT, USDC_MINT, USDT_MINT, SYSTEM_PROGRAM_ID})
MAX_ROSTER_WALLETS = 100
HELIUS_ROSTER_ERROR_BACKOFF_SECONDS = 60.0
MAX_WEBHOOK_BATCH_ITEMS = 100
MAX_RECENT_WEBHOOK_SIGS = 500
WEBHOOK_SIG_TTL_SECONDS = 1800.0
MAX_HELIUS_INSIDER_PAGES = 5


def verify_helius_auth(authorization: Optional[str], config: AgentConfig) -> bool:
    expected = config.HELIUS_AUTH_HEADER.strip()
    if not expected:
        return True
    provided = (authorization or "").strip()
    return hmac.compare_digest(provided, expected)


def estimate_sol_flow(tx: dict[str, Any], actor: str, side: str) -> float:
    """Estimate SOL flow for a swap without double-counting native wrap + wSOL transfer."""
    native_out = 0.0
    native_in = 0.0
    for nt in tx.get("nativeTransfers") or []:
        if not isinstance(nt, dict):
            continue
        amt = float(nt.get("amount") or 0.0) / 1e9
        if nt.get("fromUserAccount") == actor:
            native_out += amt
        if nt.get("toUserAccount") == actor:
            native_in += amt

    wsol_out = 0.0
    wsol_in = 0.0
    for tt in tx.get("tokenTransfers") or []:
        if not isinstance(tt, dict) or tt.get("mint") != WSOL_MINT:
            continue
        amt = float(tt.get("tokenAmount") or 0.0)
        if tt.get("fromUserAccount") == actor:
            wsol_out += amt
        if tt.get("toUserAccount") == actor:
            wsol_in += amt

    if side.upper() == "BUY":
        return round(max(0.0, max(native_out, wsol_out) - min(native_in, wsol_in)), 6)
    return round(max(0.0, max(native_in, wsol_in) - min(native_out, wsol_out)), 6)


def parse_helius_swap_event(
    tx: dict[str, Any],
    *,
    tracked_wallets: set[str],
    strict_roster: bool = True,
) -> Optional[dict[str, Any]]:
    """Parse a Helius Enhanced SWAP transaction into a normalized whale event."""
    if not isinstance(tx, dict) or str(tx.get("type") or "").upper() != "SWAP":
        return None
    sig = str(tx.get("signature") or "").strip()
    if not sig:
        return None

    candidate_actors: list[str] = []
    fee_payer = str(tx.get("feePayer") or "").strip()
    if fee_payer:
        candidate_actors.append(fee_payer)
    for tt in tx.get("tokenTransfers") or []:
        if isinstance(tt, dict):
            for k in ("fromUserAccount", "toUserAccount"):
                v = str(tt.get(k) or "").strip()
                if v and v not in candidate_actors:
                    candidate_actors.append(v)
    for nt in tx.get("nativeTransfers") or []:
        if isinstance(nt, dict):
            for k in ("fromUserAccount", "toUserAccount"):
                v = str(nt.get(k) or "").strip()
                if v and v not in candidate_actors:
                    candidate_actors.append(v)

    actor = next((a for a in candidate_actors if a in tracked_wallets), None)
    if actor is None:
        if strict_roster or not fee_payer:
            return None
        actor = fee_payer

    net_by_mint: dict[str, float] = {}
    for tt in tx.get("tokenTransfers") or []:
        if not isinstance(tt, dict):
            continue
        mint = str(tt.get("mint") or "").strip()
        if not mint or mint in IGNORED_BASE_MINTS:
            continue
        amt = float(tt.get("tokenAmount") or 0.0)
        if tt.get("toUserAccount") == actor:
            net_by_mint[mint] = net_by_mint.get(mint, 0.0) + amt
        if tt.get("fromUserAccount") == actor:
            net_by_mint[mint] = net_by_mint.get(mint, 0.0) - amt

    if not net_by_mint:
        return None

    target_mint, net_tokens = max(net_by_mint.items(), key=lambda kv: abs(kv[1]))
    if abs(net_tokens) <= 0:
        return None

    side = "BUY" if net_tokens > 0 else "SELL"
    sol_amount = estimate_sol_flow(tx, actor, side)
    ts_raw = tx.get("timestamp")
    ts_dt = (
        datetime.fromtimestamp(float(ts_raw), tz=timezone.utc)
        if ts_raw
        else datetime.now(timezone.utc)
    )
    return {
        "signature": sig,
        "wallet": actor,
        "mint": target_mint,
        "side": side,
        "sol_amount": sol_amount,
        "token_amount": abs(net_tokens),
        "timestamp_utc": ts_dt.isoformat(),
    }


class HeliusClient:
    """Cached Helius wallet roster + deduplicated webhook processor + pool tx paginator."""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._roster_cache: list[str] = []
        self._roster_fetched_at: float = 0.0
        self._roster_backoff_until: float = 0.0
        self._recent_sigs: dict[str, float] = {}

    def get_cached_roster_fast(self) -> list[str]:
        """Non-blocking helper for telemetry polls: returns cached roster or configured fallback."""
        if self._roster_cache:
            return list(self._roster_cache)
        return self._config.configured_whale_wallets()[:MAX_ROSTER_WALLETS]

    async def fetch_tracked_wallets(
        self,
        client: httpx.AsyncClient,
        *,
        force_refresh: bool = False,
    ) -> list[str]:
        now = time.time()
        fallback = self._config.configured_whale_wallets()[:MAX_ROSTER_WALLETS]
        if not self._config.HELIUS_API_KEY:
            self._roster_cache = fallback
            return list(fallback)

        if not force_refresh:
            if self._roster_cache and (now - self._roster_fetched_at) < self._config.HELIUS_ROSTER_CACHE_SECONDS:
                return list(self._roster_cache)
            if now < self._roster_backoff_until:
                return list(self._roster_cache or fallback)

        base = self._config.HELIUS_API_BASE_URL.rstrip("/")
        params = {"api-key": self._config.HELIUS_API_KEY}
        try:
            wallets: list[str] = []
            if self._config.HELIUS_WEBHOOK_ID:
                resp = await client.get(
                    f"{base}/webhooks/{self._config.HELIUS_WEBHOOK_ID}",
                    params=params,
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    wallets = list((data or {}).get("accountAddresses") or [])
            else:
                resp = await client.get(f"{base}/webhooks", params=params, timeout=5.0)
                if resp.status_code == 200:
                    hooks = resp.json()
                    if isinstance(hooks, list) and hooks:
                        target = None
                        if self._config.HELIUS_WEBHOOK_URL:
                            target = next(
                                (h for h in hooks if h.get("webhookURL") == self._config.HELIUS_WEBHOOK_URL),
                                None,
                            )
                        target = target or hooks[0]
                        wallets = list((target or {}).get("accountAddresses") or [])
                        if not wallets and target and target.get("webhookID"):
                            det = await client.get(
                                f"{base}/webhooks/{target['webhookID']}",
                                params=params,
                                timeout=5.0,
                            )
                            if det.status_code == 200:
                                wallets = list((det.json() or {}).get("accountAddresses") or [])

            merged = list(dict.fromkeys([*wallets, *fallback]))[:MAX_ROSTER_WALLETS]
            self._roster_cache = merged
            self._roster_fetched_at = time.time()
            self._roster_backoff_until = 0.0
            return list(merged)
        except Exception as exc:
            logger.debug("Helius roster sync error: %s", exc)
            self._roster_backoff_until = time.time() + HELIUS_ROSTER_ERROR_BACKOFF_SECONDS
            return list(self._roster_cache or fallback)

    def is_recent_sig(self, sig: str) -> bool:
        now = time.time()
        expired = [s for s, ts in self._recent_sigs.items() if (now - ts) > WEBHOOK_SIG_TTL_SECONDS]
        for s in expired:
            self._recent_sigs.pop(s, None)
        if sig in self._recent_sigs:
            return True
        if len(self._recent_sigs) >= MAX_RECENT_WEBHOOK_SIGS:
            oldest = min(self._recent_sigs.items(), key=lambda kv: kv[1])[0]
            self._recent_sigs.pop(oldest, None)
        self._recent_sigs[sig] = now
        return False

    async def fetch_pool_swaps(
        self,
        client: httpx.AsyncClient,
        *,
        pool_address: str,
        gte_time: int,
        lte_time: int,
        max_pages: int = MAX_HELIUS_INSIDER_PAGES,
    ) -> tuple[list[dict[str, Any]], int]:
        """Paginate Helius SWAP transactions for a pool within [gte_time, lte_time]."""
        if not self._config.HELIUS_API_KEY:
            raise ValueError("HELIUS_API_KEY is not configured")
        base = self._config.HELIUS_API_BASE_URL.rstrip("/")
        url = f"{base}/addresses/{pool_address}/transactions"
        all_txs: list[dict[str, Any]] = []
        seen_sigs: set[str] = set()
        before: Optional[str] = None
        pages_scanned = 0

        for _ in range(max_pages):
            params: dict[str, Any] = {
                "api-key": self._config.HELIUS_API_KEY,
                "type": "SWAP",
                "gte-time": gte_time,
                "lte-time": lte_time,
                "sort-order": "asc",
            }
            if before:
                params["before"] = before
            resp = await client.get(url, params=params, timeout=15.0)
            if resp.status_code != 200:
                break
            page = resp.json()
            pages_scanned += 1
            if not isinstance(page, list) or not page:
                break
            new_cnt = 0
            for tx in page:
                if not isinstance(tx, dict):
                    continue
                sig = str(tx.get("signature") or "").strip()
                if sig and sig not in seen_sigs:
                    seen_sigs.add(sig)
                    all_txs.append(tx)
                    new_cnt += 1
            if new_cnt == 0:
                break
            before = str(page[-1].get("signature") or "").strip() or None
            if not before:
                break

        return all_txs, pages_scanned
