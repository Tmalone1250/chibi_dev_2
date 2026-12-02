"""CSV export endpoints for action_log (46 cols) and candidate_outcomes (25 cols)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query, Response

from chibi.storage.database import AgentDatabase
from chibi.storage.repositories import (
    render_actions_csv,
    render_decisions_csv,
    render_discovery_csv,
    render_outcomes_csv,
    resolve_export_action_filter,
)


def build_exports_router(db: AgentDatabase) -> APIRouter:
    router = APIRouter()

    @router.get("/api/export/csv")
    @router.get("/api/export/actions.csv")
    def export_actions_csv(
        limit: int = Query(default=1000, ge=1, le=50000),
        type: str = Query(default="all"),
        actions: Optional[str] = Query(default=None),
    ) -> Response:
        action_filter = resolve_export_action_filter(type, actions)
        rows = db.get_action_log(limit=limit, actions=action_filter)
        csv_body = render_actions_csv(rows)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="solana_actions.csv"'},
        )

    @router.get("/api/export/outcomes-csv")
    def export_outcomes_csv(
        limit: int = Query(default=2000, ge=1, le=20000),
    ) -> Response:
        rows = db.get_recent_outcomes(limit=limit)
        csv_body = render_outcomes_csv(rows)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="candidate_outcomes.csv"'},
        )

    @router.get("/api/export/decisions.csv")
    def export_decisions_csv(
        limit: int = Query(default=5000, ge=1, le=20000),
    ) -> Response:
        rows = db.get_recent_decisions(limit=limit)
        csv_body = render_decisions_csv(rows)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chibi_decisions.csv"'},
        )

    @router.get("/api/export/discovery.csv")
    @router.get("/api/export/discovery")
    def export_discovery_csv(
        limit: int = Query(default=5000, ge=1, le=20000),
    ) -> Response:
        rows = db.get_discovery_telemetry(limit=limit)
        csv_body = render_discovery_csv(rows)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chibi_discovery_telemetry.csv"'},
        )

    @router.get("/api/export/closed-trades")
    def export_closed_trades_page(
        limit: int = Query(default=500, ge=1, le=5000),
        offset: int = Query(default=0, ge=0),
    ) -> dict:
        return db.get_closed_trades_page(limit=limit, offset=offset)

    @router.get("/api/export/monitor-ticks.csv")
    def export_monitor_ticks_csv(
        limit: int = Query(default=5000, ge=1, le=20000),
    ) -> Response:
        csv_body = db.export_monitor_ticks_csv(limit=limit)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chibi_monitor_ticks.csv"'},
        )

    return router
