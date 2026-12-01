"""Fail-closed token safety gate (Jupiter Token v2 isSus + RugCheck + Jupiter Shield)."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.jupiter import JupiterClient
from chibi.clients.rugcheck import fetch_rugcheck_summary
from chibi.config import AgentConfig
from chibi.domain.models import SafetyReport
from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID
from chibi.storage.memory_guard import prune_timestamped_cache

MAX_SAFETY_CACHE_ENTRIES = 128
_NULL_AUTHORITIES = frozenset({"", "null", "none", SYSTEM_PROGRAM_ID})
_CRITICAL_SHIELD_TYPES = frozenset(
    {
        "HAS_MINT_AUTHORITY",
        "HAS_FREEZE_AUTHORITY",
        "NOT_SELLABLE",
        "HONEYPOT",
        "MUTABLE_TRANSFER_FEES",
        "HIGH_PRICE_IMPACT",
        "CRITICAL",
    }
)
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _is_active_authority(val: Any) -> bool:
    if val is None:
        return False
    return str(val).strip().lower() not in _NULL_AUTHORITIES


def evaluate_rugcheck_report(report: dict[str, Any], config: AgentConfig) -> tuple[list[str], Optional[float], Optional[float]]:
    """Evaluate a structurally valid RugCheck summary dict. Returns (reasons, top10_pct, lp_locked_pct)."""
    reasons: list[str] = []
    if report.get("rugged") is True:
        reasons.append("rugcheck:rugged")
    if _is_active_authority(report.get("mintAuthority")):
        reasons.append("rugcheck:mint_authority_active")
    if _is_active_authority(report.get("freezeAuthority")):
        reasons.append("rugcheck:freeze_authority_active")

    top10_pct: Optional[float] = None
    top_holders = report.get("topHolders")
    if isinstance(top_holders, list) and top_holders:
        top10_pct = round(sum(float(h.get("pct") or 0.0) for h in top_holders[:10] if isinstance(h, dict)), 2)
        if top10_pct > config.MAX_TOP10_HOLDERS_PCT:
            reasons.append(f"rugcheck:top10_holders_{top10_pct:.1f}%")

    lp_locked_pct: Optional[float] = None
    markets = report.get("markets")
    if isinstance(markets, list) and markets:
        locked_vals = [
            float((m.get("lp") or {}).get("lpLockedPct") or 0.0)
            for m in markets
            if isinstance(m, dict) and isinstance(m.get("lp"), dict)
        ]
        if locked_vals:
            lp_locked_pct = round(max(locked_vals), 2)
            if lp_locked_pct < config.MIN_LP_LOCKED_PCT:
                reasons.append(f"rugcheck:lp_locked_{lp_locked_pct:.1f}%")

    for risk in report.get("risks") or []:
        if not isinstance(risk, dict):
            continue
        name = str(risk.get("name") or risk.get("description") or "").lower()
        level = str(risk.get("level") or "").lower()
        if "mint authority" in name:
            reasons.append("rugcheck:risk_mint_authority")
        elif "freeze authority" in name:
            reasons.append("rugcheck:risk_freeze_authority")
        elif "lp" in name and any(k in name for k in ("unlocked", "unburned", "not locked")):
            reasons.append("rugcheck:risk_lp_unlocked")
        elif any(k in name for k in ("top 10", "top holders")):
            m = _PCT_RE.search(str(risk.get("value") or name))
            if (m and float(m.group(1)) > config.MAX_TOP10_HOLDERS_PCT) or level in ("danger", "critical"):
                reasons.append("rugcheck:risk_top_holders")
        elif level in ("danger", "critical"):
            reasons.append(f"rugcheck:critical_risk:{name[:40]}")

    return reasons, top10_pct, lp_locked_pct


def evaluate_jupiter_shield(payload: dict[str, Any], mint: str) -> tuple[bool, list[str]]:
    """Return (valid_structure, failure_reasons) for a Jupiter Ultra Shield payload."""
    entry: Any = None
    warnings_map = payload.get("warnings")
    mints_map = payload.get("mints")
    if isinstance(warnings_map, dict) and mint in warnings_map:
        entry = {"warnings": warnings_map[mint]}
    elif isinstance(mints_map, dict) and mint in mints_map:
        entry = mints_map[mint]
    elif isinstance(payload.get("data"), list):
        entry = next((x for x in payload["data"] if isinstance(x, dict) and x.get("mint") == mint), None)

    if not isinstance(entry, dict):
        return False, ["shield:unavailable/failed"]

    reasons: list[str] = []
    if entry.get("isFrozen") is True:
        reasons.append("shield:is_frozen")
    if _is_active_authority(entry.get("freezeAuthority")):
        reasons.append("shield:freeze_authority")
    if _is_active_authority(entry.get("mintAuthority")):
        reasons.append("shield:mint_authority")

    raw_warnings = entry.get("warnings") or []
    if isinstance(raw_warnings, list):
        for w in raw_warnings:
            if isinstance(w, dict):
                w_type = str(w.get("type") or "").upper()
                sev = str(w.get("severity") or "").lower()
                if w_type in _CRITICAL_SHIELD_TYPES or sev in ("critical", "danger"):
                    reasons.append(f"shield:{w_type or sev}")
            elif isinstance(w, str):
                wl = w.lower()
                if any(k in wl for k in ("mint", "freeze", "honeypot", "critical", "not sellable")):
                    reasons.append(f"shield:{wl[:40]}")

    return True, reasons


class SafetyGate:
    """Fail-closed token safety evaluator with optional TTL caching."""

    def __init__(self, config: AgentConfig, jupiter: JupiterClient) -> None:
        self._config = config
        self._jupiter = jupiter
        self._cache: dict[str, dict[str, Any]] = {}

    async def check_token_safety(
        self,
        client: httpx.AsyncClient,
        mint: str,
        *,
        jup_is_sus: Optional[bool] = None,
        persisted_passed: bool = False,
        persisted_checked_at: Optional[str] = None,
        prefetched_shield: Optional[dict[str, Any]] = None,
    ) -> SafetyReport:
        now_dt = datetime.now(timezone.utc)
        now_ts = time.time()
        now_iso = now_dt.isoformat()

        # 1. Immediate Jupiter Token v2 isSus rejection
        if jup_is_sus is True:
            return SafetyReport(
                mint=mint,
                passed=False,
                reasons=["jupiter:audit_is_sus"],
                transient_error=False,
                checked_at=now_iso,
            )

        # 2. Optional TTL cache reuse (only when SAFETY_CACHE_TTL_SECONDS is explicitly configured)
        ttl = self._config.SAFETY_CACHE_TTL_SECONDS
        if ttl is not None and ttl > 0:
            prune_timestamped_cache(
                self._cache,
                max_entries=MAX_SAFETY_CACHE_ENTRIES,
                ttl_seconds=ttl * 2.0,
                now=now_ts,
            )
            cached = self._cache.get(mint)
            if cached and (now_ts - float(cached["fetched_at"])) <= ttl:
                return cached["report"]
            if persisted_passed and persisted_checked_at:
                try:
                    checked_dt = datetime.fromisoformat(persisted_checked_at)
                    if checked_dt.tzinfo is None:
                        checked_dt = checked_dt.replace(tzinfo=timezone.utc)
                    age = (now_dt - checked_dt).total_seconds()
                    if -5.0 <= age <= ttl:
                        return SafetyReport(mint=mint, passed=True, checked_at=persisted_checked_at)
                except ValueError:
                    pass

        reasons: list[str] = []
        transient_only = True

        # 3. RugCheck summary
        rc_data = await fetch_rugcheck_summary(client, self._config, mint)
        top10_pct: Optional[float] = None
        lp_locked_pct: Optional[float] = None
        rc_score: Optional[float] = None
        if rc_data is None:
            reasons.append("rugcheck:unavailable/failed")
        else:
            rc_score = float(rc_data.get("riskScore") or rc_data.get("score") or 0.0)
            rc_reasons, top10_pct, lp_locked_pct = evaluate_rugcheck_report(rc_data, self._config)
            if rc_reasons:
                transient_only = False
                reasons.extend(rc_reasons)

        # 4. Jupiter Ultra Shield (reuses batched payload when pre-fetched)
        shield_data = prefetched_shield if prefetched_shield is not None else await self._jupiter.fetch_shield(client, mint)
        if shield_data is None:
            reasons.append("shield:unavailable/failed")
        else:
            valid, sh_reasons = evaluate_jupiter_shield(shield_data, mint)
            if not valid:
                reasons.extend(sh_reasons)
            elif sh_reasons:
                transient_only = False
                reasons.extend(sh_reasons)

        passed = len(reasons) == 0
        report = SafetyReport(
            mint=mint,
            passed=passed,
            reasons=reasons,
            transient_error=(not passed and transient_only),
            checked_at=now_iso,
            rugcheck_score=rc_score,
            top10_holders_pct=top10_pct,
            lp_locked_pct=lp_locked_pct,
        )
        if ttl is not None and ttl > 0 and passed:
            self._cache[mint] = {"report": report, "fetched_at": now_ts}
        return report
