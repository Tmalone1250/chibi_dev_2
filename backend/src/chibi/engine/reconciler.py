"""Durable order_intents startup & failure reconciliation against Solana RPC."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from chibi.clients.solana_rpc import (
    AttributionAmbiguousError,
    SolanaRpcClient,
    attribute_transaction_balances,
)
from chibi.config import AgentConfig
from chibi.domain.models import ActivePosition, FocusState
from chibi.domain.pool_identity import resolve_pool_identity_status
from chibi.storage.database import AgentDatabase, utc_now
from chibi.storage.ledger import StateLedger

logger = logging.getLogger("chibi.engine.reconciler")

RFQ_RECONCILE_GRACE_SECONDS = 15.0


async def reconcile_unresolved_intents(
    db: AgentDatabase,
    ledger: StateLedger,
    *,
    config: AgentConfig,
    http_client: httpx.AsyncClient,
) -> list[dict[str, Any]]:
    """Reconcile all non-terminal live order_intents via Solana RPC (all RPC outside db._lock)."""
    intents = db.get_unresolved_order_intents()
    if not intents:
        return []

    rpc = SolanaRpcClient(config.SOLANA_RPC_URL)
    results: list[dict[str, Any]] = []
    for intent in intents:
        res = await reconcile_single_intent(
            intent, db=db, ledger=ledger, rpc=rpc, http_client=http_client
        )
        results.append(res)
    return results


async def reconcile_single_intent(
    intent: dict[str, Any],
    *,
    db: AgentDatabase,
    ledger: StateLedger,
    rpc: SolanaRpcClient,
    http_client: httpx.AsyncClient,
) -> dict[str, Any]:
    intent_id = intent["intent_id"]
    status = intent["status"]
    res_id = intent.get("reservation_id")

    if status in ("CONFIRMED", "FAILED", "RECONCILED"):
        return {"intent_id": intent_id, "status": status}

    if status == "PREPARED":
        db.transition_order_intent(intent_id, status="FAILED", error_detail="ABORTED_BEFORE_BROADCAST")
        ledger.release_buy_reservation(res_id)
        return {"intent_id": intent_id, "status": "FAILED"}

    snap = dict(intent.get("order_snapshot") or {})
    if status == "SETTLEMENT_PENDING_PERSISTENCE":
        return _settle_reconciled(intent, snap, db=db, ledger=ledger)

    tx_sig = intent.get("tx_signature")
    if not tx_sig:
        db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail="MISSING_SIGNATURE")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    try:
        sig_status = await rpc.get_signature_status(http_client, tx_sig)
    except Exception as exc:
        db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail=f"RPC_ERR:{exc}")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    if sig_status is None:
        expired = await _is_intent_expired(intent, rpc=rpc, http_client=http_client)
        if expired:
            db.transition_order_intent(intent_id, status="FAILED", error_detail="EXPIRED_WITHOUT_ONCHAIN_STATUS")
            ledger.release_buy_reservation(res_id)
            return {"intent_id": intent_id, "status": "FAILED"}
        db.transition_order_intent(intent_id, status="UNRESOLVED")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    conf = str(sig_status.get("confirmationStatus") or "").lower()
    if conf not in ("confirmed", "finalized"):
        db.transition_order_intent(intent_id, status="UNRESOLVED")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    try:
        tx_obj = await rpc.get_transaction(http_client, tx_sig, commitment=conf)
    except Exception as exc:
        db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail=f"GET_TX_ERR:{exc}")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    if tx_obj is None:
        db.transition_order_intent(intent_id, status="UNRESOLVED")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    if sig_status.get("err") is not None:
        tx_err = (tx_obj.get("meta") or {}).get("err")
        if tx_err is not None and tx_err == sig_status["err"]:
            db.transition_order_intent(intent_id, status="FAILED", error_detail=f"ONCHAIN_ERR:{tx_err}")
            ledger.release_buy_reservation(res_id)
            return {"intent_id": intent_id, "status": "FAILED"}
        db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail="ERR_MISMATCH")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    try:
        attr = attribute_transaction_balances(
            tx_obj,
            taker_pubkey=str(intent.get("taker_pubkey") or ""),
            target_mint=intent["mint"],
            expected_decimals=intent.get("token_decimals"),
        )
    except AttributionAmbiguousError as exc:
        db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail=str(exc))
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    if attr.out_tokens <= 0 or attr.swap_principal_sol <= 0:
        db.transition_order_intent(intent_id, status="UNRESOLVED", error_detail="NON_POSITIVE_ATTRIBUTION")
        return {"intent_id": intent_id, "status": "UNRESOLVED"}

    snap["reconciled_out_tokens"] = attr.out_tokens
    snap["reconciled_entry_sol"] = attr.swap_principal_sol
    snap["reconciled_decimals"] = attr.decimals
    snap["reconciled_network_fee_sol"] = attr.network_fee_sol
    db.transition_order_intent(intent_id, status="SETTLEMENT_PENDING_PERSISTENCE", order_snapshot=snap)
    return _settle_reconciled(intent, snap, db=db, ledger=ledger)


async def _is_intent_expired(
    intent: dict[str, Any],
    *,
    rpc: SolanaRpcClient,
    http_client: httpx.AsyncClient,
) -> bool:
    router = str(intent.get("router") or "").lower()
    if router == "jupiterz" and intent.get("expire_at"):
        try:
            exp_dt = datetime.fromisoformat(str(intent["expire_at"]))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            return utc_now().timestamp() > (exp_dt.timestamp() + RFQ_RECONCILE_GRACE_SECONDS)
        except Exception:
            return False
    lvbh = intent.get("last_valid_block_height")
    if lvbh is not None:
        try:
            cur_bh = await rpc.get_block_height(http_client, commitment="finalized")
            return cur_bh > int(lvbh)
        except Exception:
            return False
    return False


def _settle_reconciled(
    intent: dict[str, Any],
    snap: dict[str, Any],
    *,
    db: AgentDatabase,
    ledger: StateLedger,
) -> dict[str, Any]:
    now_iso = utc_now().isoformat()
    out_tokens = int(snap["reconciled_out_tokens"])
    entry_sol = float(snap["reconciled_entry_sol"])
    decimals = int(snap.get("reconciled_decimals") or intent.get("token_decimals") or 6)
    fee_sol = snap.get("reconciled_network_fee_sol")

    pos = ActivePosition(
        slot=intent["lane"],
        mint=intent["mint"],
        symbol=intent["symbol"],
        pair_address=intent.get("pair_address"),
        dex_id=intent.get("dex_id"),
        pool_identity_status=resolve_pool_identity_status(intent.get("pair_address"), intent["mint"]),  # type: ignore[arg-type]
        strategy=intent.get("strategy", "SCALPER"),
        opened_at=now_iso,
        token_amount=out_tokens,
        reference_token_amount=out_tokens,
        token_decimals=decimals,
        entry_sol=round(entry_sol, 6),
        initial_entry_sol=round(entry_sol, 6),
        remaining_cost_basis_sol=round(entry_sol, 6),
        entry_fee_sol=float(fee_sol) if fee_sol is not None else None,
        fee_accounting_status="OBSERVED" if fee_sol is not None else "UNKNOWN",
        current_sol_value=round(entry_sol, 6),
        peak_sol_value=round(entry_sol, 6),
    )

    ledger.apply_trade_settlement(
        lane=intent["lane"],
        side="BUY",
        mint=intent["mint"],
        sol_delta=-entry_sol,
        pnl_delta=0.0,
        updated_position=pos.model_dump(),
        opened_at=now_iso,
        target_focus_state=FocusState.IN_POSITION.value if intent["lane"] == "chart_slot" else None,
        reservation_id=intent.get("reservation_id"),
        intent_id=intent["intent_id"],
        intent_final_status="RECONCILED",
        remove_from_watchlist=True,
        trade_row={
            "timestamp": now_iso,
            "mode": "live",
            "side": "BUY",
            "mint": intent["mint"],
            "symbol": intent["symbol"],
            "in_amount": int(intent["amount_atomic"]),
            "out_amount": out_tokens,
            "sol_value": round(entry_sol, 6),
            "reason": "RECONCILED_LIVE_BUY",
            "tx_signature": intent.get("tx_signature"),
            "strategy": intent.get("strategy", "SCALPER"),
            "opened_at": now_iso,
            "pair_address": intent.get("pair_address"),
            "dex_id": intent.get("dex_id"),
            "tx_fee_sol": float(fee_sol) if fee_sol is not None else None,
            "fee_status": "OBSERVED" if fee_sol is not None else "UNKNOWN",
        },
    )
    return {"intent_id": intent["intent_id"], "status": "RECONCILED"}
