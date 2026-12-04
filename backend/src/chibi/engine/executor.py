"""Executor node: E4A/E4B/E4E pre-trade integrity, Paper simulation, and Live Jupiter Swap V2."""

from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from solders.keypair import Keypair

from chibi.clients.jupiter import JupiterClient
from chibi.clients.solana_rpc import SolanaRpcClient, derive_and_validate_single_signer_tx
from chibi.config import AgentConfig
from chibi.domain.models import ActivePosition, FocusState, PendingOrder
from chibi.domain.pool_identity import WSOL_MINT, is_valid_pool_address, resolve_pool_identity_status
from chibi.storage.database import AgentDatabase, utc_now
from chibi.storage.ledger import StateLedger
from chibi.storage.repositories import classify_confidence_band
from chibi.strategies.chart_exits import active_cost_basis_sol
from chibi.strategies.safety_gate import SafetyGate

logger = logging.getLogger("chibi.engine.executor")


def _normalize_price_impact_pct(price_impact_raw: str) -> Optional[float]:
    """Normalize Jupiter priceImpactPct to finite percentage points.

    Jupiter Swap V2 returns negative decimal fractions (e.g. '-0.143795' for -14.38%),
    while some mocks/providers pass positive percentage points (e.g. '12.5').
    """
    if not price_impact_raw:
        return None
    try:
        val = float(price_impact_raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    if val < 0 and abs(val) <= 1.0:
        return abs(val) * 100.0
    return abs(val)


def _ms_between(start_iso: Optional[str], end_iso: Optional[str]) -> Optional[float]:
    if not start_iso or not end_iso:
        return None
    try:
        s_dt = datetime.fromisoformat(str(start_iso))
        e_dt = datetime.fromisoformat(str(end_iso))
        if s_dt.tzinfo is None:
            s_dt = s_dt.replace(tzinfo=timezone.utc)
        if e_dt.tzinfo is None:
            e_dt = e_dt.replace(tzinfo=timezone.utc)
        return round(max(0.0, (e_dt - s_dt).total_seconds() * 1000.0), 2)
    except Exception:
        return None


def _validate_route_pool_integrity(order_resp: dict[str, Any], order: PendingOrder) -> tuple[bool, str, list[str]]:
    """Phase E4B: Verify metis router and pinned ammKey on every hop touching order.mint."""
    router = str(order_resp.get("router") or "").lower()
    route_plan = order_resp.get("routePlan") or []
    amm_keys: list[str] = []
    if router != "metis" or not isinstance(route_plan, list) or not route_plan:
        return False, f"INVALID_ROUTER:{router or 'missing'}", amm_keys

    for hop in route_plan:
        swap_info = (hop or {}).get("swapInfo") or {}
        in_m = swap_info.get("inputMint")
        out_m = swap_info.get("outputMint")
        amm = str(swap_info.get("ammKey") or "")
        if amm:
            amm_keys.append(amm)
        if order.mint in (in_m, out_m) and amm != order.pair_address:
            return False, f"POOL_ROUTE_MISMATCH:{amm}", amm_keys

    return True, "PINNED_ROUTE_OK", amm_keys


async def execute_pending_order(
    order: PendingOrder,
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    safety_gate: Optional[SafetyGate] = None,
    rpc_client: Optional[SolanaRpcClient] = None,
) -> dict[str, Any]:
    """Execute a BUY, PARTIAL_SELL, or SELL order in paper or live mode with full ledger invariants."""
    now_dt = utc_now()
    now_iso = now_dt.isoformat()
    mode = config.EXECUTION_MODE

    if order.side == "BUY":
        return await _execute_buy(
            order,
            config=config,
            db=db,
            ledger=ledger,
            http_client=http_client,
            jupiter=jupiter,
            safety_gate=safety_gate,
            rpc_client=rpc_client,
            now_dt=now_dt,
            now_iso=now_iso,
            mode=mode,
        )
    return await _execute_exit(
        order,
        config=config,
        db=db,
        ledger=ledger,
        http_client=http_client,
        jupiter=jupiter,
        now_dt=now_dt,
        now_iso=now_iso,
        mode=mode,
    )


async def _execute_buy(
    order: PendingOrder,
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    safety_gate: Optional[SafetyGate],
    rpc_client: Optional[SolanaRpcClient],
    now_dt: datetime,
    now_iso: str,
    mode: str,
) -> dict[str, Any]:
    if order.authorization_origin == "USER_CONDITIONAL_PROTECTION":
        return {"executed": False, "reason": "PROTECTION_BUY_PROHIBITED"}
    if config.MANUAL_ONLY_EXECUTION_AUTHORITY:
        if mode != "paper":
            return {"executed": False, "reason": "MANUAL_TERMINAL_PAPER_ONLY"}
        if order.entry_origin != "MANUAL" or order.authorization_origin != "MANUAL_USER":
            return {"executed": False, "reason": "AUTONOMOUS_BUY_PROHIBITED"}
    if order.strategy == "GEMINI_AUTONOMOUS_ENTRY" and mode != "paper":
        return {"executed": False, "reason": "GEMINI_AUTONOMOUS_PAPER_ONLY"}
    if order.strategy == "AI_DIRECTED_ENTRY" and mode != "paper":
        return {"executed": False, "reason": "AI_DIRECTED_PAPER_ONLY"}
    if order.strategy == "TELEGRAM_CALLER" and mode != "paper":
        return {"executed": False, "reason": "TELEGRAM_CALLER_PAPER_ONLY"}
    if order.override_strategy_cooldown and mode != "paper":
        return {"executed": False, "reason": "COOLDOWN_OVERRIDE_PAPER_ONLY"}
    if order.lane == "chart_slot" and order.strategy == "BREAKOUT_IGNITION":
        if not is_valid_pool_address(order.pair_address, order.mint):
            return {"executed": False, "reason": "INVALID_PINNED_POOL"}

    # Fresh safety check: always run on manual entries (and when E4E pre-execution TTL is enabled)
    if safety_gate is not None and (
        order.entry_origin == "MANUAL" or config.PRE_EXECUTION_SAFETY_TTL_SECONDS is not None
    ):
        if config.PRE_EXECUTION_SAFETY_TTL_SECONDS is not None:
            enriched = await jupiter.enrich_mints(http_client, [order.mint], force_refresh=True)
            jmeta = enriched.get(order.mint)
            if jmeta and jmeta.get("is_sus") is True:
                return {"executed": False, "reason": "E4E_JUPITER_IS_SUS"}
        rep = await safety_gate.check_token_safety(http_client, order.mint, jup_is_sus=False)
        if not rep.passed:
            return {"executed": False, "reason": f"SAFETY_REJECT:{','.join(rep.reasons)}"}

    required_sol = order.amount_atomic / 1e9
    live_wallet_sol: Optional[float] = None
    keypair: Optional[Keypair] = None

    if mode == "live":
        if not config.SOLANA_PRIVATE_KEY_BS58.strip():
            return {"executed": False, "reason": "MISSING_SOLANA_PRIVATE_KEY"}
        keypair = Keypair.from_base58_string(config.SOLANA_PRIVATE_KEY_BS58.strip())
        rpc = rpc_client or SolanaRpcClient(config.SOLANA_RPC_URL)
        try:
            live_wallet_sol = await rpc.get_balance_sol(http_client, str(keypair.pubkey()))
        except Exception as exc:
            logger.warning("Live RPC getBalance failed: %s", exc)
            return {"executed": False, "reason": "LIVE_RPC_BALANCE_FAILED"}

    max_lane = config.MAX_CHART_POSITIONS if order.lane == "chart_slot" else config.MAX_WHALE_POSITIONS
    res, err = ledger.reserve_buy_slot(
        lane=order.lane,
        mint=order.mint,
        required_sol=required_sol,
        max_lane_positions=max_lane,
        max_open_positions=config.MAX_OPEN_POSITIONS,
        daily_max_loss_pct=config.effective_daily_max_loss_pct(),
        tx_fee_sol=config.PAPER_TX_FEE_SOL if mode == "paper" else 0.0,
        is_reentry_same_mint=order.is_reentry_same_mint,
        is_manual_entry=(order.entry_origin == "MANUAL"),
        override_strategy_cooldown=order.override_strategy_cooldown,
        execution_mode=mode,
        vampire_mode=config.vampire_mode(),
        live_wallet_sol=live_wallet_sol,
        live_min_sol_reserve=config.LIVE_MIN_SOL_RESERVE,
        live_fee_headroom_sol=config.LIVE_FEE_RESERVATION_BUFFER_SOL,
        balance_divergence_warn_sol=config.BALANCE_DIVERGENCE_WARN_SOL,
        now=now_dt,
    )
    if res is None:
        return {"executed": False, "reason": err or "RESERVATION_REJECTED"}

    released = False
    try:
        taker = str(keypair.pubkey()) if keypair is not None else None
        quote_requested_at = utc_now().isoformat()
        order_resp = await jupiter.fetch_swap_order(
            http_client,
            input_mint=WSOL_MINT,
            output_mint=order.mint,
            amount_atomic=order.amount_atomic,
            taker=taker,
        )
        quote_responded_at = utc_now().isoformat()
        if not order_resp or not order_resp.get("outAmount"):
            ledger.release_buy_reservation(res.reservation_id)
            released = True
            return {"executed": False, "reason": "JUPITER_QUOTE_FAILED"}

        out_amount = int(order_resp["outAmount"])
        price_impact_raw = str(order_resp.get("priceImpactPct") or "")
        router = str(order_resp.get("router") or "")
        route_status = "UNCHECKED"
        route_keys: list[str] = []

        # E4B route pool integrity check
        if order.strategy == "BREAKOUT_IGNITION" and (mode == "live" or config.REQUIRE_PINNED_POOL_ROUTE_IN_PAPER):
            ok_route, route_status, route_keys = _validate_route_pool_integrity(order_resp, order)
            if not ok_route:
                ledger.release_buy_reservation(res.reservation_id)
                released = True
                return {"executed": False, "reason": route_status}

        # E4A slippage / price impact check if configured
        if config.MAX_ACCEPTED_SLIPPAGE_BPS is not None and order_resp.get("slippageBps") is not None:
            if int(order_resp["slippageBps"]) > config.MAX_ACCEPTED_SLIPPAGE_BPS:
                ledger.release_buy_reservation(res.reservation_id)
                released = True
                return {"executed": False, "reason": "E4A_SLIPPAGE_EXCEEDED"}

        max_impact = config.effective_max_entry_price_impact_pct()
        if max_impact is not None:
            impact_pct = _normalize_price_impact_pct(price_impact_raw)
            if impact_pct is None:
                ledger.release_buy_reservation(res.reservation_id)
                released = True
                return {"executed": False, "reason": "E4A_PRICE_IMPACT_INVALID"}
            if impact_pct > max_impact:
                ledger.release_buy_reservation(res.reservation_id)
                released = True
                if order.assessment_id:
                    db.update_decision_execution_outcome(
                        order.assessment_id,
                        mint=order.mint,
                        execution_attempted=True,
                        execution_outcome=f"BLOCKED_PRICE_IMPACT ({impact_pct:.2f}%>{max_impact:.2f}%)",
                    )
                db.log_action(
                    mode=mode,
                    action="IMPACT_BLOCKED",
                    symbol=order.symbol,
                    asset_id=order.mint,
                    notional=required_sol,
                    strategy=order.strategy,
                    reason=f"E4A_PRICE_IMPACT_EXCEEDED ({impact_pct:.2f}%>{max_impact:.2f}%)",
                    liq_usd=order.entry_liquidity_usd,
                    jupiter_price_impact_raw=price_impact_raw or None,
                    pair_address=order.pair_address,
                    dex_id=order.dex_id,
                    router=order_resp.get("router") if isinstance(order_resp, dict) else None,
                )
                return {"executed": False, "reason": "E4A_PRICE_IMPACT_EXCEEDED"}

        if mode == "paper":
            tx_sig = f"paper-BUY-{order.mint[:8]}-{uuid.uuid4().hex[:6]}"
            fee_sol = config.PAPER_TX_FEE_SOL
            fee_status = "PAPER_ASSUMED"
            sol_delta = -(required_sol + fee_sol)
            pnl_delta = -fee_sol
            intent_id = None
            intent_final = None
        else:
            assert keypair is not None
            intent_id = f"int-{uuid.uuid4().hex[:12]}"
            db.create_order_intent(
                {
                    "intent_id": intent_id,
                    "reservation_id": res.reservation_id,
                    "lane": order.lane,
                    "mint": order.mint,
                    "symbol": order.symbol,
                    "pair_address": order.pair_address,
                    "dex_id": order.dex_id,
                    "side": "BUY",
                    "strategy": order.strategy,
                    "router": router,
                    "jupiter_request_id": order_resp.get("requestId"),
                    "last_valid_block_height": order_resp.get("lastValidBlockHeight"),
                    "expire_at": order_resp.get("expireAt"),
                    "input_mint": WSOL_MINT,
                    "output_mint": order.mint,
                    "amount_atomic": order.amount_atomic,
                    "expected_out_amount": out_amount,
                    "other_amount_threshold": order_resp.get("otherAmountThreshold"),
                    "token_decimals": order.token_decimals or 6,
                    "taker_pubkey": str(keypair.pubkey()),
                    "reserved_sol": required_sol,
                    "status": "PREPARED",
                    "order_snapshot": order_resp,
                }
            )
            ledger.attach_intent_to_reservation(res.reservation_id, intent_id)

            signed_b64, tx_sig = derive_and_validate_single_signer_tx(order_resp, keypair=keypair)
            db.transition_order_intent(intent_id, status="SUBMITTED", tx_signature=tx_sig)

            exec_resp = await jupiter.execute_swap_order(
                http_client,
                signed_transaction=signed_b64,
                request_id=str(order_resp.get("requestId") or ""),
            )
            if not exec_resp or str(exec_resp.get("status") or "").lower() not in ("success", "confirmed"):
                db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail=str(exec_resp))
                ledger.mark_buy_reservation_broadcast_unresolved(res.reservation_id)
                released = True  # Intentionally held locked until reconciler resolves
                return {"executed": False, "reason": "LIVE_BROADCAST_UNRESOLVED", "tx_signature": tx_sig}

            if exec_resp.get("outputAmountResult"):
                out_amount = int(exec_resp["outputAmountResult"])
            fee_sol = None
            fee_status = "UNKNOWN"
            sol_delta = -required_sol
            pnl_delta = 0.0
            intent_final = "CONFIRMED"

        eff_sl = None
        if order.stop_loss_pct is not None and order.stop_loss_pct > 0:
            eff_sl = min(config.HARD_STOP_LOSS_PCT, float(order.stop_loss_pct))

        pos = ActivePosition(
            slot=order.lane,
            mint=order.mint,
            symbol=order.symbol,
            pair_address=order.pair_address,
            dex_id=order.dex_id,
            pool_identity_status=resolve_pool_identity_status(order.pair_address, order.mint),  # type: ignore[arg-type]
            strategy=order.strategy,
            caller_id=order.caller_id,
            caller_name=order.caller_name,
            triggering_wallets=list(order.triggering_wallets),
            opened_at=now_iso,
            token_amount=out_amount,
            reference_token_amount=out_amount,
            token_decimals=int(order.token_decimals or 6),
            entry_sol=round(required_sol, 6),
            initial_entry_sol=round(required_sol, 6),
            remaining_cost_basis_sol=round(required_sol, 6),
            entry_fee_sol=fee_sol,
            accumulated_fees_sol=float(fee_sol or 0.0),
            fee_accounting_status=fee_status,  # type: ignore[arg-type]
            current_sol_value=round(required_sol, 6),
            peak_sol_value=round(required_sol, 6),
            entry_price_usd=order.entry_price_usd,
            current_price_usd=order.entry_price_usd,
            effective_hard_stop_pct=eff_sl,
            take_profit_pct=order.take_profit_pct,
            trailing_stop_pct=order.trailing_stop_pct,
            stop_loss_price_usd=order.stop_loss_price_usd,
            take_profit_price_usd=order.take_profit_price_usd,
            entry_origin=order.entry_origin,
            management_ownership=order.management_ownership,
            ownership_version=0,
            entry_rationale=order.rationale,
            entry_confidence=order.entry_confidence,
            entry_assessment_source=order.entry_assessment_source or ("manual_operator" if order.entry_origin == "MANUAL" else None),
            entry_assessed_at=order.entry_assessed_at or now_iso,
            confidence_band=classify_confidence_band(order.entry_confidence),
            entry_liquidity_usd=order.entry_liquidity_usd,
            reentry_count=1 if order.is_reentry_same_mint else 0,
        )

        buy_reason = order.reason
        if order.override_strategy_cooldown and order.cooldown_overridden_reason:
            buy_reason = f"{buy_reason} [COOLDOWN_OVERRIDE:{order.cooldown_overridden_reason}]"
        if order.low_volume_advisory:
            vol_str = f"${order.volume_1h_at_entry_usd:,.0f}" if order.volume_1h_at_entry_usd is not None else "LOW"
            buy_reason = f"{buy_reason} [LOW_VOLUME_1H_ADVISORY:{vol_str}]"

        st = ledger.apply_trade_settlement(
            lane=order.lane,
            side="BUY",
            mint=order.mint,
            sol_delta=sol_delta,
            pnl_delta=pnl_delta,
            updated_position=pos.model_dump(),
            opened_at=now_iso,
            target_focus_state=FocusState.IN_POSITION.value if order.lane == "chart_slot" else None,
            reservation_id=res.reservation_id,
            intent_id=intent_id,
            intent_final_status=intent_final,
            remove_from_watchlist=True,
            trade_row={
                "timestamp": now_iso,
                "mode": mode,
                "side": "BUY",
                "mint": order.mint,
                "symbol": order.symbol,
                "in_amount": order.amount_atomic,
                "out_amount": out_amount,
                "sol_value": round(required_sol, 6),
                "reason": buy_reason,
                "tx_signature": tx_sig,
                "rationale": order.rationale,
                "strategy": order.strategy,
                "triggering_wallets": order.triggering_wallets,
                "opened_at": now_iso,
                "jupiter_price_impact_raw": price_impact_raw,
                "pair_address": order.pair_address,
                "dex_id": order.dex_id,
                "tx_fee_sol": fee_sol,
                "fee_status": fee_status,
                "entry_origin": order.entry_origin,
                "exit_origin": order.entry_origin,
                "entry_confidence": order.entry_confidence,
                "entry_assessment_source": pos.entry_assessment_source,
                "entry_assessed_at": pos.entry_assessed_at,
                "confidence_band": pos.confidence_band,
            },
            now=now_dt,
        )
        released = True

        db.log_action(
            mode=mode,
            action="REENTRY_BUY" if order.is_reentry_same_mint else "BUY",
            symbol=order.symbol,
            asset_id=order.mint,
            qty=out_amount,
            notional=round(required_sol, 6),
            price_or_value=round(required_sol, 6),
            strategy=order.strategy,
            reason=buy_reason,
            triggering_whales=",".join(order.triggering_wallets) if order.triggering_wallets else None,
            jupiter_price_impact_raw=price_impact_raw,
            pair_address=order.pair_address,
            dex_id=order.dex_id,
            router=router or None,
            route_pool_keys=",".join(route_keys) if route_keys else None,
            pool_route_status=route_status,
            quote_requested_at=quote_requested_at,
            quote_responded_at=quote_responded_at,
        )
        db.log_discovery_events_batch(
            [
                {
                    "mint": order.mint,
                    "symbol": order.symbol,
                    "discovery_source": order.entry_origin,
                    "stage": "EXECUTION",
                    "disposition": "EXECUTED",
                    "reason": buy_reason or "BUY_EXECUTED",
                    "liq_usd": order.entry_liquidity_usd,
                    "provenance": f"executor:{mode}",
                }
            ],
            max_rows=config.DISCOVERY_TELEMETRY_MAX_ROWS,
        )
        logger.info(
            "[Executor] BUY %s ($%s) %.4f SOL -> %d tokens | strat=%s | sig=%s",
            order.mint[:8],
            order.symbol,
            required_sol,
            out_amount,
            order.strategy,
            tx_sig,
        )
        trade_id_out: Optional[str] = None
        try:
            with db._lock:
                trow = db._conn.execute(
                    "SELECT id FROM trades WHERE mint = ? AND side = 'BUY' AND opened_at = ? ORDER BY id DESC LIMIT 1",
                    [order.mint, now_iso],
                ).fetchone()
                if trow is not None:
                    trade_id_out = str(trow[0])
        except Exception:
            trade_id_out = None
        return {
            "executed": True,
            "side": "BUY",
            "tx_signature": tx_sig,
            "trade_id": trade_id_out,
            "state": st,
        }
    finally:
        if not released:
            ledger.release_buy_reservation(res.reservation_id)


async def _execute_exit(
    order: PendingOrder,
    *,
    config: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    now_dt: datetime,
    now_iso: str,
    mode: str,
) -> dict[str, Any]:
    if config.MANUAL_ONLY_EXECUTION_AUTHORITY:
        if mode != "paper":
            return {"executed": False, "reason": "MANUAL_TERMINAL_PAPER_ONLY"}
        is_manual_sell = order.exit_origin == "MANUAL" and order.authorization_origin in ("MANUAL_USER", "AUTONOMOUS")
        is_user_prot = order.authorization_origin == "USER_CONDITIONAL_PROTECTION"
        if not (is_manual_sell or is_user_prot):
            return {"executed": False, "reason": "AUTONOMOUS_EXIT_PROHIBITED"}
    st_before = db.get_state(now=now_dt)
    lane_list = st_before["chart_positions"] if order.lane == "chart_slot" else st_before["whale_positions"]
    existing_pos = next(
        (p for p in lane_list if p.get("mint") == order.mint and (not order.opened_at or p.get("opened_at") == order.opened_at)),
        None,
    )
    guard, blocked = ledger.acquire_exit_guard(
        lane=order.lane,
        mint=order.mint,
        side=order.side,  # type: ignore[arg-type]
        opened_at=order.opened_at,
        caller_pos=existing_pos,
        allow_repeat_partial=(
            order.exit_origin == "MANUAL"
            or order.authorization_origin == "USER_CONDITIONAL_PROTECTION"
        ),
    )
    if blocked or guard is None or existing_pos is None:
        return {"executed": False, "reason": "DUPLICATE_OR_MISSING_EXIT"}

    committed = False
    try:
        live_tokens_avail = int(existing_pos.get("token_amount") or 0)
        eff_amount_atomic = min(order.amount_atomic, live_tokens_avail) if live_tokens_avail > 0 else order.amount_atomic
        keypair = (
            Keypair.from_base58_string(config.SOLANA_PRIVATE_KEY_BS58.strip())
            if mode == "live" and config.SOLANA_PRIVATE_KEY_BS58.strip()
            else None
        )
        quote_requested_at = utc_now().isoformat()
        order_resp = await jupiter.fetch_swap_order(
            http_client,
            input_mint=order.mint,
            output_mint=WSOL_MINT,
            amount_atomic=eff_amount_atomic,
            taker=str(keypair.pubkey()) if keypair else None,
        )
        quote_responded_at = utc_now().isoformat()

        price_impact_raw = str((order_resp or {}).get("priceImpactPct") or "")
        router = str((order_resp or {}).get("router") or "")
        route_keys = [
            str(((hop or {}).get("swapInfo") or {}).get("ammKey") or "")
            for hop in ((order_resp or {}).get("routePlan") or [])
            if ((hop or {}).get("swapInfo") or {}).get("ammKey")
        ]
        if mode == "paper":
            raw_out = (order_resp or {}).get("outAmount")
            try:
                out_lamports = int(raw_out) if raw_out is not None else 0
            except (TypeError, ValueError):
                out_lamports = 0
            if out_lamports <= 0:
                # Never fabricate a paper settlement without an executable quote; preserve position & pending exit
                updated_lane = []
                for p in lane_list:
                    pc = dict(p)
                    if pc.get("mint") == order.mint and (
                        not order.opened_at or pc.get("opened_at") == order.opened_at
                    ):
                        pc["pending_exit_reason"] = order.reason
                    updated_lane.append(pc)
                ledger.update_lane_positions_only(lane=order.lane, positions=updated_lane)
                logger.warning(
                    "[Executor] Paper %s quote unavailable for $%s (%s) — preserving position with pending_exit_reason=%s",
                    order.side,
                    order.symbol,
                    order.mint[:8],
                    order.reason,
                )
                return {"executed": False, "reason": "PAPER_EXIT_QUOTE_UNAVAILABLE"}
            received_sol = out_lamports / 1e9
            tx_sig = f"paper-{order.side}-{order.mint[:8]}-{uuid.uuid4().hex[:6]}"
            fee_sol: Optional[float] = config.PAPER_TX_FEE_SOL
            fee_status = "PAPER_ASSUMED"
        else:
            if not order_resp or not keypair:
                return {"executed": False, "reason": "LIVE_EXIT_QUOTE_FAILED"}
            signed_b64, tx_sig = derive_and_validate_single_signer_tx(order_resp, keypair=keypair)
            exec_resp = await jupiter.execute_swap_order(
                http_client,
                signed_transaction=signed_b64,
                request_id=str(order_resp.get("requestId") or ""),
            )
            if not exec_resp or str(exec_resp.get("status") or "").lower() not in ("success", "confirmed"):
                return {"executed": False, "reason": "LIVE_EXIT_EXECUTE_FAILED"}
            received_sol = int(exec_resp.get("outputAmountResult") or order_resp.get("outAmount") or 0) / 1e9
            fee_sol = None
            fee_status = "UNKNOWN"

        net_received = received_sol - float(fee_sol or 0.0)
        init_sol = float(existing_pos.get("initial_entry_sol") or existing_pos.get("entry_sol") or 0.0)

        if order.side == "PARTIAL_SELL":
            rem_tokens_before = max(int(existing_pos.get("token_amount") or 1), 1)
            frac = min(1.0, eff_amount_atomic / rem_tokens_before)
            active_basis_before = active_cost_basis_sol(existing_pos)
            cost_of_sold = active_basis_before * frac
            partial_pnl = round(received_sol - cost_of_sold - float(fee_sol or 0.0), 6)
            pnl_pct = round((partial_pnl / cost_of_sold) * 100.0, 2) if cost_of_sold > 0 else 0.0

            updated_pos = dict(existing_pos)
            remaining_tokens = max(0, int(existing_pos.get("token_amount") or 0) - eff_amount_atomic)
            remaining_basis = max(0.0, active_basis_before - cost_of_sold)
            remaining_val = max(0.0, float(existing_pos.get("current_sol_value") or received_sol * 2.0) - received_sol)
            auto_arm = (
                order.exit_origin != "MANUAL"
                and str(existing_pos.get("management_ownership") or "AI_MANAGED").upper() == "AI_MANAGED"
            )
            updated_pos.update(
                {
                    "token_amount": remaining_tokens,
                    "partial_tp_taken": True,
                    "remaining_cost_basis_sol": round(remaining_basis, 6),
                    "realized_partial_pnl_sol": round(
                        float(existing_pos.get("realized_partial_pnl_sol") or 0.0) + partial_pnl, 6
                    ),
                    "accumulated_fees_sol": round(
                        float(existing_pos.get("accumulated_fees_sol") or 0.0) + float(fee_sol or 0.0), 6
                    ),
                    "current_sol_value": round(remaining_val, 6),
                    "peak_sol_value": round(remaining_val, 6),
                    "breakeven_armed": True if auto_arm else bool(existing_pos.get("breakeven_armed", False)),
                    "trail_armed": True if auto_arm else bool(existing_pos.get("trail_armed", False)),
                }
            )
            pnl_delta = partial_pnl
            target_focus = FocusState.IN_POSITION.value if order.lane == "chart_slot" else None
        else:
            cost_basis = active_cost_basis_sol(existing_pos)
            pnl_sol = round(received_sol - cost_basis - float(fee_sol or 0.0), 6)
            pnl_pct = round((pnl_sol / cost_basis) * 100.0, 2) if cost_basis > 0 else 0.0
            pnl_delta = pnl_sol

            if order.lane == "chart_slot" and order.target_state == FocusState.WATCHING_REENTRY.value:
                updated_pos = dict(existing_pos)
                updated_pos.update(
                    {
                        "token_amount": 0,
                        "reference_token_amount": int(existing_pos.get("reference_token_amount") or existing_pos.get("token_amount") or 0),
                        "retrace_low_sol": round(received_sol, 6),
                        "run_peak_sol": round(float(existing_pos.get("peak_sol_value") or received_sol), 6),
                        "watch_started_at": now_iso,
                    }
                )
                target_focus = None
            else:
                updated_pos = None
                target_focus = None

        st = ledger.apply_trade_settlement(
            lane=order.lane,
            side=order.side,  # type: ignore[arg-type]
            mint=order.mint,
            sol_delta=net_received,
            pnl_delta=pnl_delta,
            updated_position=updated_pos,
            opened_at=existing_pos.get("opened_at"),
            target_focus_state=target_focus,
            trade_row={
                "timestamp": now_iso,
                "mode": mode,
                "side": order.side,
                "mint": order.mint,
                "symbol": order.symbol,
                "in_amount": eff_amount_atomic,
                "out_amount": int(round(received_sol * 1e9)),
                "sol_value": round(received_sol, 6),
                "pnl_sol": pnl_delta,
                "pnl_pct": pnl_pct,
                "reason": order.reason,
                "tx_signature": tx_sig,
                "rationale": order.rationale,
                "strategy": order.strategy,
                "triggering_wallets": order.triggering_wallets,
                "opened_at": existing_pos.get("opened_at"),
                "jupiter_price_impact_raw": price_impact_raw,
                "pair_address": order.pair_address,
                "dex_id": order.dex_id,
                "tx_fee_sol": fee_sol,
                "fee_status": fee_status,
                "entry_origin": str(existing_pos.get("entry_origin") or order.entry_origin or "AI").upper(),
                "exit_origin": str(order.exit_origin or "AI").upper(),
            },
            now=now_dt,
        )
        committed = True

        if order.side == "SELL" and updated_pos is None:
            db.cancel_conditional_orders_for_position(
                order.mint,
                position_opened_at=existing_pos.get("opened_at"),
                reason="POSITION_CLOSED",
            )

        if order.apply_cooldown:
            db.set_cooldown(order.mint, minutes=config.COOLDOWN_HOURS * 60.0, reason=order.reason, now=now_dt)

        execution_completed_at = utc_now().isoformat()
        quote_age_ms = _ms_between(quote_responded_at, execution_completed_at)
        quote_age_s = round(quote_age_ms / 1000.0, 3) if quote_age_ms is not None else None
        trigger_to_quote_ms = _ms_between(order.decision_at, quote_requested_at)
        execution_delay_ms = _ms_between(order.decision_at or order.queued_at, execution_completed_at)
        quote_deterioration_sol = (
            round(received_sol - float(order.monitor_sol_value), 6)
            if order.monitor_sol_value is not None
            else None
        )

        db.log_action(
            mode=mode,
            action=order.side,
            symbol=order.symbol,
            asset_id=order.mint,
            qty=eff_amount_atomic,
            notional=round(received_sol, 6),
            price_or_value=round(received_sol, 6),
            pnl_amount=pnl_delta,
            pnl_pct=pnl_pct,
            strategy=order.strategy,
            reason=order.reason,
            position_mfe_pct=existing_pos.get("mfe_pct"),
            position_mae_pct=existing_pos.get("mae_pct"),
            jupiter_price_impact_raw=price_impact_raw or None,
            monitor_sol_value=order.monitor_sol_value,
            price_source=order.price_source,
            pair_address=order.pair_address,
            dex_id=order.dex_id,
            router=router or None,
            route_pool_keys=",".join(route_keys) if route_keys else None,
            quote_requested_at=quote_requested_at,
            quote_responded_at=quote_responded_at,
            breach_observed_at=order.breach_observed_at,
            decision_at=order.decision_at,
            queued_at=order.queued_at,
            execution_completed_at=execution_completed_at,
            quote_age_s=quote_age_s,
            trigger_to_quote_ms=trigger_to_quote_ms,
            execution_delay_ms=execution_delay_ms,
            quote_deterioration_sol=quote_deterioration_sol,
            monitor_tick_id=order.monitor_tick_id,
        )
        logger.info(
            "[Executor] %s %s ($%s) -> %.4f SOL | pnl=%+.4f SOL (%.1f%%) | reason=%s",
            order.side,
            order.mint[:8],
            order.symbol,
            received_sol,
            pnl_delta,
            pnl_pct,
            order.reason,
        )
        return {"executed": True, "side": order.side, "tx_signature": tx_sig, "pnl_sol": pnl_delta, "state": st}
    finally:
        ledger.finalize_exit_guard(guard, committed=committed)
