"""Integration tests for FastAPI telemetry, Bearer auth, exports, and Helius webhooks."""

from __future__ import annotations

import httpx
import pytest

from chibi.api.app import create_app
from chibi.config import AgentConfig
from chibi.domain.pool_identity import WSOL_MINT
from chibi.storage.database import AgentDatabase


@pytest.mark.asyncio
async def test_api_health_auth_and_telemetry() -> None:
    cfg = AgentConfig(
        TELEMETRY_API_KEY="super-secret-token",
        ENABLE_HELIUS_WHALE_WEBHOOK=True,
        HELIUS_AUTH_HEADER="helius-secret",
        HELIUS_TRACKED_WALLETS="WHALE_A:SmartMoneyA",
    )
    db = AgentDatabase(":memory:", starting_sol=1.25)
    app = create_app(config=cfg, db=db)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # /health is always public
        h = await client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"
        assert h.json()["auth_enabled"] is True

        # /api/telemetry rejects missing or wrong Bearer token
        r_unauth = await client.get("/api/telemetry")
        assert r_unauth.status_code == 401

        r_ok = await client.get(
            "/api/telemetry",
            headers={"Authorization": "Bearer super-secret-token"},
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["focus_state"] == "SCANNING"
        assert body["sol_balance"] == 1.25
        assert body["whale_discovery"]["tracked_wallet_count"] == 1

        # Helius webhook enforces HELIUS_AUTH_HEADER
        wh_bad = await client.post("/api/webhooks/helius", json=[])
        assert wh_bad.status_code == 401

        wh_ok = await client.post(
            "/api/webhooks/helius",
            headers={"Authorization": "helius-secret"},
            json=[
                {
                    "type": "SWAP",
                    "signature": "sig_wh_1",
                    "feePayer": "WHALE_A",
                    "timestamp": 1_700_000_000,
                    "nativeTransfers": [{"fromUserAccount": "WHALE_A", "toUserAccount": "POOL1", "amount": 2_000_000_000}],
                    "tokenTransfers": [
                        {"mint": WSOL_MINT, "fromUserAccount": "WHALE_A", "toUserAccount": "POOL1", "tokenAmount": 2.0},
                        {"mint": "MEME111", "fromUserAccount": "POOL1", "toUserAccount": "WHALE_A", "tokenAmount": 5000},
                    ],
                }
            ],
        )
        assert wh_ok.status_code == 200
        assert wh_ok.json()["recorded"] == 1

        # CSV export works with Bearer auth
        csv_res = await client.get(
            "/api/export/actions.csv",
            headers={"Authorization": "Bearer super-secret-token"},
        )
        assert csv_res.status_code == 200
        assert "timestamp_utc,bot,mode,action" in csv_res.text
        assert "WHALE_WEBHOOK" in csv_res.text

    db.close()
