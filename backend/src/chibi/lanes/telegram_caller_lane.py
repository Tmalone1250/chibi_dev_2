"""Read-only Telethon listener & pipeline for the TELEGRAM_CALLER lane (paper-only)."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from solders.pubkey import Pubkey

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.gemini_decisions import GeminiDecisionClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import PendingOrder
from chibi.engine.executor import execute_pending_order
from chibi.storage.database import AgentDatabase
from chibi.storage.ledger import StateLedger
from chibi.strategies.safety_gate import SafetyGate

logger = logging.getLogger("chibi.lanes.telegram_caller")

_EXCLUDED_MINTS: frozenset[str] = frozenset(
    {
        "So11111111111111111111111111111111111111112",
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
        "11111111111111111111111111111111",
    }
)

_LINK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:https?://)?(?:www\.)?pump\.fun/(?:coin/)?([1-9A-HJ-NP-Za-km-z]{32,44})", re.IGNORECASE),
    re.compile(r"(?:https?://)?(?:www\.)?dexscreener\.com/solana/([1-9A-HJ-NP-Za-km-z]{32,44})", re.IGNORECASE),
    re.compile(r"(?:https?://)?(?:www\.)?birdeye\.so/token/([1-9A-HJ-NP-Za-km-z]{32,44})", re.IGNORECASE),
    re.compile(r"(?:https?://)?(?:www\.)?gmgn\.ai/sol/token/(?:[A-Za-z0-9]+_)?([1-9A-HJ-NP-Za-km-z]{32,44})", re.IGNORECASE),
)

_RAW_B58_RE = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])([1-9A-HJ-NP-Za-km-z]{32,44})(?![1-9A-HJ-NP-Za-km-z])")


def is_valid_solana_mint(candidate: str) -> bool:
    """Validate that candidate decodes to a 32-byte Solana Pubkey and is not a quote/system mint."""
    s = str(candidate or "").strip()
    if len(s) < 32 or len(s) > 44 or s in _EXCLUDED_MINTS:
        return False
    try:
        pk = Pubkey.from_string(s)
        return len(bytes(pk)) == 32
    except Exception:
        return False


def extract_solana_mints(text: str) -> list[str]:
    """Extract unique, validated Solana base58 mint addresses from raw text and known DEX/launchpad links."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(addr: str) -> None:
        if addr not in seen and is_valid_solana_mint(addr):
            seen.add(addr)
            found.append(addr)

    for pat in _LINK_PATTERNS:
        for m in pat.finditer(text):
            _add(m.group(1))
    for m in _RAW_B58_RE.finditer(text):
        _add(m.group(1))
    return found


def _normalize_id_keys(chat_identifier: str) -> list[str]:
    """Produce lookup keys for both @username and numeric channel/supergroup ID variants."""
    norm = AgentDatabase.normalize_chat_identifier(chat_identifier)
    if not norm:
        return []
    keys = [norm.lower()]
    if norm.lstrip("-").isdigit():
        raw = norm
        if raw.startswith("-100"):
            bare = raw[4:]
            keys.extend([bare, f"-{bare}"])
        elif raw.startswith("-"):
            bare = raw[1:]
            keys.extend([bare, f"-100{bare}"])
        else:
            keys.extend([f"-{raw}", f"-100{raw}"])
    return list(dict.fromkeys(keys))


class TelegramCallerLane:
    """Single read-only Telethon listener with dynamic whitelist reload and paper-only execution."""

    def __init__(
        self,
        *,
        config: AgentConfig,
        db: AgentDatabase,
        ledger: StateLedger,
        http_client: httpx.AsyncClient,
        jupiter: JupiterClient,
        birdeye: BirdeyeClient,
        safety_gate: SafetyGate,
        decision_client: GeminiDecisionClient,
    ) -> None:
        self._config = config
        self._db = db
        self._ledger = ledger
        self._http = http_client
        self._jupiter = jupiter
        self._birdeye = birdeye
        self._safety_gate = safety_gate
        self._decision_client = decision_client

        self._whitelist_by_key: dict[str, dict[str, Any]] = {}
        self._whitelist_callers: list[dict[str, Any]] = []
        self.connection_state: str = "DISCONNECTED"
        self.last_error: Optional[str] = None
        self.last_connected_at: Optional[str] = None
        self._client: Any = None
        self.reload_whitelist()

    def reload_whitelist(self) -> int:
        """Immediately reload in-memory SHADOW/ACTIVE callers from DuckDB without restarting."""
        callers = self._db.list_telegram_callers(active_or_shadow_only=True)
        mapping: dict[str, dict[str, Any]] = {}
        for caller in callers:
            for key in _normalize_id_keys(caller["chat_identifier"]):
                mapping[key] = caller
        self._whitelist_by_key = mapping
        self._whitelist_callers = callers
        logger.info(
            "[TelegramCallerLane] Reloaded whitelist: %d caller(s) (%d ACTIVE, %d SHADOW)",
            len(callers),
            sum(1 for c in callers if c["mode"] == "ACTIVE"),
            sum(1 for c in callers if c["mode"] == "SHADOW"),
        )
        return len(callers)

    def match_caller(
        self,
        *,
        chat_id: Optional[int] = None,
        chat_username: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        if chat_username:
            u_norm = AgentDatabase.normalize_chat_identifier(chat_username).lower()
            if u_norm in self._whitelist_by_key:
                return self._whitelist_by_key[u_norm]
        if chat_id is not None:
            for key in _normalize_id_keys(str(chat_id)):
                if key in self._whitelist_by_key:
                    return self._whitelist_by_key[key]
        return None

    def get_status(self) -> dict[str, Any]:
        return {
            "enabled": bool(self._config.TELEGRAM_CALLER_LANE_ENABLED),
            "connection_state": self.connection_state,
            "last_error": self.last_error,
            "last_connected_at": self.last_connected_at,
            "whitelisted_callers": len(self._whitelist_callers),
            "active_callers": sum(1 for c in self._whitelist_callers if c["mode"] == "ACTIVE"),
            "shadow_callers": sum(1 for c in self._whitelist_callers if c["mode"] == "SHADOW"),
            "session_path": self._config.TELEGRAM_SESSION_PATH,
            "stale_seconds": int(self._config.TELEGRAM_CALL_STALE_SECONDS),
            "dedupe_cooldown_seconds": int(self._config.TELEGRAM_CALL_DEDUPE_COOLDOWN_SECONDS),
            "min_confidence": float(self._config.TELEGRAM_CALLER_MIN_CONFIDENCE),
        }

    async def _enrich_with_birdeye(
        self,
        mint: str,
        *,
        called_at_utc: datetime,
    ) -> dict[str, Any]:
        overview = await self._birdeye.fetch_token_overview(self._http, mint) or {}
        symbol = str(overview.get("symbol") or "").strip() or mint[:6]
        price_usd = overview.get("price")
        try:
            price_usd_f = float(price_usd) if price_usd is not None else None
        except (TypeError, ValueError):
            price_usd_f = None
        liquidity_usd = float(overview.get("liquidity") or 0.0)
        mc_usd = float(overview.get("mc") or overview.get("marketCap") or overview.get("realMc") or 0.0)
        decimals = overview.get("decimals")
        pair_address = str(
            overview.get("lastTradePairAddress")
            or overview.get("pairAddress")
            or overview.get("mainPairAddress")
            or ""
        ).strip()

        trades_summary: Optional[dict[str, Any]] = None
        if pair_address:
            trades_summary = await self._birdeye.fetch_pair_trades(self._http, pair_address, limit=50)

        ohlcv_res = await self._birdeye.fetch_ohlcv_v3(
            self._http,
            pair_address or mint,
            is_pair=bool(pair_address),
            interval="1m",
            limit=15,
        )

        price_change_since_call_pct: Optional[float] = None
        if price_usd_f and price_usd_f > 0 and ohlcv_res.candles:
            call_ts = called_at_utc.timestamp()
            nearest = min(ohlcv_res.candles, key=lambda c: abs(c.timestamp - call_ts))
            if nearest.open > 0:
                price_change_since_call_pct = round(((price_usd_f - nearest.open) / nearest.open) * 100.0, 2)

        buys_5m = int((trades_summary or {}).get("buys_count") or overview.get("buy30m") or 0)
        sells_5m = int((trades_summary or {}).get("sells_count") or overview.get("sell30m") or 0)
        buy_vol_5m = float((trades_summary or {}).get("buy_vol_usd") or overview.get("vBuy30mUSD") or 0.0)
        sell_vol_5m = float((trades_summary or {}).get("sell_vol_usd") or overview.get("vSell30mUSD") or 0.0)
        distinct_buyers = int((trades_summary or {}).get("distinct_buyers") or 0)
        distinct_sellers = int((trades_summary or {}).get("distinct_sellers") or 0)

        return {
            "symbol": symbol,
            "decimals": int(decimals) if decimals is not None else 6,
            "pair_address": pair_address or None,
            "price_usd": price_usd_f,
            "liquidity_usd": round(liquidity_usd, 2),
            "market_cap_usd": round(mc_usd, 2),
            "price_change_5m_pct": overview.get("priceChange5mPercent") or overview.get("priceChange30mPercent"),
            "price_change_since_call_pct": price_change_since_call_pct,
            "buys_5m": buys_5m,
            "sells_5m": sells_5m,
            "buy_vol_5m_usd": round(buy_vol_5m, 2),
            "sell_vol_5m_usd": round(sell_vol_5m, 2),
            "distinct_buyers": distinct_buyers,
            "distinct_sellers": distinct_sellers,
            "ohlcv_candles_count": len(ohlcv_res.candles),
            "ohlcv_source": ohlcv_res.source,
        }

    async def process_incoming_message(
        self,
        *,
        chat_id: Optional[int],
        chat_username: Optional[str],
        message_id: int,
        text: str,
        message_date: datetime,
        now_utc: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        """Process a single incoming Telegram message through extraction, gates, enrichment, AI, and execution."""
        caller = self.match_caller(chat_id=chat_id, chat_username=chat_username)
        if caller is None:
            return []

        mints = extract_solana_mints(text)
        if not mints:
            return []

        recv_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        called_dt = (
            message_date.astimezone(timezone.utc)
            if message_date.tzinfo is not None
            else message_date.replace(tzinfo=timezone.utc)
        )
        call_age_s = max(0.0, (recv_dt - called_dt).total_seconds())
        snippet = str(text or "").strip()[:280]
        results: list[dict[str, Any]] = []

        for mint in mints:
            # 1. Stale Gate (default 60s)
            if call_age_s > float(self._config.TELEGRAM_CALL_STALE_SECONDS):
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call=caller["mode"],
                    status="SKIPPED_STALE",
                    decision_reason=f"Call age {call_age_s:.1f}s > {self._config.TELEGRAM_CALL_STALE_SECONDS}s limit",
                    raw_message_snippet=snippet,
                )
                results.append(rec)
                continue

            # 2. Per-Caller Per-Mint Dedupe Gate (default 900s / 15m)
            if self._db.has_recent_telegram_call(
                caller["id"],
                mint,
                int(self._config.TELEGRAM_CALL_DEDUPE_COOLDOWN_SECONDS),
                now=recv_dt,
            ):
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call=caller["mode"],
                    status="SKIPPED_DEDUPE",
                    decision_reason=f"Duplicate mint within {self._config.TELEGRAM_CALL_DEDUPE_COOLDOWN_SECONDS}s cooldown",
                    raw_message_snippet=snippet,
                )
                results.append(rec)
                continue

            # 3. On-Demand Birdeye + Safety Enrichment
            be_snap = await self._enrich_with_birdeye(mint, called_at_utc=called_dt)
            symbol = str(be_snap.get("symbol") or mint[:6])
            safety_rep = await self._safety_gate.check_token_safety(self._http, mint, jup_is_sus=False)
            safety_dict = safety_rep.model_dump()

            if not safety_rep.passed:
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    symbol=symbol,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call=caller["mode"],
                    status="SAFETY_REJECTED",
                    birdeye_snapshot=be_snap,
                    safety_verdict=safety_dict,
                    decision_reason=f"SAFETY_REJECTED: {', '.join(safety_rep.reasons[:3])}",
                    raw_message_snippet=snippet,
                )
                results.append(rec)
                continue

            # 4. Decision 1 Evaluation
            decision = await self._decision_client.evaluate_telegram_call(
                caller_name=caller["display_name"],
                mint=mint,
                symbol=symbol,
                call_age_seconds=call_age_s,
                birdeye_snapshot=be_snap,
                safety_summary=safety_dict,
                raw_message_snippet=snippet,
            )
            verdict = str(decision.get("verdict") or "INSUFFICIENT_EVIDENCE").upper()
            confidence = float(decision.get("confidence") or 0.0)
            reason = str(decision.get("reason") or "")

            if verdict == "INSUFFICIENT_EVIDENCE":
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    symbol=symbol,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call=caller["mode"],
                    status="AI_INSUFFICIENT",
                    birdeye_snapshot=be_snap,
                    safety_verdict=safety_dict,
                    decision_verdict=verdict,
                    decision_confidence=confidence,
                    decision_reason=reason,
                    raw_message_snippet=snippet,
                )
                results.append(rec)
                continue

            if verdict != "ENTER" or confidence < float(self._config.TELEGRAM_CALLER_MIN_CONFIDENCE):
                below_msg = (
                    f" (conf {confidence:.2f} < {self._config.TELEGRAM_CALLER_MIN_CONFIDENCE:.2f})"
                    if verdict == "ENTER"
                    else ""
                )
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    symbol=symbol,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call=caller["mode"],
                    status="AI_PASS",
                    birdeye_snapshot=be_snap,
                    safety_verdict=safety_dict,
                    decision_verdict=verdict,
                    decision_confidence=confidence,
                    decision_reason=f"{reason}{below_msg}",
                    raw_message_snippet=snippet,
                )
                results.append(rec)
                continue

            # 5. SHADOW vs ACTIVE Execution Handling
            if caller["mode"] == "SHADOW":
                be_snap_shadow = {
                    **be_snap,
                    "shadow_entry_price_usd": be_snap.get("price_usd"),
                    "shadow_logged_at_utc": recv_dt.isoformat(),
                }
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    symbol=symbol,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call="SHADOW",
                    status="SHADOW_ENTER",
                    birdeye_snapshot=be_snap_shadow,
                    safety_verdict=safety_dict,
                    decision_verdict=verdict,
                    decision_confidence=confidence,
                    decision_reason=reason,
                    raw_message_snippet=snippet,
                )
                results.append(rec)
                continue

            # ACTIVE mode: route through executor (paper-only guard enforced in executor.py)
            order = PendingOrder(
                lane="chart_slot",
                side="BUY",
                mint=mint,
                symbol=symbol,
                pair_address=be_snap.get("pair_address"),
                amount_atomic=int(round(self._config.TRADE_SIZE_SOL * 1e9)),
                token_decimals=int(be_snap.get("decimals") or 6),
                strategy="TELEGRAM_CALLER",
                caller_id=caller["id"],
                caller_name=caller["display_name"],
                reason=f"TELEGRAM_CALLER:{caller['display_name']}",
                rationale=reason,
                entry_confidence=confidence,
                entry_assessment_source=str(decision.get("source") or "gemini_live"),
                entry_assessed_at=recv_dt.isoformat(),
                entry_price_usd=be_snap.get("price_usd"),
                entry_liquidity_usd=float(be_snap.get("liquidity_usd") or 0.0),
                entry_origin="AI",
                management_ownership="AI_MANAGED",
            )
            exec_res = await execute_pending_order(
                order,
                config=self._config,
                db=self._db,
                ledger=self._ledger,
                http_client=self._http,
                jupiter=self._jupiter,
                safety_gate=self._safety_gate,
            )
            if exec_res.get("executed"):
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    symbol=symbol,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call="ACTIVE",
                    status="EXECUTED",
                    birdeye_snapshot=be_snap,
                    safety_verdict=safety_dict,
                    decision_verdict=verdict,
                    decision_confidence=confidence,
                    decision_reason=reason,
                    trade_id=str(exec_res.get("trade_id")) if exec_res.get("trade_id") is not None else None,
                    raw_message_snippet=snippet,
                )
            else:
                block_reason = str(exec_res.get("reason") or "EXECUTION_BLOCKED")
                rec = self._db.record_telegram_call(
                    caller_id=caller["id"],
                    chat_identifier=caller["chat_identifier"],
                    message_id=message_id,
                    mint=mint,
                    symbol=symbol,
                    called_at_utc=called_dt,
                    received_at_utc=recv_dt,
                    call_age_seconds=call_age_s,
                    caller_mode_at_call="ACTIVE",
                    status="EXECUTION_BLOCKED",
                    birdeye_snapshot=be_snap,
                    safety_verdict=safety_dict,
                    decision_verdict=verdict,
                    decision_confidence=confidence,
                    decision_reason=f"{block_reason} | {reason}",
                    raw_message_snippet=snippet,
                )
            results.append(rec)

        return results

    async def run_forever(self) -> None:
        """Start the single read-only Telethon client session and listen for whitelisted chats."""
        if not self._config.TELEGRAM_CALLER_LANE_ENABLED:
            self.connection_state = "DISCONNECTED"
            return
        if not self._config.TELEGRAM_API_ID or not self._config.TELEGRAM_API_HASH:
            self.connection_state = "AUTH_REQUIRED"
            self.last_error = "Missing TELEGRAM_API_ID or TELEGRAM_API_HASH"
            logger.warning("[TelegramCallerLane] %s; listener idle.", self.last_error)
            return

        try:
            from telethon import TelegramClient, events
            from telethon.errors import FloodWaitError
        except ImportError as exc:
            self.connection_state = "DISCONNECTED"
            self.last_error = f"Telethon import failed: {exc}"
            logger.error("[TelegramCallerLane] %s", self.last_error)
            return

        session_path = Path(self._config.TELEGRAM_SESSION_PATH)
        session_path.parent.mkdir(parents=True, exist_ok=True)
        # Strip .session suffix if present since Telethon appends .session automatically
        session_arg = str(session_path)
        if session_arg.endswith(".session"):
            session_arg = session_arg[:-8]

        backoff = 5.0
        while True:
            client = TelegramClient(
                session_arg,
                int(self._config.TELEGRAM_API_ID),
                str(self._config.TELEGRAM_API_HASH),
            )
            self._client = client
            try:
                self.connection_state = "RECONNECTING"
                await client.connect()
                if not await client.is_user_authorized():
                    self.connection_state = "AUTH_REQUIRED"
                    self.last_error = (
                        "Telegram session not authorized. Run scripts/telegram_auth.py interactively once."
                    )
                    logger.warning("[TelegramCallerLane] %s", self.last_error)
                    await client.disconnect()
                    return

                self.connection_state = "CONNECTED"
                self.last_error = None
                self.last_connected_at = datetime.now(timezone.utc).isoformat()
                backoff = 5.0
                logger.info("[TelegramCallerLane] Connected (read-only) | session=%s", session_path)

                @client.on(events.NewMessage())
                async def _on_new_message(event: Any) -> None:
                    try:
                        chat = await event.get_chat()
                        chat_id = getattr(event, "chat_id", None) or getattr(chat, "id", None)
                        username = getattr(chat, "username", None)
                        msg = event.message
                        raw_text = getattr(msg, "message", None) or getattr(event, "raw_text", "") or ""
                        msg_date = getattr(msg, "date", None) or datetime.now(timezone.utc)
                        msg_id = int(getattr(msg, "id", 0) or 0)
                        await self.process_incoming_message(
                            chat_id=chat_id,
                            chat_username=username,
                            message_id=msg_id,
                            text=raw_text,
                            message_date=msg_date,
                        )
                    except FloodWaitError as fw:
                        self.connection_state = "RECONNECTING"
                        self.last_error = f"FloodWaitError: sleeping {fw.seconds}s"
                        logger.warning("[TelegramCallerLane] %s", self.last_error)
                        await asyncio.sleep(float(fw.seconds) + 1.0)
                        self.connection_state = "CONNECTED"
                    except Exception as exc:
                        logger.exception("[TelegramCallerLane] Message handler error: %s", exc)

                await client.run_until_disconnected()
                self.connection_state = "RECONNECTING"
            except asyncio.CancelledError:
                self.connection_state = "DISCONNECTED"
                try:
                    await client.disconnect()
                except Exception:
                    pass
                raise
            except FloodWaitError as fw:
                self.connection_state = "RECONNECTING"
                self.last_error = f"FloodWaitError: sleeping {fw.seconds}s"
                logger.warning("[TelegramCallerLane] %s", self.last_error)
                await asyncio.sleep(float(fw.seconds) + 1.0)
            except Exception as exc:
                self.connection_state = "RECONNECTING"
                self.last_error = str(exc)
                logger.warning("[TelegramCallerLane] Disconnected (%s); reconnecting in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 2.0)
            finally:
                try:
                    if client.is_connected():
                        await client.disconnect()
                except Exception:
                    pass
