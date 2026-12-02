"""Scanner node: 5-source discovery priority merge, lane filters, and 5-slot rotating watchlist."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from chibi.clients.dexscreener import (
    fetch_dexscreener_discovery_mints,
    fetch_dexscreener_pairs_batched,
    pair_to_candidate,
)
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import AgentConfig
from chibi.domain.models import CandidateToken
from chibi.storage.database import AgentDatabase, utc_now
from chibi.strategies.leg2_predictor import compute_leg2_score

logger = logging.getLogger("chibi.engine.scanner")


async def run_scanner_node(
    state: dict[str, Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
) -> dict[str, Any]:
    """Discover candidates across 5 sources, filter by hunting lane, and refresh rotating watchlist."""
    now_dt = utc_now()
    st = db.get_state(now=now_dt)

    # Daily loss circuit breaker
    daily_start = float(st["daily_start_sol"])
    daily_pnl = float(st["daily_pnl_sol"])
    if daily_start > 0 and (-daily_pnl / daily_start) >= config.DAILY_MAX_LOSS_PCT:
        db.log_action(
            mode=config.EXECUTION_MODE,
            action="CIRCUIT_BREAKER",
            reason=f"DAILY_MAX_LOSS_HIT ({daily_pnl:+.4f} SOL)",
            circuit_breaker=True,
        )
        return {"raw_candidates": [], "halted_daily_loss": True}

    open_mints = {
        p.get("mint")
        for p in (list(st["chart_positions"]) + list(st["whale_positions"]))
        if p.get("mint") and int(p.get("token_amount") or 0) > 0
    }

    # 1. Pre-fetch stale & cooldown watchlist eviction
    existing_watchlist = db.get_watchlist()
    kept_watchlist: dict[str, dict[str, Any]] = {}
    for entry in existing_watchlist:
        mint = entry["mint"]
        if mint in open_mints or db.is_on_cooldown(mint, now=now_dt):
            db.remove_from_watchlist(mint)
            continue
        try:
            added_dt = datetime.fromisoformat(entry["added_at"])
            if added_dt.tzinfo is None:
                added_dt = added_dt.replace(tzinfo=timezone.utc)
            age_min = (now_dt - added_dt).total_seconds() / 60.0
        except Exception:
            age_min = 0.0

        cand = entry.get("candidate") or {}
        scores = entry.get("latest_scores") or {}
        liq = float(cand.get("liquidity_usd") or 0.0)
        vamp = float(scores.get("is_copycat_vamp") or 0.0)
        dist_1h = entry.get("dist_from_1h_high_pct")
        coiling = liq >= 40_000.0 and vamp < 0.65 and dist_1h is not None and dist_1h <= 0.05
        stale_limit = max(25.0, config.STALE_WATCH_TIMEOUT_MINUTES) if coiling else config.STALE_WATCH_TIMEOUT_MINUTES

        if age_min >= stale_limit:
            db.remove_from_watchlist(mint)
            db.set_cooldown(mint, minutes=config.STALE_WATCH_COOLDOWN_MINUTES, reason="STALE_WATCH", now=now_dt)
            db.log_action(
                mode=config.EXECUTION_MODE,
                action="EVICT",
                symbol=entry["symbol"],
                asset_id=mint,
                reason=f"STALE_WATCH ({age_min:.1f}m)",
            )
            continue
        kept_watchlist[mint] = entry

    # 2. 5-Source Discovery Priority Merge
    source_by_mint: dict[str, str] = {}
    ordered_mints: list[str] = []

    def _add_mints(mints_iter: list[str], source: str) -> None:
        for m in mints_iter:
            if not m or m in open_mints:
                continue
            if m not in source_by_mint:
                source_by_mint[m] = source
                ordered_mints.append(m)

    if config.WHALE_STRATEGY_ENABLED:
        whales = db.get_active_whale_signals(ttl_minutes=config.WHALE_SIGNAL_TTL_MINUTES, min_buys=1, now=now_dt)
        _add_mints(list(whales.keys()), "WHALE")

    if config.ENABLE_X_DISCOVERY:
        socials = db.get_active_social_signals(ttl_minutes=config.X_SIGNAL_TTL_MINUTES, now=now_dt)
        _add_mints(list(socials.keys()), "X")

    jup_tokens = await jupiter.fetch_discovery_mints(http_client)
    jup_meta_by_mint: dict[str, dict[str, Any]] = {t["mint"]: t for t in jup_tokens if t.get("mint")}
    _add_mints(list(jup_meta_by_mint.keys()), "JUPITER")

    gecko_mints = await gecko.fetch_trending_mints(http_client)
    _add_mints(gecko_mints, "GECKO")

    dex_mints, boosts = await fetch_dexscreener_discovery_mints(http_client, config)
    _add_mints(dex_mints, "DEXSCREENER")

    # Include kept watchlist mints in batch refresh
    fetch_mints = list(dict.fromkeys([*kept_watchlist.keys(), *ordered_mints]))
    if not fetch_mints:
        return {"raw_candidates": []}

    pairs = await fetch_dexscreener_pairs_batched(http_client, config, fetch_mints)

    # Deduplicate keeping highest-liquidity Solana pool per mint
    best_pair_by_mint: dict[str, dict[str, Any]] = {}
    for p in pairs:
        if str(p.get("chainId") or "").lower() != "solana":
            continue
        mint = str((p.get("baseToken") or {}).get("address") or "").strip()
        if not mint:
            continue
        liq = float((p.get("liquidity") or {}).get("usd") or 0.0)
        prev = best_pair_by_mint.get(mint)
        if prev is None or liq > float((prev.get("liquidity") or {}).get("usd") or 0.0):
            best_pair_by_mint[mint] = p

    # Batch Jupiter enrichment for candidate mints
    if config.ENABLE_JUPITER_DISCOVERY and best_pair_by_mint:
        enriched = await jupiter.enrich_mints(http_client, list(best_pair_by_mint.keys()))
        jup_meta_by_mint.update(enriched)

    # 3. Deterministic Hunting Lane Filtering
    min_mc, max_mc, min_age_sec = config.lane_bounds()
    eligible: dict[str, CandidateToken] = {}
    now_ts = now_dt.timestamp()

    ignore_vamp_cd = config.vampire_mode() != "ENFORCED"
    for mint, pair in best_pair_by_mint.items():
        if mint in open_mints or db.is_on_cooldown(mint, now=now_dt, ignore_vampire_cooldowns=ignore_vamp_cd):
            continue
        jmeta = jup_meta_by_mint.get(mint)
        if jmeta and jmeta.get("is_sus") is True:
            continue
        cand = pair_to_candidate(
            pair,
            discovery_source=source_by_mint.get(mint, "DEXSCREENER"),
            boost_amount=boosts.get(mint, 0.0),
            now_ts=now_ts,
        )
        if jmeta:
            cand.jup_organic_score = jmeta.get("organic_score")
            cand.jup_is_sus = jmeta.get("is_sus")
            cand.jup_meta = jmeta

        if not (min_mc <= cand.market_cap_usd <= max_mc):
            continue
        if cand.pair_age_seconds < min_age_sec:
            continue
        if cand.liquidity_usd < config.MIN_LIQUIDITY_USD:
            continue
        if cand.volume_1h_usd < config.MIN_VOL_1H_USD:
            continue
        eligible[mint] = cand

    # 4. Refresh surviving watchlist entries & evict ineligible ones
    active_mints: list[str] = []
    for mint, entry in kept_watchlist.items():
        cand = eligible.get(mint)
        if cand is None:
            db.remove_from_watchlist(mint)
            continue
        peak_mc = max(float(entry.get("peak_mc") or 0.0), cand.market_cap_usd)
        low_mc = min(float(entry.get("low_mc") or cand.market_cap_usd), cand.market_cap_usd)
        leg2 = compute_leg2_score(
            buys_5m=cand.buys_5m,
            sells_5m=cand.sells_5m,
            vol_5m_usd=cand.volume_5m_usd,
            vol_1h_usd=cand.volume_1h_usd,
            price_change_5m_pct=cand.price_change_5m_pct,
            price_change_1h_pct=cand.price_change_1h_pct,
            market_cap_usd=cand.market_cap_usd,
            liquidity_usd=cand.liquidity_usd,
            entry_liquidity_usd=float(entry.get("entry_liquidity_usd") or cand.liquidity_usd),
            tracked_peak_mc=peak_mc,
            tracked_low_mc=low_mc,
        )
        db.upsert_watchlist_entry(
            {
                **entry,
                "symbol": cand.symbol,
                "pair_address": cand.pair_address,
                "dex_id": cand.dex_id,
                "peak_mc": peak_mc,
                "low_mc": low_mc,
                "leg2_score": leg2.score,
                "leg2_breakdown": leg2.model_dump(),
                "discovery_source": cand.discovery_source,
                "jup_organic_score": cand.jup_organic_score,
                "jup_meta": cand.jup_meta,
                "candidate": cand.model_dump(),
            }
        )
        active_mints.append(mint)

    # 5. Backfill open watchlist slots up to MAX_WATCH_BATCH (5)
    ranked_new = sorted(
        (c for m, c in eligible.items() if m not in active_mints),
        key=lambda c: (c.volume_1h_usd, c.boost_amount),
        reverse=True,
    )
    for cand in ranked_new:
        if len(active_mints) >= config.MAX_WATCH_BATCH:
            break
        leg2 = compute_leg2_score(
            buys_5m=cand.buys_5m,
            sells_5m=cand.sells_5m,
            vol_5m_usd=cand.volume_5m_usd,
            vol_1h_usd=cand.volume_1h_usd,
            price_change_5m_pct=cand.price_change_5m_pct,
            price_change_1h_pct=cand.price_change_1h_pct,
            market_cap_usd=cand.market_cap_usd,
            liquidity_usd=cand.liquidity_usd,
            entry_liquidity_usd=cand.liquidity_usd,
        )
        db.upsert_watchlist_entry(
            {
                "mint": cand.mint,
                "symbol": cand.symbol,
                "pair_address": cand.pair_address,
                "dex_id": cand.dex_id,
                "added_at": now_dt.isoformat(),
                "safety_passed": False,
                "entry_liquidity_usd": cand.liquidity_usd,
                "peak_mc": cand.market_cap_usd,
                "low_mc": cand.market_cap_usd,
                "leg2_score": leg2.score,
                "leg2_breakdown": leg2.model_dump(),
                "discovery_source": cand.discovery_source,
                "jup_organic_score": cand.jup_organic_score,
                "jup_meta": cand.jup_meta,
                "candidate": cand.model_dump(),
            }
        )
        active_mints.append(cand.mint)

    watchlist_now = db.get_watchlist()
    logger.info(
        "[Scanner] fetched=%d pairs=%d eligible=%d watchlist=%d (%s)",
        len(fetch_mints),
        len(best_pair_by_mint),
        len(eligible),
        len(watchlist_now),
        ", ".join(f"${w['symbol']}" for w in watchlist_now) or "empty",
    )
    return {"raw_candidates": [w["candidate"] for w in watchlist_now if w.get("candidate")]}
