"""Scanner node: unified multi-source discovery, broad observation screening, and dynamically ranked candidate queue."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.birdeye import BirdeyeClient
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
from chibi.storage.market_snapshots import MarketSnapshotStore
from chibi.storage.memory_guard import prune_timestamped_cache
from chibi.strategies.leg2_predictor import compute_leg2_score

logger = logging.getLogger("chibi.engine.scanner")

_INELIGIBLE_CACHE: dict[str, dict[str, Any]] = {}
_INELIGIBLE_TTL_SECONDS = 180.0
_INELIGIBLE_MAX_ENTRIES = 512


def compute_candidate_rank_score(
    cand: CandidateToken,
    *,
    prev_liq_usd: Optional[float] = None,
    prev_mc_usd: Optional[float] = None,
    is_new_discovery: bool = False,
    market_state_summary: Optional[dict[str, Any]] = None,
    trade_size_sol: float = 0.1,
) -> float:
    """Trajectory-aware opportunity ranking: favors emerging/early expansion, pullback recovery, and low friction."""
    ms = market_state_summary or {}
    state = str(ms.get("market_state") or "")

    # 1. Market-state trajectory bonus / overextension adjustment
    state_pts_map = {
        "EARLY_EXPANSION": 18.0,
        "CONTINUATION": 15.0,
        "EMERGING": 10.0,
        "DORMANT": 4.0,
        "INSUFFICIENT_EVIDENCE": 5.0,
        "OVEREXTENDED": -12.0,
        "DISTRIBUTION": -18.0,
    }
    state_pts = state_pts_map.get(state, 4.0)

    # 2. Developing volume acceleration (reward steady ramp without rewarding isolated spikes alone)
    vol_accel = (cand.volume_5m_usd * 12.0) / max(cand.volume_1h_usd, 1.0)
    accel_pts = min(18.0, max(0.0, vol_accel * 6.0))
    vol_prog = ms.get("sampled_vol_1h_change_pct")
    if isinstance(vol_prog, (int, float)) and vol_prog > 0:
        accel_pts += min(8.0, vol_prog / 15.0)

    # 3. Price momentum: sweet spot 2%..25%, penalize severe >35% vertical spikes
    if cand.price_change_5m_pct <= 0:
        mom_5m = max(-8.0, cand.price_change_5m_pct * 0.4)
    elif cand.price_change_5m_pct <= 25.0:
        mom_5m = min(16.0, cand.price_change_5m_pct * 0.65)
    elif cand.price_change_5m_pct <= 40.0:
        mom_5m = 14.0 - (cand.price_change_5m_pct - 25.0) * 0.4
    else:
        mom_5m = max(-6.0, 8.0 - (cand.price_change_5m_pct - 40.0) * 0.35)
    mom_1h = max(-4.0, min(10.0, cand.price_change_1h_pct * 0.10))

    # 4. Constructive pullback & recovery structure
    struct_pts = 0.0
    pb_cnt = int(ms.get("pullback_count") or 0)
    dist_hi = ms.get("dist_from_recent_high_pct")
    if pb_cnt >= 1 and isinstance(dist_hi, (int, float)) and -12.0 <= dist_hi <= -1.5:
        struct_pts += 10.0
    elif isinstance(dist_hi, (int, float)) and dist_hi >= -0.5 and cand.price_change_5m_pct >= 30.0:
        struct_pts -= 6.0

    # 5. Buy/sell participation & Birdeye real swap flow
    tot_5m = cand.buys_5m + cand.sells_5m
    buy_ratio = (cand.buys_5m / tot_5m) if tot_5m > 0 else 0.5
    pressure_pts = max(0.0, min(14.0, (buy_ratio - 0.38) * 35.0)) if tot_5m >= 3 else 4.0
    imbal = ms.get("buy_sell_imbalance")
    buyers = ms.get("distinct_buyers")
    if isinstance(imbal, (int, float)):
        pressure_pts += max(-8.0, min(8.0, imbal * 12.0))
    if isinstance(buyers, int) and buyers >= 8:
        pressure_pts += min(6.0, buyers * 0.3)

    # 6. Liquidity depth, excess LP growth beyond AMM scaling, and execution friction
    liq_pts = min(10.0, (cand.liquidity_usd / 25_000.0) * 6.0)
    excess_liq = ms.get("excess_liq_change_pct")
    if isinstance(excess_liq, (int, float)) and excess_liq > 1.0:
        liq_pts += min(8.0, excess_liq * 0.8)
    elif prev_liq_usd and prev_liq_usd > 0 and cand.liquidity_usd > prev_liq_usd:
        liq_pts += min(5.0, ((cand.liquidity_usd - prev_liq_usd) / prev_liq_usd) * 25.0)

    est_imp = ms.get("estimated_impact_pct")
    if not isinstance(est_imp, (int, float)) and cand.liquidity_usd > 0:
        est_imp = ((trade_size_sol * 150.0) / max(cand.liquidity_usd * 0.5, 1.0)) * 100.0
    friction_pts = 0.0
    if isinstance(est_imp, (int, float)):
        if est_imp <= 1.5:
            friction_pts = 8.0
        elif est_imp > 3.0:
            friction_pts = -min(15.0, (est_imp - 3.0) * 2.5)

    # 7. Recency & source bonus
    recency_pts = 0.0
    if 180.0 <= cand.pair_age_seconds <= 3600.0:
        recency_pts += 10.0
    elif cand.pair_age_seconds < 180.0:
        recency_pts += 6.0
    elif cand.pair_age_seconds <= 14400.0:
        recency_pts += 5.0
    if is_new_discovery:
        recency_pts += 8.0
    if cand.discovery_source in ("WHALE", "X"):
        recency_pts += 8.0
    elif cand.discovery_source in ("GECKO_NEW_POOLS", "BIRDEYE_NEW_LISTINGS"):
        recency_pts += 6.0
    if cand.boost_amount > 0:
        recency_pts += min(4.0, cand.boost_amount / 100.0)

    total = state_pts + accel_pts + mom_5m + mom_1h + struct_pts + pressure_pts + liq_pts + friction_pts + recency_pts
    return round(max(0.0, total), 2)


def screen_observation_candidate(
    cand: CandidateToken,
    *,
    config: AgentConfig,
) -> tuple[bool, str, str]:
    """Screen a candidate against broad observation thresholds. Returns (admitted, disposition, reason)."""
    if cand.market_cap_usd <= 0 and cand.liquidity_usd <= 0:
        return False, "DEFERRED", "MISSING_MARKET_DATA"
    if cand.market_cap_usd < config.OBSERVATION_MIN_MC_USD:
        return False, "REJECTED", "MC_BELOW_MIN"
    if cand.market_cap_usd > config.OBSERVATION_MAX_MC_USD:
        return False, "REJECTED", "MC_ABOVE_MAX"
    if cand.pair_age_seconds < config.OBSERVATION_MIN_POOL_AGE_SECONDS:
        return False, "DEFERRED", "POOL_AGE_BELOW_MIN"
    if cand.liquidity_usd < config.OBSERVATION_MIN_LIQUIDITY_USD:
        return False, "REJECTED", "LIQUIDITY_BELOW_MIN"
    if cand.volume_1h_usd < config.OBSERVATION_MIN_VOL_1H_USD:
        return False, "DEFERRED", "VOLUME_BELOW_MIN"
    return True, "ADMITTED", "OBSERVATION_ELIGIBLE"


async def run_scanner_node(
    state: dict[str, Any],
    *,
    config: AgentConfig,
    db: AgentDatabase,
    http_client: httpx.AsyncClient,
    jupiter: JupiterClient,
    gecko: GeckoTerminalClient,
    birdeye: Optional[BirdeyeClient] = None,
    snapshots: Optional[MarketSnapshotStore] = None,
) -> dict[str, Any]:
    """Discover candidates across free-tier sources, screen broadly, and maintain a dynamically ranked queue."""
    now_dt = utc_now()
    now_ts = now_dt.timestamp()
    st = db.get_state(now=now_dt)

    # Daily loss circuit breaker (disabled in paper when PAPER_DISABLE_DAILY_MAX_LOSS_HALT=True; always active in live)
    daily_start = float(st["daily_start_sol"])
    daily_pnl = float(st["daily_pnl_sol"])
    eff_daily_loss = config.effective_daily_max_loss_pct()
    if eff_daily_loss is not None and daily_start > 0 and (-daily_pnl / daily_start) >= eff_daily_loss:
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

    obs_thresholds = {
        "obs_min_mc": config.OBSERVATION_MIN_MC_USD,
        "obs_max_mc": config.OBSERVATION_MAX_MC_USD,
        "obs_min_liq": config.OBSERVATION_MIN_LIQUIDITY_USD,
        "obs_min_age_s": config.OBSERVATION_MIN_POOL_AGE_SECONDS,
        "obs_min_vol_1h": config.OBSERVATION_MIN_VOL_1H_USD,
        "max_tracked": config.MAX_TRACKED_CANDIDATES,
    }
    telemetry_events: list[dict[str, Any]] = []
    ignore_vamp_cd = config.vampire_mode() != "ENFORCED"

    # 1. Pre-fetch watchlist cleanup (open positions, active non-advisory cooldowns, stale timeout)
    existing_watchlist = db.get_watchlist()
    kept_watchlist: dict[str, dict[str, Any]] = {}
    for entry in existing_watchlist:
        mint = entry["mint"]
        if mint in open_mints:
            db.remove_from_watchlist(mint)
            continue
        if db.is_on_cooldown(mint, now=now_dt, ignore_vampire_cooldowns=ignore_vamp_cd):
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
        m_state = str(entry.get("market_state") or (entry.get("market_state_summary") or {}).get("market_state") or "")
        dormant_retain = liq >= 10_000.0 and m_state in ("DORMANT", "EMERGING", "EARLY_EXPANSION", "CONTINUATION")
        coiling = liq >= 40_000.0 and vamp < 0.65 and dist_1h is not None and dist_1h <= 0.05
        if dormant_retain:
            stale_limit = max(config.EARLY_EXPANSION_DORMANT_TTL_MINUTES, config.STALE_WATCH_TIMEOUT_MINUTES)
        elif coiling:
            stale_limit = max(25.0, config.STALE_WATCH_TIMEOUT_MINUTES)
        else:
            stale_limit = config.STALE_WATCH_TIMEOUT_MINUTES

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
            telemetry_events.append(
                {
                    "mint": mint,
                    "symbol": entry.get("symbol", ""),
                    "discovery_source": entry.get("discovery_source", "UNKNOWN"),
                    "stage": "TRACKED_QUEUE",
                    "disposition": "DEFERRED",
                    "reason": f"STALE_WATCH ({age_min:.1f}m)",
                    "mc_usd": cand.get("market_cap_usd"),
                    "liq_usd": liq,
                    "provenance": "watchlist_timeout",
                    "thresholds": obs_thresholds,
                }
            )
            continue
        kept_watchlist[mint] = entry

    # 2. Unified Multi-Source Discovery Merge
    source_by_mint: dict[str, str] = {}
    ordered_mints: list[str] = []

    def _add_mints(mints_iter: list[str], source: str) -> None:
        for m in mints_iter:
            if not m:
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

    if birdeye is not None and birdeye.is_configured:
        birdeye_mints = await birdeye.fetch_new_listings(
            http_client,
            min_liquidity=config.OBSERVATION_MIN_LIQUIDITY_USD,
        )
        _add_mints(birdeye_mints, "BIRDEYE_NEW_LISTINGS")

    gecko_new_mints = await gecko.fetch_new_pools_mints(http_client)
    _add_mints(gecko_new_mints, "GECKO_NEW_POOLS")

    gecko_mints = await gecko.fetch_trending_mints(http_client)
    _add_mints(gecko_mints, "GECKO_TRENDING")

    dex_mints, boosts = await fetch_dexscreener_discovery_mints(http_client, config)
    _add_mints(dex_mints, "DEXSCREENER")

    # Prune bounded ineligible cache so we skip unchanged dead mints without burning provider calls
    prune_timestamped_cache(
        _INELIGIBLE_CACHE,
        max_entries=_INELIGIBLE_MAX_ENTRIES,
        ttl_seconds=_INELIGIBLE_TTL_SECONDS,
        now=now_ts,
    )

    pre_filtered_mints: list[str] = []
    for m in ordered_mints:
        if m in open_mints:
            if m not in _INELIGIBLE_CACHE:
                _INELIGIBLE_CACHE[m] = {"fetched_at": now_ts, "reason": "ALREADY_OPEN_POSITION"}
                telemetry_events.append(
                    {
                        "mint": m,
                        "discovery_source": source_by_mint.get(m, "UNKNOWN"),
                        "stage": "DISCOVERY",
                        "disposition": "DEFERRED",
                        "reason": "ALREADY_OPEN_POSITION",
                        "provenance": "scanner_precheck",
                        "thresholds": obs_thresholds,
                    }
                )
            continue
        if db.is_on_cooldown(m, now=now_dt, ignore_vampire_cooldowns=ignore_vamp_cd):
            if m not in _INELIGIBLE_CACHE:
                _INELIGIBLE_CACHE[m] = {"fetched_at": now_ts, "reason": "ACTIVE_COOLDOWN"}
                telemetry_events.append(
                    {
                        "mint": m,
                        "discovery_source": source_by_mint.get(m, "UNKNOWN"),
                        "stage": "DISCOVERY",
                        "disposition": "DEFERRED",
                        "reason": "ACTIVE_COOLDOWN",
                        "provenance": "scanner_precheck",
                        "thresholds": obs_thresholds,
                    }
                )
            continue
        if m in _INELIGIBLE_CACHE and m not in kept_watchlist:
            continue
        pre_filtered_mints.append(m)

    fetch_mints = list(dict.fromkeys([*kept_watchlist.keys(), *pre_filtered_mints]))
    if not fetch_mints:
        if telemetry_events:
            db.log_discovery_events_batch(telemetry_events, max_rows=config.DISCOVERY_TELEMETRY_MAX_ROWS)
        return {"raw_candidates": []}

    pairs = await fetch_dexscreener_pairs_batched(http_client, config, fetch_mints)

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

    if config.ENABLE_JUPITER_DISCOVERY and best_pair_by_mint:
        enriched = await jupiter.enrich_mints(http_client, list(best_pair_by_mint.keys()))
        jup_meta_by_mint.update(enriched)

    # 3. Broad Observation Screening (separate from trade execution eligibility!)
    eligible: dict[str, tuple[CandidateToken, float]] = {}
    for mint in fetch_mints:
        pair = best_pair_by_mint.get(mint)
        src = source_by_mint.get(mint) or (kept_watchlist[mint].get("discovery_source") if mint in kept_watchlist else "DEXSCREENER")
        if pair is None:
            _INELIGIBLE_CACHE[mint] = {"fetched_at": now_ts, "reason": "MISSING_MARKET_DATA"}
            telemetry_events.append(
                {
                    "mint": mint,
                    "discovery_source": src,
                    "stage": "OBSERVATION_FILTER",
                    "disposition": "DEFERRED",
                    "reason": "MISSING_MARKET_DATA",
                    "provenance": "dexscreener_batch",
                    "thresholds": obs_thresholds,
                }
            )
            continue

        jmeta = jup_meta_by_mint.get(mint)
        if jmeta and jmeta.get("is_sus") is True:
            _INELIGIBLE_CACHE[mint] = {"fetched_at": now_ts, "reason": "SAFETY_JUPITER_IS_SUS"}
            telemetry_events.append(
                {
                    "mint": mint,
                    "symbol": str((pair.get("baseToken") or {}).get("symbol") or ""),
                    "discovery_source": src,
                    "stage": "SAFETY_GATE",
                    "disposition": "REJECTED",
                    "reason": "SAFETY_JUPITER_IS_SUS",
                    "provenance": "jupiter_audit",
                    "thresholds": obs_thresholds,
                }
            )
            continue

        cand = pair_to_candidate(
            pair,
            discovery_source=src,
            boost_amount=boosts.get(mint, 0.0),
            now_ts=now_ts,
        )
        if jmeta:
            cand.jup_organic_score = jmeta.get("organic_score")
            cand.jup_is_sus = jmeta.get("is_sus")
            cand.jup_meta = jmeta

        admitted, disp, reason = screen_observation_candidate(cand, config=config)
        prev_entry = kept_watchlist.get(mint)
        prev_cand = (prev_entry or {}).get("candidate") or {}
        if admitted and snapshots is not None:
            snapshots.record(
                mint,
                pair_address=cand.pair_address,
                market_data_source="dexscreener_pinned_pair",
                price_usd=cand.price_usd,
                market_cap_usd=cand.market_cap_usd,
                liquidity_usd=cand.liquidity_usd,
                volume_1h_usd=cand.volume_1h_usd,
                volume_5m_usd=cand.volume_5m_usd,
                buys_5m=cand.buys_5m,
                sells_5m=cand.sells_5m,
                ts=now_ts,
            )
        snap_summary = (
            snapshots.summarize(
                mint,
                pair_address=cand.pair_address,
                pool_age_seconds=cand.pair_age_seconds,
                trade_size_sol=config.TRADE_SIZE_SOL,
                paper_tx_fee_sol=config.PAPER_TX_FEE_SOL,
                now_ts=now_ts,
            )
            if (admitted and snapshots is not None and cand.pair_address)
            else None
        )
        rank_score = compute_candidate_rank_score(
            cand,
            prev_liq_usd=prev_cand.get("liquidity_usd"),
            prev_mc_usd=prev_cand.get("market_cap_usd"),
            is_new_discovery=(prev_entry is None),
            market_state_summary=snap_summary,
            trade_size_sol=config.TRADE_SIZE_SOL,
        )

        if not admitted:
            _INELIGIBLE_CACHE[mint] = {"fetched_at": now_ts, "reason": reason}
            telemetry_events.append(
                {
                    "mint": mint,
                    "symbol": cand.symbol,
                    "discovery_source": src,
                    "stage": "OBSERVATION_FILTER",
                    "disposition": disp,
                    "reason": reason,
                    "mc_usd": cand.market_cap_usd,
                    "liq_usd": cand.liquidity_usd,
                    "vol_1h_usd": cand.volume_1h_usd,
                    "pool_age_seconds": cand.pair_age_seconds,
                    "rank_score": rank_score,
                    "provenance": "dexscreener_pair",
                    "thresholds": obs_thresholds,
                }
            )
            continue

        eligible[mint] = (cand, rank_score)
        if prev_entry is None:
            telemetry_events.append(
                {
                    "mint": mint,
                    "symbol": cand.symbol,
                    "discovery_source": src,
                    "stage": "OBSERVATION_FILTER",
                    "disposition": "ADMITTED",
                    "reason": "OBSERVATION_ELIGIBLE",
                    "mc_usd": cand.market_cap_usd,
                    "liq_usd": cand.liquidity_usd,
                    "vol_1h_usd": cand.volume_1h_usd,
                    "pool_age_seconds": cand.pair_age_seconds,
                    "rank_score": rank_score,
                    "provenance": "dexscreener_pair",
                    "thresholds": obs_thresholds,
                }
            )

    # 4. Dynamically re-rank ALL eligible candidates (both existing watchlist and new discoveries)
    ranked_all = sorted(eligible.items(), key=lambda kv: kv[1][1], reverse=True)
    max_tracked = max(1, int(config.MAX_TRACKED_CANDIDATES))
    selected = ranked_all[:max_tracked]
    deferred = ranked_all[max_tracked:]
    selected_mints = {m for m, _ in selected}

    # Evict watchlist occupants that dropped out of eligible or were reprioritized out by higher-ranked candidates
    for mint, entry in kept_watchlist.items():
        if mint not in eligible:
            db.remove_from_watchlist(mint)
            telemetry_events.append(
                {
                    "mint": mint,
                    "symbol": entry.get("symbol", ""),
                    "discovery_source": entry.get("discovery_source", "UNKNOWN"),
                    "stage": "TRACKED_QUEUE",
                    "disposition": "DEFERRED",
                    "reason": "DROPPED_FROM_OBSERVATION",
                    "provenance": "scanner_refresh",
                    "thresholds": obs_thresholds,
                }
            )
        elif mint not in selected_mints:
            db.remove_from_watchlist(mint)
            telemetry_events.append(
                {
                    "mint": mint,
                    "symbol": entry.get("symbol", ""),
                    "discovery_source": entry.get("discovery_source", "UNKNOWN"),
                    "stage": "TRACKED_QUEUE",
                    "disposition": "DEFERRED",
                    "reason": "REPRIORITIZED_OUT",
                    "provenance": "dynamic_ranking",
                    "thresholds": obs_thresholds,
                }
            )

    for mint, (cand, rscore) in deferred:
        telemetry_events.append(
            {
                "mint": mint,
                "symbol": cand.symbol,
                "discovery_source": cand.discovery_source,
                "stage": "TRACKED_QUEUE",
                "disposition": "DEFERRED",
                "reason": "TRACKING_CAPACITY_DEFERRED",
                "mc_usd": cand.market_cap_usd,
                "liq_usd": cand.liquidity_usd,
                "vol_1h_usd": cand.volume_1h_usd,
                "pool_age_seconds": cand.pair_age_seconds,
                "rank_score": rscore,
                "provenance": "dynamic_ranking",
                "thresholds": obs_thresholds,
            }
        )

    # 5. Upsert top MAX_TRACKED_CANDIDATES into active_watchlist in a single batched transaction
    raw_candidates_out: list[dict[str, Any]] = []
    batch_entries: list[dict[str, Any]] = []
    for idx_sel, (mint, (cand, rscore)) in enumerate(selected):
        if birdeye is not None and birdeye.is_configured and cand.pair_address and idx_sel < 15:
            birdeye.enqueue_enrichment(mint, cand.pair_address, priority=1 if idx_sel < 5 else 2, now_ts=now_ts)
        prev_entry = kept_watchlist.get(mint)
        snap_summary = (
            snapshots.summarize(
                mint,
                pair_address=cand.pair_address,
                pool_age_seconds=cand.pair_age_seconds,
                trade_size_sol=config.TRADE_SIZE_SOL,
                paper_tx_fee_sol=config.PAPER_TX_FEE_SOL,
                now_ts=now_ts,
            )
            if (snapshots is not None and cand.pair_address)
            else None
        )
        peak_mc = max(float((prev_entry or {}).get("peak_mc") or 0.0), cand.market_cap_usd)
        low_mc = min(float((prev_entry or {}).get("low_mc") or cand.market_cap_usd), cand.market_cap_usd)
        entry_liq = float((prev_entry or {}).get("entry_liquidity_usd") or cand.liquidity_usd)
        leg2 = compute_leg2_score(
            buys_5m=cand.buys_5m,
            sells_5m=cand.sells_5m,
            vol_5m_usd=cand.volume_5m_usd,
            vol_1h_usd=cand.volume_1h_usd,
            price_change_5m_pct=cand.price_change_5m_pct,
            price_change_1h_pct=cand.price_change_1h_pct,
            market_cap_usd=cand.market_cap_usd,
            liquidity_usd=cand.liquidity_usd,
            entry_liquidity_usd=entry_liq,
            tracked_peak_mc=peak_mc,
            tracked_low_mc=low_mc,
        )
        batch_entries.append(
            {
                **(prev_entry or {}),
                "mint": cand.mint,
                "symbol": cand.symbol,
                "pair_address": cand.pair_address,
                "dex_id": cand.dex_id,
                "added_at": (prev_entry or {}).get("added_at") or now_dt.isoformat(),
                "safety_passed": bool((prev_entry or {}).get("safety_passed", False)),
                "entry_liquidity_usd": entry_liq,
                "peak_mc": peak_mc,
                "low_mc": low_mc,
                "leg2_score": leg2.score,
                "leg2_breakdown": {**leg2.model_dump(), "rank_score": rscore},
                "discovery_source": cand.discovery_source,
                "jup_organic_score": cand.jup_organic_score,
                "jup_meta": cand.jup_meta,
                "market_state": (snap_summary or {}).get("market_state", "INSUFFICIENT_EVIDENCE"),
                "market_state_summary": snap_summary,
                "candidate": cand.model_dump(),
            }
        )
        raw_candidates_out.append({**cand.model_dump(), "_rank_score": rscore})

    if batch_entries:
        await asyncio.to_thread(db.upsert_watchlist_entries_batch, batch_entries)

    if telemetry_events:
        await asyncio.to_thread(
            db.log_discovery_events_batch,
            telemetry_events,
            max_rows=config.DISCOVERY_TELEMETRY_MAX_ROWS,
        )

    watchlist_now = await asyncio.to_thread(db.get_watchlist)
    logger.info(
        "[Scanner] unified_discovered=%d fetched=%d pairs=%d obs_eligible=%d tracked=%d",
        len(ordered_mints),
        len(fetch_mints),
        len(best_pair_by_mint),
        len(eligible),
        len(watchlist_now),
    )
    return {"raw_candidates": raw_candidates_out}
