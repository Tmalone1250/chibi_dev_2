"""LangGraph StateGraph implementing the 3-State Focus Machine."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from langgraph.graph import END, START, StateGraph

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import AgentGraphState, FocusState, PendingOrder
from chibi.engine.alpha import run_alpha_node
from chibi.engine.executor import execute_pending_order
from chibi.engine.monitor import run_position_monitor_node
from chibi.engine.scanner import run_scanner_node
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.storage.market_snapshots import MarketSnapshotStore
from chibi.strategies.safety_gate import SafetyGate


def _build_nodes(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    decision_client: GeminiDecisionClient,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
    birdeye: BirdeyeClient | None = None,
    snapshots: MarketSnapshotStore | None = None,
) -> dict[str, Any]:

    async def scanner_node(state: AgentGraphState) -> dict[str, Any]:
        return await run_scanner_node(
            dict(state),
            config=config,
            db=db,
            http_client=http_client,
            jupiter=jupiter,
            gecko=gecko,
            birdeye=birdeye,
            snapshots=snapshots,
        )

    async def safety_gate_node(state: AgentGraphState) -> dict[str, Any]:
        raw = list(state.get("raw_candidates") or [])
        if not raw:
            return {"safe_candidates": []}

        # Prioritize highest-ranked candidates and bound fresh safety checks per tick
        raw.sort(key=lambda c: float(c.get("_rank_score") or 0.0), reverse=True)
        wl_by_mint = {w["mint"]: w for w in db.get_watchlist()}
        unchecked_mints = [
            cand["mint"]
            for cand in raw
            if cand.get("mint") and not (wl_by_mint.get(cand["mint"], {}).get("safety_passed"))
        ][: max(config.AI_CANDIDATE_BATCH_SIZE * 2, 10)]
        batched_shield = (
            await jupiter.fetch_shield_batch(http_client, unchecked_mints)
            if unchecked_mints
            else None
        )

        safe: list[dict[str, Any]] = []
        safety_events: list[dict[str, Any]] = []
        for cand in raw:
            mint = cand.get("mint")
            if not mint:
                continue
            wl = wl_by_mint.get(mint)
            if not (wl and wl.get("safety_passed")) and mint not in unchecked_mints:
                continue
            rep = await safety_gate.check_token_safety(
                http_client,
                mint,
                jup_is_sus=cand.get("jup_is_sus"),
                persisted_passed=bool(wl and wl.get("safety_passed")),
                persisted_checked_at=wl.get("safety_checked_at") if wl else None,
                prefetched_shield=batched_shield,
            )
            if rep.passed:
                if wl is not None and not wl.get("safety_passed"):
                    db.upsert_watchlist_entry(
                        {
                            **wl,
                            "safety_passed": True,
                            "safety_checked_at": rep.checked_at,
                        }
                    )
                safe.append(cand)
            elif not rep.transient_error:
                reason_str = f"SAFETY_REJECT:{','.join(rep.reasons[:2])}"
                db.remove_from_watchlist(mint)
                db.set_cooldown(
                    mint,
                    minutes=config.SAFETY_REJECT_COOLDOWN_MINUTES,
                    reason=f"SAFETY:{','.join(rep.reasons[:2])}",
                )
                db.log_action(
                    mode=config.EXECUTION_MODE,
                    action="EVICT",
                    symbol=cand.get("symbol", ""),
                    asset_id=mint,
                    reason=reason_str,
                )
                safety_events.append(
                    {
                        "mint": mint,
                        "symbol": cand.get("symbol", ""),
                        "discovery_source": cand.get("discovery_source", "UNKNOWN"),
                        "stage": "SAFETY_GATE",
                        "disposition": "REJECTED",
                        "reason": reason_str,
                        "mc_usd": cand.get("market_cap_usd"),
                        "liq_usd": cand.get("liquidity_usd"),
                        "provenance": "safety_gate",
                    }
                )
        if safety_events:
            await asyncio.to_thread(
                db.log_discovery_events_batch,
                safety_events,
                max_rows=config.DISCOVERY_TELEMETRY_MAX_ROWS,
            )
        return {"safe_candidates": safe[: config.AI_CANDIDATE_BATCH_SIZE]}

    async def alpha_node(state: AgentGraphState) -> dict[str, Any]:
        return await run_alpha_node(
            dict(state),
            config=config,
            db=db,
            http_client=http_client,
            decision_client=decision_client,
            jupiter=jupiter,
            gecko=gecko,
            birdeye=birdeye,
            snapshots=snapshots,
        )

    async def position_monitor_node(state: AgentGraphState) -> dict[str, Any]:
        return await run_position_monitor_node(
            dict(state),
            config=config,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            decision_client=decision_client,
            safety_gate=safety_gate,
        )

    async def executor_node(state: AgentGraphState) -> dict[str, Any]:
        raw_order = state.get("pending_order")
        if not raw_order:
            return {"pending_order": None}
        order = PendingOrder.model_validate(raw_order)
        res = await execute_pending_order(
            order,
            config=config,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            safety_gate=safety_gate,
        )
        if order.assessment_id:
            outcome = (
                "EXECUTED"
                if res.get("executed")
                else f"EXECUTION_FAILED:{res.get('reason') or 'UNKNOWN'}"
            )
            db.update_decision_execution_outcome(
                order.assessment_id,
                mint=order.mint,
                execution_attempted=True,
                execution_outcome=outcome,
            )
        st = res.get("state") or db.get_state()
        return {
            "pending_order": None,
            "focus_state": st["focus_state"],
            "sol_balance": st["sol_balance"],
            "daily_pnl_sol": st["daily_pnl_sol"],
            "chart_positions": st["chart_positions"],
            "whale_positions": st["whale_positions"],
            "active_position": st["active_position"],
        }

    return {
        "scanner": scanner_node,
        "safety_gate": safety_gate_node,
        "alpha": alpha_node,
        "position_monitor": position_monitor_node,
        "executor": executor_node,
    }


def _has_chart_entry_capacity(state: AgentGraphState, config: AgentConfig) -> bool:
    chart_pos = state.get("chart_positions") or []
    whale_pos = state.get("whale_positions") or []
    chart_open = sum(1 for p in chart_pos if int(p.get("token_amount") or 0) > 0)
    whale_open = sum(1 for p in whale_pos if int(p.get("token_amount") or 0) > 0)
    return chart_open < config.MAX_CHART_POSITIONS and (chart_open + whale_open) < config.MAX_OPEN_POSITIONS


def build_entry_graph(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    decision_client: GeminiDecisionClient,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
    birdeye: BirdeyeClient | None = None,
    snapshots: MarketSnapshotStore | None = None,
) -> Any:
    """Compile the isolated entry discovery graph (scanner -> safety_gate -> alpha -> executor)."""
    nodes = _build_nodes(
        config=config,
        db=db,
        ledger=ledger,
        decision_client=decision_client,
        http_client=http_client,
        jupiter=jupiter,
        gecko=gecko,
        safety_gate=safety_gate,
        birdeye=birdeye,
        snapshots=snapshots,
    )

    def route_entry_scan(state: AgentGraphState) -> str:
        return "scanner" if _has_chart_entry_capacity(state, config) else END

    def route_after_scanner(state: AgentGraphState) -> str:
        return "safety_gate" if state.get("raw_candidates") else END

    def route_after_safety(state: AgentGraphState) -> str:
        if state.get("pending_order"):
            return "executor"
        if state.get("safe_candidates"):
            return "alpha"
        return END

    def route_if_order(state: AgentGraphState) -> str:
        if state.get("_hard_stop_already_executed"):
            return END
        return "executor" if state.get("pending_order") else END

    graph = StateGraph(AgentGraphState)
    graph.add_node("scanner", nodes["scanner"])
    graph.add_node("safety_gate", nodes["safety_gate"])
    graph.add_node("alpha", nodes["alpha"])
    graph.add_node("executor", nodes["executor"])

    graph.add_conditional_edges(START, route_entry_scan, {"scanner": "scanner", END: END})
    graph.add_conditional_edges("scanner", route_after_scanner, {"safety_gate": "safety_gate", END: END})
    graph.add_conditional_edges("safety_gate", route_after_safety, {"executor": "executor", "alpha": "alpha", END: END})
    graph.add_conditional_edges("alpha", route_if_order, {"executor": "executor", END: END})
    graph.add_edge("executor", END)
    return graph.compile()


def build_position_monitor_graph(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    decision_client: GeminiDecisionClient,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
    snapshots: MarketSnapshotStore | None = None,
) -> Any:
    """Compile the isolated position-monitoring graph (position_monitor -> executor)."""
    nodes = _build_nodes(
        config=config,
        db=db,
        ledger=ledger,
        decision_client=decision_client,
        http_client=http_client,
        jupiter=jupiter,
        gecko=gecko,
        safety_gate=safety_gate,
        snapshots=snapshots,
    )

    def route_after_monitor(state: AgentGraphState) -> str:
        if state.get("pending_order") and not state.get("_hard_stop_already_executed"):
            return "executor"
        return END

    graph = StateGraph(AgentGraphState)
    graph.add_node("position_monitor", nodes["position_monitor"])
    graph.add_node("executor", nodes["executor"])

    graph.add_edge(START, "position_monitor")
    graph.add_conditional_edges("position_monitor", route_after_monitor, {"executor": "executor", END: END})
    graph.add_edge("executor", END)
    return graph.compile()


def build_agent_graph(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    decision_client: GeminiDecisionClient,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
    birdeye: BirdeyeClient | None = None,
    snapshots: MarketSnapshotStore | None = None,
) -> Any:
    """Compile the 5-node LangGraph StateGraph (scanner, safety_gate, alpha, position_monitor, executor)."""
    nodes = _build_nodes(
        config=config,
        db=db,
        ledger=ledger,
        decision_client=decision_client,
        http_client=http_client,
        jupiter=jupiter,
        gecko=gecko,
        safety_gate=safety_gate,
        birdeye=birdeye,
        snapshots=snapshots,
    )

    def route_entry(state: AgentGraphState) -> str:
        focus = state.get("focus_state", FocusState.SCANNING.value)
        chart_pos = state.get("chart_positions") or []
        has_cond = bool(db.list_conditional_orders(active_only=True, limit=1))
        if focus == FocusState.SCANNING.value and not chart_pos and not has_cond:
            return "scanner"
        return "position_monitor"

    def route_after_scanner(state: AgentGraphState) -> str:
        return "safety_gate" if state.get("raw_candidates") else END

    def route_after_safety(state: AgentGraphState) -> str:
        if state.get("pending_order"):
            return "executor"
        if state.get("safe_candidates"):
            return "alpha"
        return END

    def route_if_order(state: AgentGraphState) -> str:
        if state.get("_hard_stop_already_executed"):
            return END
        return "executor" if state.get("pending_order") else END

    def route_after_monitor(state: AgentGraphState) -> str:
        if state.get("pending_order") and not state.get("_hard_stop_already_executed"):
            return "executor"
        return END

    graph = StateGraph(AgentGraphState)
    graph.add_node("scanner", nodes["scanner"])
    graph.add_node("safety_gate", nodes["safety_gate"])
    graph.add_node("alpha", nodes["alpha"])
    graph.add_node("position_monitor", nodes["position_monitor"])
    graph.add_node("executor", nodes["executor"])

    graph.add_conditional_edges(START, route_entry, {"scanner": "scanner", "position_monitor": "position_monitor"})
    graph.add_conditional_edges("scanner", route_after_scanner, {"safety_gate": "safety_gate", END: END})
    graph.add_conditional_edges("safety_gate", route_after_safety, {"executor": "executor", "alpha": "alpha", END: END})
    graph.add_conditional_edges("alpha", route_if_order, {"executor": "executor", END: END})
    graph.add_conditional_edges(
        "position_monitor",
        route_after_monitor,
        {"executor": "executor", END: END},
    )
    graph.add_edge("executor", END)
    return graph.compile()
