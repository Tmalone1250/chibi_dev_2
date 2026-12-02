"""Authenticated paper-only Trading Terminal API endpoints."""

from __future__ import annotations

import hmac
import uuid
from datetime import timedelta
from typing import Any, Callable, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from chibi.clients.dexscreener import fetch_dexscreener_pairs_batched, select_pinned_dexscreener_pair
from chibi.clients.geckoterminal import ELIGIBLE_OHLCV_SOURCES, GeckoTerminalClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import FocusState, PendingOrder
from chibi.domain.pool_identity import WSOL_MINT
from chibi.engine.executor import execute_pending_order
from chibi.storage.database import AgentDatabase, utc_now
from chibi.storage.ledger import StateLedger
from chibi.strategies.safety_gate import SafetyGate


class ModeSwitchRequest(BaseModel):
    operating_mode: Literal["AUTO", "ASSISTED", "MANUAL"]


class QuoteRequest(BaseModel):
    side: Literal["BUY", "SELL"]
    mint: str
    amount_sol: Optional[float] = None
    sell_pct: Optional[float] = None
    token_amount: Optional[int] = None
    pair_address: Optional[str] = None


class OrderProtectionConfig(BaseModel):
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    trailing_stop_pct: Optional[float] = None
    stop_loss_price_usd: Optional[float] = None
    take_profit_price_usd: Optional[float] = None
    management_ownership: Literal["AI_MANAGED", "OPERATOR_MANAGED"] = "OPERATOR_MANAGED"


class TerminalOrderRequest(BaseModel):
    side: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT_BUY", "LIMIT_SELL", "STOP_LOSS", "TAKE_PROFIT", "TRAILING_STOP"] = "MARKET"
    mint: str
    symbol: Optional[str] = None
    pair_address: Optional[str] = None
    dex_id: Optional[str] = None
    amount_sol: Optional[float] = None
    token_amount: Optional[int] = None
    sell_pct: Optional[float] = None
    limit_price_usd: Optional[float] = None
    trigger_price_usd: Optional[float] = None
    trailing_pct: Optional[float] = None
    management_ownership: Literal["AI_MANAGED", "OPERATOR_MANAGED"] = "OPERATOR_MANAGED"
    override_strategy_cooldown: bool = False
    protection: Optional[OrderProtectionConfig] = None
    idempotency_key: Optional[str] = None


class ModifyConditionalOrderRequest(BaseModel):
    limit_price_usd: Optional[float] = None
    trigger_price_usd: Optional[float] = None
    trailing_pct: Optional[float] = None
    sell_pct: Optional[float] = None


class OwnershipRequest(BaseModel):
    management_ownership: Literal["AI_MANAGED", "OPERATOR_MANAGED"]
    opened_at: Optional[str] = None


class ProtectionUpdateRequest(BaseModel):
    opened_at: Optional[str] = None
    set_breakeven: bool = False
    stop_loss_pct: Optional[float] = None
    stop_loss_price_usd: Optional[float] = None
    take_profit_pct: Optional[float] = None
    take_profit_price_usd: Optional[float] = None
    trailing_stop_pct: Optional[float] = None


class QuickSellRequest(BaseModel):
    sell_pct: float = Field(gt=0.0, le=100.0)
    opened_at: Optional[str] = None


class ProposalActionRequest(BaseModel):
    management_ownership: Optional[Literal["AI_MANAGED", "OPERATOR_MANAGED"]] = None


def _pick_best_pair(
    pairs: list[dict[str, Any]],
    *,
    mint: str,
    pair_address: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    pinned, status = select_pinned_dexscreener_pair(pairs, mint=mint, pair_address=pair_address)
    if pinned and status in ("MATCHED", "INCOMPLETE_DATA"):
        return pinned
    matching = [
        p
        for p in pairs
        if str((p.get("baseToken") or {}).get("address") or "") == mint
    ]
    if not matching:
        return None
    matching.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0), reverse=True)
    return matching[0]


def _find_open_position(
    st: dict[str, Any],
    *,
    mint: str,
    opened_at: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], Literal["chart_slot", "whale_slot"]]:
    for lane_key, slot_name in (("chart_positions", "chart_slot"), ("whale_positions", "whale_slot")):
        for pos in st.get(lane_key) or []:
            if pos.get("mint") == mint and int(pos.get("token_amount") or 0) > 0:
                if not opened_at or pos.get("opened_at") == opened_at:
                    return pos, slot_name  # type: ignore[return-value]
    return None, "chart_slot"


def build_terminal_router(
    cfg: AgentConfig,
    db: AgentDatabase,
    ledger: StateLedger,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    safety_gate: SafetyGate,
    get_http_client: Callable[[], httpx.AsyncClient],
) -> APIRouter:
    router = APIRouter(prefix="/api/terminal", tags=["terminal"])

    def verify_operator_paper_auth(
        authorization: Optional[str] = Header(default=None),
        x_operator_key: Optional[str] = Header(default=None),
    ) -> None:
        # Strict server-side paper-only guard on EVERY trading terminal endpoint
        if cfg.EXECUTION_MODE != "paper":
            raise HTTPException(
                status_code=403,
                detail="CHIBI Trading Terminal operator controls are strictly restricted to paper mode.",
            )
        expected = (cfg.OPERATOR_API_KEY or cfg.TELEMETRY_API_KEY or "").strip()
        if not expected:
            return
        raw = (x_operator_key or authorization or "").strip()
        if raw.lower().startswith("bearer "):
            token = raw[7:].strip()
        else:
            token = raw
        if not token or not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing operator API key")

    dep = [Depends(verify_operator_paper_auth)]

    @router.get("/state", dependencies=dep)
    def get_terminal_state() -> dict[str, Any]:
        st = db.get_state()
        capital = ledger.get_capital_summary()
        return {
            "operating_mode": st.get("operating_mode", "AUTO"),
            "execution_mode": cfg.EXECUTION_MODE,
            "capital": capital,
            "pending_orders": db.list_conditional_orders(active_only=False, limit=100),
            "assisted_proposals": db.list_assisted_proposals(status="PENDING", limit=25),
            "active_cooldowns": db.get_active_cooldowns(vampire_mode=cfg.vampire_mode()),
            "vampire_assessment_mode": cfg.vampire_mode(),
            "audit_log": db.get_operator_audit_log(limit=50),
            "ai_only_summary": db.get_closed_trades_summary(ai_only=True),
            "combined_summary": db.get_closed_trades_summary(ai_only=False),
            "risk_floors": {
                "hard_stop_loss_pct": cfg.HARD_STOP_LOSS_PCT,
                "max_chart_positions": cfg.MAX_CHART_POSITIONS,
                "max_open_positions": cfg.MAX_OPEN_POSITIONS,
                "paper_tx_fee_sol": cfg.PAPER_TX_FEE_SOL,
                "default_trade_size_sol": cfg.TRADE_SIZE_SOL,
            },
        }

    @router.post("/mode", dependencies=dep)
    def switch_operating_mode(
        req: ModeSwitchRequest,
        x_idempotency_key: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        new_mode = db.set_operating_mode(req.operating_mode)
        db.log_operator_action(
            "MODE_SWITCH",
            detail=f"Switched operating_mode to {new_mode}",
            idempotency_key=x_idempotency_key,
        )
        return {"ok": True, "operating_mode": new_mode}

    @router.post("/quote", dependencies=dep)
    async def preview_quote(req: QuoteRequest) -> dict[str, Any]:
        mint = req.mint.strip()
        if not mint:
            raise HTTPException(status_code=400, detail="mint is required")

        http_client = get_http_client()
        now_dt = utc_now()
        pairs = await fetch_dexscreener_pairs_batched(http_client, cfg, [mint])
        best_pair = _pick_best_pair(pairs, mint=mint, pair_address=req.pair_address)
        price_usd = float((best_pair or {}).get("priceUsd") or 0.0) if best_pair else 0.0
        liq_usd = float(((best_pair or {}).get("liquidity") or {}).get("usd") or 0.0) if best_pair else 0.0
        mc_usd = float((best_pair or {}).get("marketCap") or (best_pair or {}).get("fdv") or 0.0) if best_pair else 0.0
        symbol = str(((best_pair or {}).get("baseToken") or {}).get("symbol") or mint[:6])
        pair_addr = (best_pair or {}).get("pairAddress") or req.pair_address
        dex_id = (best_pair or {}).get("dexId")

        safety_rep = await safety_gate.check_token_safety(http_client, mint)
        cooldown_detail = db.get_cooldown_detail(mint, now=now_dt, vampire_mode=cfg.vampire_mode())

        if req.side == "BUY":
            sol_amt = float(req.amount_sol or 0.0)
            if sol_amt <= 0:
                raise HTTPException(status_code=400, detail="amount_sol must be > 0 for BUY quote")
            amount_atomic = int(round(sol_amt * 1e9))
            order_resp = await jupiter.fetch_swap_order(
                http_client,
                input_mint=WSOL_MINT,
                output_mint=mint,
                amount_atomic=amount_atomic,
            )
            if not order_resp or int(order_resp.get("outAmount") or 0) <= 0:
                raise HTTPException(status_code=503, detail="Executable Jupiter quote currently unavailable")
            out_atomic = int(order_resp["outAmount"])
            _, dec_map = await jupiter.fetch_prices_in_sol(http_client, [mint])
            decimals = int(dec_map.get(mint, 6))
            est_tokens = out_atomic / (10**decimals)
            return {
                "side": "BUY",
                "mint": mint,
                "symbol": symbol,
                "pair_address": pair_addr,
                "dex_id": dex_id,
                "amount_sol": round(sol_amt, 6),
                "estimated_out_atomic": out_atomic,
                "estimated_tokens": est_tokens,
                "token_decimals": decimals,
                "price_usd": price_usd if price_usd > 0 else None,
                "liquidity_usd": liq_usd,
                "market_cap_usd": mc_usd,
                "price_impact_pct": float(order_resp.get("priceImpactPct") or 0.0),
                "slippage_bps": int(order_resp.get("slippageBps") or 0),
                "estimated_fee_sol": cfg.PAPER_TX_FEE_SOL,
                "router": str(order_resp.get("router") or "jupiter"),
                "safety_passed": safety_rep.passed,
                "safety_reasons": safety_rep.reasons,
                "cooldown": cooldown_detail,
                "quoted_at": now_dt.isoformat(),
                "expires_at": (now_dt + timedelta(seconds=20)).isoformat(),
            }
        else:
            st = db.get_state(now=now_dt)
            pos, _ = _find_open_position(st, mint=mint)
            if pos is None:
                raise HTTPException(status_code=404, detail="No open position found for this mint")
            rem_tokens = int(pos.get("token_amount") or 0)
            decimals = int(pos.get("token_decimals") or 6)
            if req.sell_pct is not None and req.sell_pct > 0:
                sell_atomic = rem_tokens if req.sell_pct >= 99.9 else max(1, int(rem_tokens * (req.sell_pct / 100.0)))
            elif req.token_amount is not None and req.token_amount > 0:
                sell_atomic = min(rem_tokens, int(req.token_amount))
            else:
                sell_atomic = rem_tokens

            order_resp = await jupiter.fetch_swap_order(
                http_client,
                input_mint=mint,
                output_mint=WSOL_MINT,
                amount_atomic=sell_atomic,
            )
            if not order_resp or int(order_resp.get("outAmount") or 0) <= 0:
                raise HTTPException(status_code=503, detail="Executable Jupiter exit quote currently unavailable")
            out_lamports = int(order_resp["outAmount"])
            est_sol = out_lamports / 1e9
            return {
                "side": "SELL",
                "mint": mint,
                "symbol": str(pos.get("symbol") or symbol),
                "pair_address": pos.get("pair_address") or pair_addr,
                "dex_id": pos.get("dex_id") or dex_id,
                "sell_token_atomic": sell_atomic,
                "sell_tokens": sell_atomic / (10**decimals),
                "token_decimals": decimals,
                "estimated_sol": round(est_sol, 6),
                "estimated_net_sol": round(max(0.0, est_sol - cfg.PAPER_TX_FEE_SOL), 6),
                "price_usd": price_usd if price_usd > 0 else None,
                "liquidity_usd": liq_usd,
                "market_cap_usd": mc_usd,
                "price_impact_pct": float(order_resp.get("priceImpactPct") or 0.0),
                "slippage_bps": int(order_resp.get("slippageBps") or 0),
                "estimated_fee_sol": cfg.PAPER_TX_FEE_SOL,
                "router": str(order_resp.get("router") or "jupiter"),
                "safety_passed": safety_rep.passed,
                "safety_reasons": safety_rep.reasons,
                "quoted_at": now_dt.isoformat(),
                "expires_at": (now_dt + timedelta(seconds=20)).isoformat(),
            }

    @router.post("/order", dependencies=dep)
    async def submit_order(
        req: TerminalOrderRequest,
        x_idempotency_key: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        idem_key = (x_idempotency_key or req.idempotency_key or "").strip() or None
        if idem_key:
            prior = db.get_operator_idempotency_record(idem_key)
            if prior is not None:
                return {
                    "ok": True,
                    "duplicate": True,
                    "order_id": prior.get("order_id"),
                    "detail": prior.get("detail"),
                }

        mint = req.mint.strip()
        if not mint:
            raise HTTPException(status_code=400, detail="mint is required")

        prot = req.protection
        if prot and prot.stop_loss_pct is not None:
            if prot.stop_loss_pct <= 0 or prot.stop_loss_pct > cfg.HARD_STOP_LOSS_PCT:
                raise HTTPException(
                    status_code=400,
                    detail=f"stop_loss_pct must be between 0 and mandatory floor {cfg.HARD_STOP_LOSS_PCT:.2%}",
                )

        http_client = get_http_client()
        now_dt = utc_now()
        pairs = await fetch_dexscreener_pairs_batched(http_client, cfg, [mint])
        best_pair = _pick_best_pair(pairs, mint=mint, pair_address=req.pair_address)
        price_usd = float((best_pair or {}).get("priceUsd") or 0.0) if best_pair else 0.0
        liq_usd = float(((best_pair or {}).get("liquidity") or {}).get("usd") or 0.0) if best_pair else 0.0
        symbol = req.symbol or str(((best_pair or {}).get("baseToken") or {}).get("symbol") or mint[:6])
        pair_addr = req.pair_address or (best_pair or {}).get("pairAddress")
        dex_id = req.dex_id or (best_pair or {}).get("dexId")

        # --- MARKET ORDERS (immediate execution via shared executor) ---
        if req.order_type == "MARKET":
            if req.side == "BUY":
                sol_amt = float(req.amount_sol or 0.0)
                if sol_amt <= 0:
                    raise HTTPException(status_code=400, detail="amount_sol must be > 0")

                cd = db.get_cooldown_detail(mint, now=now_dt, vampire_mode=cfg.vampire_mode())
                used_cooldown_override = False
                overridden_reason: Optional[str] = None
                if cd is not None and not cd.get("advisory_non_blocking", False):
                    if not cd["override_eligible"]:
                        raise HTTPException(
                            status_code=400,
                            detail=f"SAFETY_COOLDOWN_VETO: {cd['reason']} (mandatory safety veto cannot be overridden)",
                        )
                    if not req.override_strategy_cooldown:
                        rem_min = max(1, int(round(cd["remaining_seconds"] / 60.0)))
                        raise HTTPException(
                            status_code=400,
                            detail=f"ON_COOLDOWN: {cd['reason']} (~{rem_min}m remaining). Enable 'Override Strategy Cooldown' to authorize this manual paper entry.",
                        )
                    used_cooldown_override = True
                    overridden_reason = str(cd["reason"])

                _, dec_map = await jupiter.fetch_prices_in_sol(http_client, [mint])
                decimals = int(dec_map.get(mint, 6))
                pending = PendingOrder(
                    lane="chart_slot",
                    side="BUY",
                    mint=mint,
                    symbol=symbol,
                    pair_address=pair_addr,
                    dex_id=dex_id,
                    amount_atomic=int(round(sol_amt * 1e9)),
                    token_decimals=decimals,
                    strategy="MANUAL_MARKET",
                    reason="MANUAL_MARKET_BUY",
                    rationale=(
                        f"Operator manual market BUY via CHIBI Trading Terminal (strategy cooldown overridden: {overridden_reason})"
                        if used_cooldown_override
                        else "Operator manual market BUY via CHIBI Trading Terminal"
                    ),
                    entry_origin="MANUAL",
                    management_ownership=req.management_ownership,
                    entry_price_usd=price_usd if price_usd > 0 else None,
                    stop_loss_pct=prot.stop_loss_pct if prot else None,
                    take_profit_pct=prot.take_profit_pct if prot else None,
                    trailing_stop_pct=prot.trailing_stop_pct if prot else None,
                    stop_loss_price_usd=prot.stop_loss_price_usd if prot else None,
                    take_profit_price_usd=prot.take_profit_price_usd if prot else None,
                    override_strategy_cooldown=used_cooldown_override,
                    cooldown_overridden_reason=overridden_reason,
                    entry_liquidity_usd=liq_usd,
                    target_state=FocusState.IN_POSITION.value,
                )
                res = await execute_pending_order(
                    pending,
                    config=cfg,
                    db=db,
                    ledger=ledger,
                    http_client=http_client,
                    jupiter=jupiter,
                    safety_gate=safety_gate,
                )
                if not res.get("executed"):
                    raise HTTPException(status_code=400, detail=str(res.get("reason") or "BUY_EXECUTION_FAILED"))
                db.log_operator_action(
                    "MANUAL_BUY_COOLDOWN_OVERRIDE" if used_cooldown_override else "MANUAL_MARKET_BUY",
                    mint=mint,
                    order_id=res.get("tx_signature"),
                    detail=(
                        f"BUY {sol_amt:.4f} SOL of ${symbol} ({req.management_ownership}) [COOLDOWN_OVERRIDE:{overridden_reason}]"
                        if used_cooldown_override
                        else f"BUY {sol_amt:.4f} SOL of ${symbol} ({req.management_ownership})"
                    ),
                    idempotency_key=idem_key,
                )
                return {
                    "ok": True,
                    "executed": True,
                    "tx_signature": res.get("tx_signature"),
                    "side": "BUY",
                    "cooldown_overridden": used_cooldown_override,
                    "cooldown_override_reason": overridden_reason,
                }
            else:
                st = db.get_state(now=now_dt)
                pos, slot_name = _find_open_position(st, mint=mint)
                if pos is None:
                    raise HTTPException(status_code=404, detail="No open position found for this mint")
                rem_tokens = int(pos["token_amount"])
                if req.sell_pct is not None and req.sell_pct > 0:
                    sell_atomic = rem_tokens if req.sell_pct >= 99.9 else max(1, int(rem_tokens * (req.sell_pct / 100.0)))
                elif req.token_amount is not None and req.token_amount > 0:
                    sell_atomic = min(rem_tokens, int(req.token_amount))
                else:
                    sell_atomic = rem_tokens
                is_full = sell_atomic >= rem_tokens
                pending = PendingOrder(
                    lane=slot_name,
                    side="SELL" if is_full else "PARTIAL_SELL",
                    mint=mint,
                    symbol=str(pos.get("symbol") or symbol),
                    pair_address=pos.get("pair_address") or pair_addr,
                    dex_id=pos.get("dex_id") or dex_id,
                    amount_atomic=sell_atomic,
                    token_decimals=int(pos.get("token_decimals") or 6),
                    strategy=str(pos.get("strategy") or "MANUAL_MARKET"),
                    reason="MANUAL_MARKET_SELL" if is_full else f"MANUAL_PARTIAL_SELL ({req.sell_pct or 0:.0f}%)",
                    rationale="Operator manual market SELL via CHIBI Trading Terminal",
                    entry_origin=str(pos.get("entry_origin") or "AI").upper(),  # type: ignore[arg-type]
                    exit_origin="MANUAL",
                    target_state=FocusState.SCANNING.value if is_full else FocusState.IN_POSITION.value,
                    apply_cooldown=False,
                    opened_at=pos.get("opened_at"),
                    entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
                )
                res = await execute_pending_order(
                    pending,
                    config=cfg,
                    db=db,
                    ledger=ledger,
                    http_client=http_client,
                    jupiter=jupiter,
                    safety_gate=safety_gate,
                )
                if not res.get("executed"):
                    raise HTTPException(status_code=400, detail=str(res.get("reason") or "SELL_EXECUTION_FAILED"))
                db.log_operator_action(
                    "MANUAL_MARKET_SELL",
                    mint=mint,
                    order_id=res.get("tx_signature"),
                    detail=f"{pending.side} ${pending.symbol} ({sell_atomic} atomic)",
                    idempotency_key=idem_key,
                )
                return {
                    "ok": True,
                    "executed": True,
                    "tx_signature": res.get("tx_signature"),
                    "side": pending.side,
                    "pnl_sol": res.get("pnl_sol"),
                }

        # --- LIMIT / CONDITIONAL ORDERS (persisted and evaluated by monitor loop) ---
        order_id = f"ord-{uuid.uuid4().hex[:10]}"
        if req.order_type == "LIMIT_BUY":
            if req.side != "BUY":
                raise HTTPException(status_code=400, detail="LIMIT_BUY requires side=BUY")
            sol_amt = float(req.amount_sol or 0.0)
            if sol_amt <= 0:
                raise HTTPException(status_code=400, detail="amount_sol must be > 0")
            if not req.limit_price_usd or req.limit_price_usd <= 0:
                raise HTTPException(status_code=400, detail="limit_price_usd must be > 0")
            cap = ledger.get_capital_summary()
            if cap["available_sol"] + 1e-9 < (sol_amt + cfg.PAPER_TX_FEE_SOL):
                raise HTTPException(status_code=400, detail="INSUFFICIENT_AVAILABLE_SOL")

            cd_lim = db.get_cooldown_detail(mint, now=now_dt, vampire_mode=cfg.vampire_mode())
            lim_override = False
            lim_override_reason: Optional[str] = None
            if cd_lim is not None and not cd_lim.get("advisory_non_blocking", False):
                if not cd_lim["override_eligible"]:
                    raise HTTPException(
                        status_code=400,
                        detail=f"SAFETY_COOLDOWN_VETO: {cd_lim['reason']} (mandatory safety veto cannot be overridden)",
                    )
                if not req.override_strategy_cooldown:
                    rem_min = max(1, int(round(cd_lim["remaining_seconds"] / 60.0)))
                    raise HTTPException(
                        status_code=400,
                        detail=f"ON_COOLDOWN: {cd_lim['reason']} (~{rem_min}m remaining). Enable 'Override Strategy Cooldown' to authorize.",
                    )
                lim_override = True
                lim_override_reason = str(cd_lim["reason"])

            created, is_new = db.create_conditional_order(
                {
                    "order_id": order_id,
                    "idempotency_key": idem_key,
                    "mint": mint,
                    "symbol": symbol,
                    "pair_address": pair_addr,
                    "dex_id": dex_id,
                    "side": "BUY",
                    "order_type": "LIMIT_BUY",
                    "amount_sol": round(sol_amt, 6),
                    "limit_price_usd": float(req.limit_price_usd),
                    "reserved_sol": round(sol_amt, 6),
                    "status": "PENDING",
                    "protection": {
                        **(prot.model_dump() if prot else {}),
                        "management_ownership": req.management_ownership,
                        "override_strategy_cooldown": lim_override,
                        "cooldown_overridden_reason": lim_override_reason,
                    },
                }
            )
            if is_new:
                db.log_operator_action(
                    "CREATE_LIMIT_BUY_COOLDOWN_OVERRIDE" if lim_override else "CREATE_LIMIT_BUY",
                    mint=mint,
                    order_id=created["order_id"],
                    detail=(
                        f"LIMIT_BUY {sol_amt:.4f} SOL @ ${req.limit_price_usd:.6f} [COOLDOWN_OVERRIDE:{lim_override_reason}]"
                        if lim_override
                        else f"LIMIT_BUY {sol_amt:.4f} SOL @ ${req.limit_price_usd:.6f}"
                    ),
                    idempotency_key=idem_key,
                )
            return {"ok": True, "duplicate": not is_new, "order": created}

        # Conditional SELL orders: LIMIT_SELL, STOP_LOSS, TAKE_PROFIT, TRAILING_STOP
        st = db.get_state(now=now_dt)
        pos, _ = _find_open_position(st, mint=mint)
        if pos is None:
            raise HTTPException(status_code=404, detail="No open position found for conditional SELL order")
        rem_tokens = int(pos["token_amount"])
        already_reserved = db.get_reserved_tokens_for_mint(mint)
        if req.sell_pct is not None and req.sell_pct > 0:
            sell_atomic = rem_tokens if req.sell_pct >= 99.9 else max(1, int(rem_tokens * (req.sell_pct / 100.0)))
        elif req.token_amount is not None and req.token_amount > 0:
            sell_atomic = min(rem_tokens, int(req.token_amount))
        else:
            sell_atomic = rem_tokens

        if already_reserved + sell_atomic > rem_tokens:
            raise HTTPException(
                status_code=400,
                detail="INSUFFICIENT_UNRESERVED_POSITION_TOKENS",
            )

        if req.order_type == "LIMIT_SELL" and (not req.limit_price_usd or req.limit_price_usd <= 0):
            raise HTTPException(status_code=400, detail="limit_price_usd must be > 0")
        if req.order_type in ("STOP_LOSS", "TAKE_PROFIT") and (not req.trigger_price_usd or req.trigger_price_usd <= 0):
            raise HTTPException(status_code=400, detail="trigger_price_usd must be > 0")
        if req.order_type == "TRAILING_STOP" and (not req.trailing_pct or req.trailing_pct <= 0 or req.trailing_pct >= 100):
            raise HTTPException(status_code=400, detail="trailing_pct must be between 0 and 100")

        created, is_new = db.create_conditional_order(
            {
                "order_id": order_id,
                "idempotency_key": idem_key,
                "mint": mint,
                "symbol": str(pos.get("symbol") or symbol),
                "pair_address": pos.get("pair_address") or pair_addr,
                "dex_id": pos.get("dex_id") or dex_id,
                "side": "SELL",
                "order_type": req.order_type,
                "token_amount": sell_atomic,
                "sell_pct": req.sell_pct,
                "trigger_price_usd": req.trigger_price_usd,
                "limit_price_usd": req.limit_price_usd,
                "trailing_pct": req.trailing_pct,
                "peak_price_usd": price_usd if (req.order_type == "TRAILING_STOP" and price_usd > 0) else None,
                "reserved_tokens": sell_atomic,
                "status": "PENDING",
                "position_opened_at": pos.get("opened_at"),
            }
        )
        if is_new:
            db.log_operator_action(
                f"CREATE_{req.order_type}",
                mint=mint,
                order_id=created["order_id"],
                detail=f"{req.order_type} ${created['symbol']} ({sell_atomic} atomic)",
                idempotency_key=idem_key,
            )
        return {"ok": True, "duplicate": not is_new, "order": created}

    @router.patch("/orders/{order_id}", dependencies=dep)
    def modify_conditional_order(order_id: str, req: ModifyConditionalOrderRequest) -> dict[str, Any]:
        existing = db.get_conditional_order(order_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Order not found")
        if existing["status"] not in ("PENDING", "AWAITING_QUOTE"):
            raise HTTPException(status_code=409, detail=f"Cannot modify order in status {existing['status']}")
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        updated = db.update_conditional_order(order_id, **updates)
        db.log_operator_action("MODIFY_ORDER", mint=existing["mint"], order_id=order_id, detail=str(updates))
        return {"ok": True, "order": updated}

    @router.delete("/orders/{order_id}", dependencies=dep)
    def cancel_conditional_order(order_id: str) -> dict[str, Any]:
        existing = db.get_conditional_order(order_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Order not found")
        cancelled = db.cancel_conditional_order(order_id)
        db.log_operator_action("CANCEL_ORDER", mint=existing["mint"], order_id=order_id, detail="Cancelled by operator")
        return {"ok": True, "order": cancelled}

    @router.post("/proposals/{proposal_id}/approve", dependencies=dep)
    async def approve_proposal(
        proposal_id: str,
        req: Optional[ProposalActionRequest] = None,
        x_idempotency_key: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        prop = db.get_assisted_proposal(proposal_id)
        if prop is None:
            raise HTTPException(status_code=404, detail="Proposal not found")
        if prop["status"] != "PENDING":
            raise HTTPException(status_code=409, detail=f"Proposal already {prop['status']}")
        order = PendingOrder.model_validate(prop["order"])
        if req and req.management_ownership:
            order.management_ownership = req.management_ownership
        res = await execute_pending_order(
            order,
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=get_http_client(),
            jupiter=jupiter,
            safety_gate=safety_gate,
        )
        if not res.get("executed"):
            db.update_assisted_proposal_status(proposal_id, "FAILED")
            raise HTTPException(status_code=400, detail=str(res.get("reason") or "PROPOSAL_EXECUTION_FAILED"))
        db.update_assisted_proposal_status(proposal_id, "APPROVED")
        db.log_operator_action(
            "APPROVE_PROPOSAL",
            mint=prop["mint"],
            order_id=proposal_id,
            detail=f"Approved assisted BUY ${prop['symbol']} ({prop['amount_sol']:.4f} SOL)",
            idempotency_key=x_idempotency_key,
        )
        return {"ok": True, "executed": True, "tx_signature": res.get("tx_signature")}

    @router.post("/proposals/{proposal_id}/reject", dependencies=dep)
    def reject_proposal(proposal_id: str) -> dict[str, Any]:
        prop = db.get_assisted_proposal(proposal_id)
        if prop is None:
            raise HTTPException(status_code=404, detail="Proposal not found")
        updated = db.update_assisted_proposal_status(proposal_id, "REJECTED")
        db.log_operator_action("REJECT_PROPOSAL", mint=prop["mint"], order_id=proposal_id, detail="Rejected by operator")
        return {"ok": True, "proposal": updated}

    @router.post("/positions/{mint}/ownership", dependencies=dep)
    def set_position_ownership(mint: str, req: OwnershipRequest) -> dict[str, Any]:
        updated = ledger.set_position_ownership(
            mint=mint,
            ownership=req.management_ownership,
            opened_at=req.opened_at,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Open position not found")
        db.log_operator_action(
            "SET_OWNERSHIP",
            mint=mint,
            detail=f"Set management_ownership={req.management_ownership} (v{updated.get('ownership_version')})",
        )
        return {"ok": True, "position": updated}

    @router.post("/positions/{mint}/protection", dependencies=dep)
    def update_position_protection(mint: str, req: ProtectionUpdateRequest) -> dict[str, Any]:
        try:
            updated = ledger.update_position_protection(
                mint=mint,
                max_hard_stop_pct=cfg.HARD_STOP_LOSS_PCT,
                opened_at=req.opened_at,
                set_breakeven=req.set_breakeven,
                stop_loss_pct=req.stop_loss_pct,
                stop_loss_price_usd=req.stop_loss_price_usd,
                take_profit_pct=req.take_profit_pct,
                take_profit_price_usd=req.take_profit_price_usd,
                trailing_stop_pct=req.trailing_stop_pct,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Open position not found")
        db.log_operator_action(
            "UPDATE_PROTECTION",
            mint=mint,
            detail=f"Protection updated (breakeven={req.set_breakeven}, sl_pct={req.stop_loss_pct}, tp_pct={req.take_profit_pct})",
        )
        return {"ok": True, "position": updated}

    @router.post("/positions/{mint}/sell", dependencies=dep)
    async def quick_sell_position(
        mint: str,
        req: QuickSellRequest,
        x_idempotency_key: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        if x_idempotency_key:
            prior = db.get_operator_idempotency_record(x_idempotency_key)
            if prior is not None:
                return {"ok": True, "duplicate": True, "order_id": prior.get("order_id")}

        st = db.get_state()
        pos, slot_name = _find_open_position(st, mint=mint, opened_at=req.opened_at)
        if pos is None:
            raise HTTPException(status_code=404, detail="Open position not found")
        rem_tokens = int(pos["token_amount"])
        sell_atomic = rem_tokens if req.sell_pct >= 99.9 else max(1, int(rem_tokens * (req.sell_pct / 100.0)))
        is_full = sell_atomic >= rem_tokens
        pending = PendingOrder(
            lane=slot_name,
            side="SELL" if is_full else "PARTIAL_SELL",
            mint=mint,
            symbol=str(pos.get("symbol") or mint[:6]),
            pair_address=pos.get("pair_address"),
            dex_id=pos.get("dex_id"),
            amount_atomic=sell_atomic,
            token_decimals=int(pos.get("token_decimals") or 6),
            strategy=str(pos.get("strategy") or "MANUAL_MARKET"),
            reason=f"MANUAL_QUICK_SELL_{int(round(req.sell_pct))}PCT",
            rationale=f"Operator quick sell {req.sell_pct:.0f}% via CHIBI Trading Terminal",
            entry_origin=str(pos.get("entry_origin") or "AI").upper(),  # type: ignore[arg-type]
            exit_origin="MANUAL",
            target_state=FocusState.SCANNING.value if is_full else FocusState.IN_POSITION.value,
            apply_cooldown=False,
            opened_at=pos.get("opened_at"),
            entry_liquidity_usd=float(pos.get("entry_liquidity_usd") or 0.0),
        )
        res = await execute_pending_order(
            pending,
            config=cfg,
            db=db,
            ledger=ledger,
            http_client=get_http_client(),
            jupiter=jupiter,
            safety_gate=safety_gate,
        )
        if not res.get("executed"):
            raise HTTPException(status_code=400, detail=str(res.get("reason") or "QUICK_SELL_FAILED"))
        db.log_operator_action(
            "QUICK_SELL",
            mint=mint,
            order_id=res.get("tx_signature"),
            detail=f"Quick sell {req.sell_pct:.0f}% of ${pending.symbol}",
            idempotency_key=x_idempotency_key,
        )
        return {
            "ok": True,
            "executed": True,
            "side": pending.side,
            "tx_signature": res.get("tx_signature"),
            "pnl_sol": res.get("pnl_sol"),
        }

    @router.get("/candles/{pair_address}", dependencies=dep)
    async def get_pair_candles(
        pair_address: str,
        timeframe: Literal["1m", "5m", "15m"] = Query(default="5m"),
        mint: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        agg = {"1m": 1, "5m": 5, "15m": 15}[timeframe]
        res = await gecko.fetch_ohlcv(
            get_http_client(),
            pair_address,
            aggregate=agg,
            limit=60,
        )
        stale = res.source not in ELIGIBLE_OHLCV_SOURCES
        candles_payload = [
            {
                "timestamp": int(c.timestamp),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
            }
            for c in res.candles
        ]
        markers = db.get_trades_for_mint(mint, limit=50) if mint else []
        return {
            "pair_address": pair_address,
            "timeframe": timeframe,
            "source": res.source,
            "stale": stale,
            "last_ok_at": res.last_ok_at,
            "error": res.error,
            "candles": candles_payload,
            "trade_markers": markers,
        }

    return router
