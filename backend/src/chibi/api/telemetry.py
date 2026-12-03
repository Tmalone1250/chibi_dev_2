"""GET /api/telemetry route with non-blocking cached Helius roster."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.helius import HeliusClient
from chibi.config import AgentConfig
from chibi.storage.database import AgentDatabase, utc_now


def _build_slot_pnl(p: dict[str, Any], slot_name: str, default_strategy: str) -> dict[str, Any]:
    e_sol = float(p.get("entry_sol") or 0.0)
    partial_taken = bool(p.get("partial_tp_taken", False))
    init_sol = float(p.get("initial_entry_sol") or e_sol)
    rem_basis = float(p.get("remaining_cost_basis_sol") or e_sol)
    basis = rem_basis if (partial_taken and rem_basis > 0) else e_sol
    c_sol = float(p.get("current_sol_value") or 0.0)
    pk_sol = float(p.get("peak_sol_value") or 0.0)
    p_sol = (c_sol - basis) if basis > 0 else 0.0
    p_pct = ((p_sol / basis) * 100.0) if basis > 0 else 0.0
    return {
        "slot": slot_name,
        "mint": p.get("mint"),
        "symbol": p.get("symbol"),
        "opened_at": p.get("opened_at"),
        "pair_address": p.get("pair_address"),
        "dex_id": p.get("dex_id"),
        "strategy": str(
            p.get("strategy")
            or ("WHALE_SCALP" if slot_name == "whale_slot" else default_strategy)
        ),
        "triggering_wallets": list(p.get("triggering_wallets") or []),
        "entry_sol": round(e_sol, 6),
        "initial_entry_sol": round(init_sol, 6),
        "remaining_cost_basis_sol": round(rem_basis, 6),
        "partial_tp_taken": partial_taken,
        "realized_partial_pnl_sol": round(float(p.get("realized_partial_pnl_sol") or 0.0), 6),
        "current_sol_value": round(c_sol, 6),
        "peak_sol_value": round(pk_sol, 6),
        "pnl_sol": round(p_sol, 6),
        "pnl_pct": round(p_pct, 2),
        "mfe_pct": p.get("mfe_pct"),
        "mae_pct": p.get("mae_pct"),
        "breakeven_armed": bool(p.get("breakeven_armed", False)),
        "trail_armed": bool(p.get("trail_armed", False)),
        "effective_hard_stop_pct": p.get("effective_hard_stop_pct"),
        "take_profit_pct": p.get("take_profit_pct"),
        "trailing_stop_pct": p.get("trailing_stop_pct"),
        "stop_loss_price_usd": p.get("stop_loss_price_usd"),
        "take_profit_price_usd": p.get("take_profit_price_usd"),
        "token_amount": int(p.get("token_amount") or 0),
        "token_decimals": int(p.get("token_decimals") or 6),
        "entry_price_usd": p.get("entry_price_usd"),
        "current_price_usd": p.get("current_price_usd"),
        "entry_origin": str(p.get("entry_origin") or "AI").upper(),
        "management_ownership": str(p.get("management_ownership") or "AI_MANAGED").upper(),
        "ownership_version": int(p.get("ownership_version") or 0),
        "entry_rationale": p.get("entry_rationale") or "",
        "entry_confidence": p.get("entry_confidence"),
        "pending_exit_reason": p.get("pending_exit_reason"),
        "last_ai_assessment": p.get("last_ai_assessment"),
        "retrace_low_sol": p.get("retrace_low_sol"),
        "run_peak_sol": p.get("run_peak_sol"),
        "watch_started_at": p.get("watch_started_at"),
        "last_5m_buy_ratio": p.get("last_5m_buy_ratio"),
        "last_5m_sell_ratio": p.get("last_5m_sell_ratio"),
        "last_liquidity_usd": p.get("last_liquidity_usd"),
    }


def build_telemetry_router(
    cfg: AgentConfig,
    db: AgentDatabase,
    helius: HeliusClient,
    gecko: GeckoTerminalClient,
    *,
    birdeye: BirdeyeClient | None = None,
    decision_client: GeminiDecisionClient | None = None,
) -> APIRouter:
    router = APIRouter()
    _cache: dict[str, Any] = {"ts": 0.0, "payload": None}

    @router.get("/api/telemetry")
    def get_telemetry() -> dict[str, Any]:
        import time as _t
        now_m = _t.monotonic()
        if _cache["payload"] is not None and (now_m - float(_cache["ts"])) < 1.0:
            return _cache["payload"]
        now_dt = utc_now()
        st = db.get_state(now=now_dt)
        default_strat = str(st.get("strategy") or "SCALPER")

        raw_chart = [p for p in (st.get("chart_positions") or []) if isinstance(p, dict)]
        raw_whale = [p for p in (st.get("whale_positions") or []) if isinstance(p, dict)]

        chart_positions = [_build_slot_pnl(p, "chart_slot", default_strat) for p in raw_chart]
        whale_positions = [_build_slot_pnl(p, "whale_slot", "WHALE_SCALP") for p in raw_whale]
        active_positions = chart_positions + whale_positions

        primary_pos = raw_chart[0] if raw_chart else (raw_whale[0] if raw_whale else None)
        live_pnl = chart_positions[0] if chart_positions else (whale_positions[0] if whale_positions else None)

        daily_start = float(st.get("daily_start_sol") or cfg.PAPER_STARTING_SOL)
        daily_pnl = float(st.get("daily_pnl_sol") or 0.0)
        eff_daily_loss = cfg.effective_daily_max_loss_pct()
        daily_loss_hit = bool(eff_daily_loss is not None and daily_start > 0 and (-daily_pnl / daily_start) >= eff_daily_loss)

        active_social = db.get_active_social_signals(ttl_minutes=cfg.X_SIGNAL_TTL_MINUTES, now=now_dt)
        active_whales = db.get_active_whale_signals(ttl_minutes=cfg.WHALE_SIGNAL_TTL_MINUTES, min_buys=1, now=now_dt)

        active_watchlist_payload: list[dict[str, Any]] = []
        for entry in db.get_watchlist():
            try:
                added_dt = datetime.fromisoformat(entry["added_at"])
                if added_dt.tzinfo is None:
                    added_dt = added_dt.replace(tzinfo=timezone.utc)
                in_slot_sec = max(0.0, (now_dt - added_dt).total_seconds())
            except Exception:
                in_slot_sec = 0.0
            cand = entry.get("candidate") or {}
            scores = entry.get("latest_scores") or {}
            entry_eligible = bool(scores.get("entry_eligible", entry.get("scalper_eligible", False)))
            entry_reason = str(scores.get("entry_reason") or "")
            min_soak_sec = (
                cfg.AI_DIRECTED_MIN_SOAK_SECONDS
                if cfg.is_ai_directed_active()
                else cfg.MIN_WATCHLIST_SOAK_MINUTES * 60.0
            )
            if scores.get("approved"):
                slot_status = "APPROVED"
            elif in_slot_sec < min_soak_sec:
                slot_status = "SOAKING"
                if not entry_reason:
                    entry_reason = f"SOAKING ({int(in_slot_sec)}/{int(min_soak_sec)}s)"
            elif entry_eligible:
                slot_status = "READY"
            else:
                slot_status = "BLOCKED"
                if not entry_reason:
                    entry_reason = "AWAITING_EVALUATION" if not scores else "GATES_UNMET"
            sig = active_social.get(entry["mint"])
            wh = active_whales.get(entry["mint"])
            active_watchlist_payload.append(
                {
                    "mint": entry["mint"],
                    "symbol": entry["symbol"],
                    "pair_address": entry.get("pair_address") or "",
                    "added_at": entry["added_at"],
                    "safety_passed": bool(entry.get("safety_passed", False)),
                    "market_cap_usd": float(cand.get("market_cap_usd") or 0.0),
                    "liquidity_usd": float(cand.get("liquidity_usd") or 0.0),
                    "peak_mc": float(entry.get("peak_mc") or 0.0),
                    "low_mc": float(entry.get("low_mc") or 0.0),
                    "leg2_score": float(entry.get("leg2_score") or 0.0),
                    "leg2_breakdown": entry.get("leg2_breakdown"),
                    "vamp_strikes": int(entry.get("vamp_strikes") or 0),
                    "rsi_5m": entry.get("rsi_5m"),
                    "setup_type": entry.get("setup_type") or "NONE",
                    "scalper_eligible": bool(entry.get("scalper_eligible", False)),
                    "entry_eligible": entry_eligible,
                    "entry_reason": entry_reason,
                    "dist_from_1h_high_pct": entry.get("dist_from_1h_high_pct"),
                    "discovery_source": entry.get("discovery_source") or "DEXSCREENER",
                    "jup_organic_score": entry.get("jup_organic_score"),
                    "market_state": entry.get("market_state") or (entry.get("market_state_summary") or {}).get("market_state") or "INSUFFICIENT_EVIDENCE",
                    "market_state_summary": entry.get("market_state_summary"),
                    "intelligence_revision": cfg.INTELLIGENCE_REVISION,
                    "x_mentions": int(sig["mention_count"]) if sig else 0,
                    "whale_buys": int(wh["buy_count"]) if wh else 0,
                    "status": slot_status,
                    "time_in_slot_seconds": round(in_slot_sec, 1),
                    "time_in_slot_minutes": round(in_slot_sec / 60.0, 2),
                    "last_evaluated_at": entry["last_evaluated_at"],
                    "scores": entry["latest_scores"],
                    "breakout_telemetry": scores.get("breakout_telemetry"),
                }
            )

        # Non-blocking cached Helius roster (never stalls telemetry polls!)
        tracked_wallets = helius.get_cached_roster_fast()
        events_today, sol_vol_today = db.get_whale_today_stats(now=now_dt)
        recent_whale_events = [
            {**ev, "wallet_label": cfg.resolve_wallet_label(ev["wallet"])}
            for ev in db.get_recent_whale_events(limit=25)
        ]
        whale_roster = [
            {**row, "wallet_label": cfg.resolve_wallet_label(row["wallet"])}
            for row in db.get_whale_roster_stats(tracked_wallets, window_hours=24, now=now_dt)
        ]
        whale_decisions = db.get_whale_decisions()

        open_whale_mints = {p["mint"] for p in whale_positions if p.get("mint")}
        wl_bt = {w["mint"]: w["breakout_telemetry"] for w in active_watchlist_payload if w.get("breakout_telemetry")}
        enriched_signals: list[dict[str, Any]] = []
        for sig in active_whales.values():
            dec_info = whale_decisions.get(sig["mint"])
            if sig["mint"] in open_whale_mints:
                a_status, a_reason = "ENTERED", "OPEN"
            elif dec_info:
                a_status, a_reason = dec_info["status"], dec_info["reason"]
            else:
                a_status, a_reason = None, None
            cached_bt = gecko.get_cached_breakout_telemetry(sig["mint"], now_ts=now_dt.timestamp())
            resolved_bt = (
                (dec_info.get("breakout_telemetry") if dec_info else None)
                or wl_bt.get(sig["mint"])
                or (cached_bt.telemetry if cached_bt else None)
            )
            enriched_signals.append(
                {
                    **sig,
                    "agent_status": a_status,
                    "agent_reason": a_reason,
                    "breakout_telemetry": resolved_bt,
                    "telemetry_age_seconds": cached_bt.data_age_seconds if cached_bt else None,
                    "telemetry_source": cached_bt.ohlcv_source if cached_bt else None,
                    "telemetry_is_historical": bool(cached_bt and cached_bt.data_age_seconds > cfg.OHLCV_CACHE_SECONDS),
                }
            )

        recent_trades = db.get_recent_closed_trades(limit=100)
        closed_summary = db.get_closed_trades_summary(ai_only=False)
        ai_only_summary = db.get_closed_trades_summary(ai_only=True)
        pending_orders_count = len(db.list_conditional_orders(active_only=True, limit=100))
        pending_proposals_count = len(db.list_assisted_proposals(status="PENDING", limit=50))
        discovery_funnel = {
            **db.get_discovery_funnel_stats(),
            "observation_config": {
                "obs_min_mc_usd": cfg.OBSERVATION_MIN_MC_USD,
                "obs_max_mc_usd": cfg.OBSERVATION_MAX_MC_USD,
                "obs_min_liq_usd": cfg.OBSERVATION_MIN_LIQUIDITY_USD,
                "max_tracked_candidates": cfg.MAX_TRACKED_CANDIDATES,
                "ai_candidate_batch_size": cfg.AI_CANDIDATE_BATCH_SIZE,
            },
        }

        # Whale trades list (open whale positions prepended to closed whale trades)
        closed_whale = [t for t in recent_trades if str(t.get("strategy") or "").upper() == "WHALE_SCALP"]
        open_whale_rows = [
            {
                "mint": p["mint"],
                "symbol": p["symbol"],
                "strategy": "WHALE_SCALP",
                "triggering_wallets": [cfg.resolve_wallet_label(w) for w in (p.get("triggering_wallets") or [])],
                "entry_sol": p["entry_sol"],
                "exit_sol": p["current_sol_value"],
                "pnl_sol": p["pnl_sol"],
                "pnl_pct": p["pnl_pct"],
                "partial_tp_taken": p["partial_tp_taken"],
                "hold_seconds": 0.0,
                "reason": "OPEN",
                "timestamp": st["updated_at"],
                "is_open": True,
            }
            for p in whale_positions
        ]
        closed_whale_rows = [
            {
                **t,
                "triggering_wallets": [cfg.resolve_wallet_label(w) for w in (t.get("triggering_wallets") or [])],
                "is_open": False,
            }
            for t in closed_whale[:25]
        ]
        known_whale = [t for t in closed_whale if t.get("net_pnl_known") and t.get("pnl_sol") is not None]
        w_wins = sum(1 for t in known_whale if float(t["pnl_sol"]) > 0)
        w_losses = len(known_whale) - w_wins
        whale_stats = {
            "total_trades": len(closed_whale),
            "wins": w_wins,
            "losses": w_losses,
            "win_rate_pct": round((w_wins / len(known_whale)) * 100.0, 2) if known_whale else 0.0,
            "total_pnl_sol": round(sum(float(t["pnl_sol"]) for t in known_whale), 6),
            "avg_hold_seconds": round(
                sum(float(t.get("hold_seconds") or 0.0) for t in closed_whale) / len(closed_whale), 1
            )
            if closed_whale
            else 0.0,
        }

        payload = {
            "focus_state": st["focus_state"],
            "operating_mode": st.get("operating_mode", "AUTO"),
            "execution_mode": cfg.EXECUTION_MODE,
            "hunting_lane": cfg.HUNTING_LANE,
            "vampire_assessment_mode": cfg.vampire_mode(),
            "pending_orders_count": pending_orders_count,
            "pending_proposals_count": pending_proposals_count,
            "enabled_chart_strategies": sorted(cfg.enabled_chart_strategies()),
            "entry_mode": cfg.active_entry_mode(),
            "intelligence_revision": cfg.INTELLIGENCE_REVISION,
            "paper_max_entry_price_impact_pct": cfg.effective_max_entry_price_impact_pct(),
            "gemini_autonomous_entry_enabled": cfg.is_gemini_autonomous_active(),
            "gemini_autonomous_min_confidence": cfg.GEMINI_AUTONOMOUS_MIN_CONFIDENCE,
            "gemini_autonomous_min_liquidity_usd": cfg.gemini_autonomous_min_liquidity_usd(),
            "gemini_autonomous_fresh_ttl_seconds": cfg.GEMINI_AUTONOMOUS_FRESH_TTL_SECONDS,
            "ai_directed_entry_enabled": cfg.is_ai_directed_active(),
            "ai_directed_min_confidence": (
                cfg.GEMINI_AUTONOMOUS_MIN_CONFIDENCE
                if cfg.is_gemini_autonomous_active()
                else cfg.AI_DIRECTED_MIN_CONFIDENCE
            ),
            "ai_directed_min_mc_usd": cfg.ai_directed_mc_bounds()[0],
            "ai_directed_max_mc_usd": cfg.ai_directed_mc_bounds()[1],
            "ai_directed_volume_mode": cfg.ai_directed_volume_mode(),
            "ai_directed_narrative_mode": cfg.ai_directed_narrative_mode(),
            "ai_directed_momentum_mode": cfg.ai_directed_momentum_mode(),
            "active_mint": primary_pos.get("mint") if primary_pos else None,
            "active_symbol": primary_pos.get("symbol") if primary_pos else None,
            "active_position": st.get("active_position"),
            "whale_position": whale_positions[0] if whale_positions else None,
            "chart_positions": chart_positions,
            "whale_positions": whale_positions,
            "active_positions": active_positions,
            "max_chart_positions": cfg.MAX_CHART_POSITIONS,
            "max_whale_positions": cfg.MAX_WHALE_POSITIONS,
            "active_watchlist": active_watchlist_payload,
            "x_discovery": {
                "enabled": cfg.ENABLE_X_DISCOVERY,
                "tweets_today": db.count_x_tweets_today(now=now_dt),
                "daily_cap": cfg.X_DAILY_TWEET_CAP,
                "active_signal_mints": len(active_social),
                "last_poll_utc": db.get_x_last_poll_utc(),
            },
            "whale_discovery": {
                "enabled": cfg.ENABLE_HELIUS_WHALE_WEBHOOK,
                "tracked_wallet_count": len(tracked_wallets),
                "active_whale_mints": len(active_whales),
                "events_today": events_today,
                "total_sol_volume_today": sol_vol_today,
                "active_signals": enriched_signals,
                "recent_events": recent_whale_events,
                "roster": whale_roster,
                "whale_trades": open_whale_rows + closed_whale_rows,
                "whale_stats": whale_stats,
            },
            "live_jupiter_pnl": live_pnl,
            "sol_balance": round(float(st["sol_balance"]), 6),
            "daily_pnl_sol": round(daily_pnl, 6),
            "daily_max_loss_hit": daily_loss_hit,
            "latest_decision_1_rationale": st.get("last_decision_rationale") or "",
            "decision_1_rationales": db.get_latest_decisions_per_mint(limit=25),
            "recent_trades": recent_trades,
            "closed_trades_summary": closed_summary,
            "ai_only_closed_trades_summary": ai_only_summary,
            "discovery_funnel": discovery_funnel,
            "provider_telemetry": {
                "birdeye": birdeye.get_telemetry_snapshot(now_ts=now_dt.timestamp()) if birdeye else None,
                "geckoterminal": gecko.get_telemetry_snapshot(now_ts=now_dt.timestamp()),
                "gemini_decisions": decision_client.get_telemetry_snapshot() if decision_client else None,
            },
            "active_cooldowns": db.get_active_cooldowns(now=now_dt, vampire_mode=cfg.vampire_mode()),
            "updated_at": now_dt.isoformat(),
        }
        _cache["ts"] = _t.monotonic()
        _cache["payload"] = payload
        return payload

    return router
