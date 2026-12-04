"""RugCheck summary client and fail-closed structural parser."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from chibi.config import TerminalConfig

logger = logging.getLogger("chibi.clients.rugcheck")

_RECOGNIZED_RUGCHECK_KEYS = frozenset(
    {
        "riskScore",
        "score",
        "rugged",
        "risks",
        "markets",
        "mintAuthority",
        "freezeAuthority",
        "topHolders",
    }
)


async def fetch_rugcheck_summary(
    client: httpx.AsyncClient,
    config: TerminalConfig,
    mint: str,
) -> Optional[dict[str, Any]]:
    url = f"{config.RUGCHECK_BASE_URL.rstrip('/')}/tokens/{mint}/report/summary"
    try:
        resp = await client.get(url, timeout=10.0)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, dict) or not (_RECOGNIZED_RUGCHECK_KEYS & set(data.keys())):
            return None
        return data
    except Exception as exc:
        logger.debug("RugCheck error for %s: %s", mint, exc)
        return None
