"""Helius Enhanced Webhook ingestion, wallet roster sync, and Insider Scanner routes."""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request

from chibi.clients.helius import (
    MAX_WEBHOOK_BATCH_ITEMS,
    HeliusClient,
    parse_helius_swap_event,
    verify_helius_auth,
)
from chibi.config import AgentConfig
from chibi.lanes.insider_scanner import InsiderScanRequest, run_insider_scan
from chibi.lanes.outcome_tracker import OutcomeTracker
from chibi.storage.database import AgentDatabase, utc_now


def build_webhooks_router(
    cfg: AgentConfig,
    db: AgentDatabase,
    helius: HeliusClient,
    tracker: OutcomeTracker,
    get_http_client: Callable[[], httpx.AsyncClient],
    verify_telemetry_auth: Callable[..., None],
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/webhooks/helius")
    async def helius_webhook(
        request: Request,
        authorization: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        if not verify_helius_auth(authorization, cfg):
            raise HTTPException(status_code=401, detail="Invalid Helius webhook authorization")
        if not cfg.ENABLE_HELIUS_WHALE_WEBHOOK:
            return {"status": "disabled", "received": 0, "recorded": 0, "duplicates": 0, "ignored": 0}

        payload = await request.json()
        txs = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
        txs = txs[:MAX_WEBHOOK_BATCH_ITEMS]

        tracked = set(await helius.fetch_tracked_wallets(get_http_client()))
        st = db.get_state()
        whale_full = len(st["whale_positions"]) >= cfg.MAX_WHALE_POSITIONS

        recorded = 0
        duplicates = 0
        ignored = 0
        touched_mints: list[str] = []

        for tx in txs:
            ev = parse_helius_swap_event(tx, tracked_wallets=tracked, strict_roster=True)
            if ev is None:
                ignored += 1
                continue
            if ev["side"] == "BUY" and ev["sol_amount"] < cfg.WHALE_MIN_SOL_SPENT:
                ignored += 1
                continue
            if helius.is_recent_sig(ev["signature"]):
                duplicates += 1
                continue
            inserted = db.record_whale_event(
                signature=ev["signature"],
                wallet=ev["wallet"],
                mint=ev["mint"],
                side=ev["side"],
                sol_amount=ev["sol_amount"],
                token_amount=ev["token_amount"],
                timestamp_utc=ev["timestamp_utc"],
            )
            if not inserted:
                duplicates += 1
                continue

            recorded += 1
            touched_mints.append(ev["mint"])
            if ev["side"] == "SELL":
                db.flag_whale_shadow_exit(ev["mint"], ev["wallet"])
            else:
                if whale_full:
                    db.set_whale_decision(ev["mint"], status="SKIPPED", reason="POSITION_OPEN")
                tracker.record_candidate(
                    mint=ev["mint"],
                    source="WHALE_WEBHOOK",
                    decision="WHALE_BUY",
                    whale_sol_flow=ev["sol_amount"],
                    triggering_wallet=ev["wallet"],
                )
            db.log_action(
                mode=cfg.EXECUTION_MODE,
                action="WHALE_WEBHOOK",
                asset_id=ev["mint"],
                notional=ev["sol_amount"],
                triggering_whales=ev["wallet"],
                whale_sol_flow=ev["sol_amount"],
                reason=f"WHALE_{ev['side']}",
            )

        if touched_mints:
            db.recompute_whale_signals(touched_mints, ttl_minutes=cfg.WHALE_SIGNAL_TTL_MINUTES, now=utc_now())

        return {
            "status": "ok",
            "received": len(txs),
            "recorded": recorded,
            "duplicates": duplicates,
            "ignored": ignored,
        }

    @router.post("/api/webhooks/helius/sync", dependencies=[Depends(verify_telemetry_auth)])
    async def sync_helius_roster() -> dict[str, Any]:
        if not cfg.ENABLE_HELIUS_WHALE_WEBHOOK and not cfg.HELIUS_API_KEY:
            wallets = helius.get_cached_roster_fast()
            return {"status": "disabled", "synced_count": len(wallets), "wallets": wallets}
        wallets = await helius.fetch_tracked_wallets(get_http_client(), force_refresh=True)
        db.log_action(
            mode=cfg.EXECUTION_MODE,
            action="WHALE_DISCOVERY",
            reason=f"ROSTER_SYNC ({len(wallets)} wallets)",
        )
        return {"status": "ok", "synced_count": len(wallets), "wallets": wallets}

    @router.post("/api/insider-scan", dependencies=[Depends(verify_telemetry_auth)])
    async def insider_scan(req: InsiderScanRequest) -> dict[str, Any]:
        try:
            return await run_insider_scan(
                req,
                config=cfg,
                http_client=get_http_client(),
                helius=helius,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
