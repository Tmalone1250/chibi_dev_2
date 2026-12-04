"""FastAPI router for the TELEGRAM_CALLER lane (overview, caller CRUD, live feed, and scoped trades)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from chibi.clients.birdeye import BirdeyeClient
from chibi.config import AgentConfig
from chibi.lanes.telegram_caller_lane import TelegramCallerLane
from chibi.storage.database import AgentDatabase


class CreateCallerRequest(BaseModel):
    chat_identifier: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(..., min_length=1, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=500)


class UpdateCallerRequest(BaseModel):
    mode: Optional[Literal["SHADOW", "ACTIVE", "DISABLED"]] = None
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=500)


def build_telegram_calls_router(
    config: AgentConfig,
    db: AgentDatabase,
    *,
    birdeye: Optional[BirdeyeClient] = None,
    caller_lane: Optional[TelegramCallerLane] = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/telegram-calls", tags=["telegram-calls"])

    def _reload_lane() -> None:
        if caller_lane is not None:
            caller_lane.reload_whitelist()

    @router.get("/overview")
    def get_overview() -> dict[str, Any]:
        summary = db.get_telegram_caller_lane_summary()
        lane_status = (
            caller_lane.get_status()
            if caller_lane is not None
            else {
                "enabled": bool(config.TELEGRAM_CALLER_LANE_ENABLED),
                "connection_state": "DISCONNECTED",
                "last_error": None,
                "last_connected_at": None,
                "whitelisted_callers": summary["callers_active"] + summary["callers_shadow"],
                "active_callers": summary["callers_active"],
                "shadow_callers": summary["callers_shadow"],
                "session_path": config.TELEGRAM_SESSION_PATH,
                "stale_seconds": int(config.TELEGRAM_CALL_STALE_SECONDS),
                "dedupe_cooldown_seconds": int(config.TELEGRAM_CALL_DEDUPE_COOLDOWN_SECONDS),
                "min_confidence": float(config.TELEGRAM_CALLER_MIN_CONFIDENCE),
            }
        )
        birdeye_snap = birdeye.get_telemetry_snapshot() if birdeye is not None else None
        return {
            "execution_mode": config.EXECUTION_MODE,
            "paper_only_enforced": True,
            "listener": lane_status,
            "summary": summary,
            "birdeye": {
                "enabled": bool(birdeye_snap.get("enabled")) if birdeye_snap else bool(config.BIRDEYE_ENABLED),
                "configured": bool(birdeye_snap.get("configured")) if birdeye_snap else False,
                "cu_used_month": int(birdeye_snap.get("cu_used_month") or 0) if birdeye_snap else 0,
                "cu_monthly_budget": int(birdeye_snap.get("cu_monthly_budget") or config.BIRDEYE_MONTHLY_CU_BUDGET)
                if birdeye_snap
                else int(config.BIRDEYE_MONTHLY_CU_BUDGET),
                "cu_budget_pct": float(birdeye_snap.get("cu_budget_pct") or 0.0) if birdeye_snap else 0.0,
                "cu_hard_stopped": bool(birdeye_snap.get("cu_hard_stopped")) if birdeye_snap else False,
            },
        }

    @router.get("/callers")
    def list_callers() -> dict[str, Any]:
        callers = db.list_telegram_callers_with_stats()
        return {"callers": callers, "total": len(callers)}

    @router.post("/callers", status_code=201)
    def create_caller(body: CreateCallerRequest) -> dict[str, Any]:
        try:
            caller = db.create_telegram_caller(
                chat_identifier=body.chat_identifier,
                display_name=body.display_name,
                notes=body.notes,
            )
        except ValueError as exc:
            msg = str(exc)
            status_code = 409 if "already exists" in msg.lower() else 400
            raise HTTPException(status_code=status_code, detail=msg)
        _reload_lane()
        return {"caller": caller}

    @router.patch("/callers/{caller_id}")
    def update_caller(caller_id: str, body: UpdateCallerRequest) -> dict[str, Any]:
        fields_set = body.model_fields_set
        notes_arg: Any = body.notes if "notes" in fields_set else ...
        try:
            updated = db.update_telegram_caller(
                caller_id,
                mode=body.mode,
                display_name=body.display_name,
                notes=notes_arg,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if updated is None:
            raise HTTPException(status_code=404, detail="Caller not found")
        _reload_lane()
        return {"caller": updated}

    @router.delete("/callers/{caller_id}")
    def delete_caller(caller_id: str) -> dict[str, Any]:
        ok, outcome = db.delete_telegram_caller(caller_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Caller not found")
        _reload_lane()
        return {"ok": True, "outcome": outcome, "id": caller_id}

    @router.get("/feed")
    def get_feed(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        caller_id: Optional[str] = Query(default=None),
        status: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        items, total = db.list_telegram_calls(
            limit=limit,
            offset=offset,
            caller_id=caller_id,
            status=status,
        )
        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    @router.get("/trades")
    def get_trades(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        return db.get_telegram_caller_lane_trades(limit=limit)

    return router
