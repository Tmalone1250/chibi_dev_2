"""Independent 2-second Whale Scalp lane: monitor open whale slots + fast-track confluence/solo entry."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from chibi.clients.dexscreener import fetch_dexscreener_pairs_batched, select_best_solana_pair
from chibi.clients.geckoterminal import (
    GeckoTerminalClient,
    evaluate_ohlcv_provenance,
    normalize_and_filter_candles,
)
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder
from chibi.engine.executor import execute_pending_order
from chibi.engine.monitor import resolve_position_sol_value
from chibi.storage.database import AgentDatabase, utc_now
from chibi.storage.ledger import StateLedger
from chibi.strategies.breakout_ignition import evaluate_breakout_ignition
from chibi.strategies.safety_gate import SafetyGate
from chibi.strategies.whale_exits import evaluate_whale_exit

logger = logging.getLogger("chibi.lanes.whale")


async def run_whale_lane_tick(
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
) -> dict[str, Any]:
    """One tick of the Whale Scalp lane: monitor & exit open whale slots, then evaluate fast-track entry."""
    if not config.WHALE_STRATEGY_ENABLED:
        return {"whale_positions": []}

    now_dt = utc_now()
    now_ts = now_dt.timestamp()
    st = db.get_state(now=now_dt)
    whale_positions = [dict(p) for p in (st["whale_positions"] or [])]

    # 1. Monitor & exit open whale positions
    if whale_positions:
        mints = list(dict.fromkeys(p["mint"] for p in whale_positions if p.get("mint")))
        prices_sol, _ = await jupiter.fetch_prices_in_sol(http_client, mints)
        exits: list[PendingOrder] = []
        for pos in whale_positions:
            curr_sol, _ = await resolve_position_sol_value(
                pos,
                est_sol_per_token=prices_sol.get(pos["mint"]),
                jupiter=jupiter,
                http_client=http_client,
                config=config,
            )
            order = evaluate_whale_exit(pos, current_sol=curr_sol, config=config, now_dt=now_dt)
            if order is not None:
                exits.append(order)

        ledger.update_lane_positions_only(lane="whale_slot", positions=whale_positions)
        for ex_order in exits:
            await execute_pending_order(
                ex_order,
                config=config,
                db=db,
                ledger=ledger,
                http_client=http_client,
                jupiter=jupiter,
                safety_gate=safety_gate,
            )
        st = db.get_state(now=now_dt)
        whale_positions = list(st["whale_positions"] or [])

    # 2. Capacity, circuit breaker & balance pre-checks for new entries
    chart_open = sum(1 for p in (st["chart_positions"] or []) if int(p.get("token_amount") or 0) > 0)
    whale_open = sum(1 for p in whale_positions if int(p.get("token_amount") or 0) > 0)
    if whale_open >= config.MAX_WHALE_POSITIONS or (chart_open + whale_open) >= config.MAX_OPEN_POSITIONS:
        return {"whale_positions": whale_positions}

    daily_start = float(st["daily_start_sol"])
    daily_pnl = float(st["daily_pnl_sol"])
    eff_daily_loss = config.effective_daily_max_loss_pct()
    if eff_daily_loss is not None and daily_start > 0 and (-daily_pnl / daily_start) >= eff_daily_loss:
        return {"whale_positions": whale_positions}
    if float(st["sol_balance"]) < config.WHALE_POSITION_SOL:
        return {"whale_positions": whale_positions}

    # 3. Evaluate fast-track Confluence / Solo triggers
    min_wallets = max(config.WHALE_MIN_UNIQUE_WALLETS, config.WHALE_MIN_CONFLUENCE_WALLETS)
    triggers = db.get_whale_fast_track_triggers(
        min_unique_wallets=min_wallets,
        min_solo_buy_sol=config.WHALE_MIN_SOLO_BUY_SOL,
        max_age_seconds=config.WHALE_ENTRY_MAX_AGE_SECONDS,
        now=now_dt,
    )
    if not triggers:
        return {"whale_positions": whale_positions}

    open_mints = {
        p.get("mint")
        for p in (list(st["chart_positions"] or []) + whale_positions)
        if p.get("mint") and int(p.get("token_amount") or 0) > 0
    }

    trig_mints = [t["mint"] for t in triggers]
    pairs = await fetch_dexscreener_pairs_batched(http_client, config, trig_mints)
    jup_meta = await jupiter.enrich_mints(http_client, trig_mints) if config.ENABLE_JUPITER_DISCOVERY else {}

    for trig in triggers:
        mint = trig["mint"]
        if db.is_on_cooldown(mint, now=now_dt):
            db.set_whale_decision(mint, status="SKIPPED", reason="COOLDOWN", now=now_dt)
            continue
        if mint in open_mints:
            db.set_whale_decision(mint, status="SKIPPED", reason="DUPLICATE_MINT", now=now_dt)
            continue

        pair = select_best_solana_pair(pairs, mint)
        if pair is None:
            db.set_whale_decision(mint, status="SKIPPED", reason="NO_SOLANA_PAIR", now=now_dt)
            continue

        jmeta = jup_meta.get(mint)
        if jmeta and jmeta.get("is_sus") is True:
            db.set_whale_decision(mint, status="SKIPPED", reason="AUDIT_SUS", now=now_dt)
            continue

        liq = float((pair.get("liquidity") or {}).get("usd") or 0.0)
        mc = float(pair.get("marketCap") or pair.get("fdv") or 0.0)
        if liq < config.WHALE_MIN_LIQUIDITY_USD:
            db.set_whale_decision(mint, status="SKIPPED", reason=f"LOW_LIQ (${liq:,.0f})", now=now_dt)
            continue
        if not (config.WHALE_MIN_MCAP_USD <= mc <= config.WHALE_MAX_MCAP_USD):
            db.set_whale_decision(mint, status="SKIPPED", reason=f"MC_OUT_OF_RANGE (${mc:,.0f})", now=now_dt)
            continue

        pair_addr = str(pair.get("pairAddress") or "").strip()
        dex_id = str(pair.get("dexId") or "").strip()
        symbol = str((pair.get("baseToken") or {}).get("symbol") or "WHALE").strip()

        # Optional OHLCV breakout gate (enforced only when verified OHLCV is available)
        bt_dict = None
        bt_state = None
        if pair_addr:
            res5 = await gecko.fetch_ohlcv(http_client, pair_addr, aggregate=5, limit=30)
            ok5, _ = evaluate_ohlcv_provenance(res5, max_cache_age_seconds=config.OHLCV_CACHE_SECONDS, now_ts=now_ts)
            closed5 = normalize_and_filter_candles(res5.candles, bar_seconds=300, decision_ts=now_ts) if ok5 else []
            if ok5 and len(closed5) >= 12:
                m5 = ((pair.get("txns") or {}).get("m5") or {})
                h1 = ((pair.get("txns") or {}).get("h1") or {})
                bt = evaluate_breakout_ignition(
                    closed5,
                    timeframe="5m",
                    buys_5m=int(m5.get("buys") or 0),
                    sells_5m=int(m5.get("sells") or 0),
                    buys_1h=int(h1.get("buys") or 0),
                    config=config,
                )
                if bt is not None:
                    bt_dict = bt.model_dump()
                    bt_state = bt.state
                    gecko.cache_breakout_telemetry(
                        mint, bt_dict, ohlcv_last_ok_at=res5.last_ok_at or now_ts, ohlcv_source=res5.source
                    )
                    if config.WHALE_BLOCK_EXTENDED and bt.state == "EXTENDED":
                        db.set_whale_decision(
                            mint, status="SKIPPED", reason="BREAKOUT_EXTENDED", breakout_telemetry=bt_dict, now=now_dt
                        )
                        continue
                    if bt.score < config.WHALE_MIN_BREAKOUT_SCORE:
                        db.set_whale_decision(
                            mint,
                            status="SKIPPED",
                            reason=f"BREAKOUT_SCORE({bt.score})",
                            breakout_telemetry=bt_dict,
                            now=now_dt,
                        )
                        continue

        # Full Safety Gate
        rep = await safety_gate.check_token_safety(http_client, mint, jup_is_sus=jmeta.get("is_sus") if jmeta else None)
        if not rep.passed:
            db.set_whale_decision(mint, status="SKIPPED", reason="SAFETY_REJECT", breakout_telemetry=bt_dict, now=now_dt)
            if not rep.transient_error:
                db.set_cooldown(mint, minutes=config.SAFETY_REJECT_COOLDOWN_MINUTES, reason="WHALE_SAFETY_REJECT", now=now_dt)
            continue

        reason = "WHALE_BREAKOUT_CONFLUENCE" if bt_state == "IGNITION" else f"WHALE_SCALP_{trig['trigger_type']}"
        order = PendingOrder(
            lane="whale_slot",
            side="BUY",
            mint=mint,
            symbol=symbol,
            pair_address=pair_addr or None,
            dex_id=dex_id or None,
            amount_atomic=int(round(config.WHALE_POSITION_SOL * 1e9)),
            strategy="WHALE_SCALP",
            reason=reason,
            target_state=FocusState.IN_POSITION.value,
            triggering_wallets=list(trig["triggering_wallets"]),
            entry_liquidity_usd=liq,
        )
        res = await execute_pending_order(
            order,
            config=config,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            safety_gate=safety_gate,
        )
        if res.get("executed"):
            db.set_whale_decision(mint, status="ENTERED", reason=reason, breakout_telemetry=bt_dict, now=now_dt)
            db.log_action(
                mode=config.EXECUTION_MODE,
                action="WHALE_CONFLUENCE",
                symbol=symbol,
                asset_id=mint,
                whale_sol_flow=trig["total_sol"],
                triggering_whales=",".join(trig["triggering_wallets"]),
                reason=reason,
            )
            break

    return {"whale_positions": db.get_state(now=now_dt)["whale_positions"]}
