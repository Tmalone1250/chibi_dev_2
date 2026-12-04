"""Clean Uvicorn entrypoint for CHIBI Manual Trading Terminal (Step 1 Foundation).

Starts ONLY the FastAPI HTTP server. Zero autonomous trading loops, zero LangGraph
workflows, and zero execution workers are started.
"""

from __future__ import annotations

import logging

import uvicorn

from chibi.api.app import create_app
from chibi.config import load_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("chibi.main")


def run() -> None:
    """Start the FastAPI backend server."""
    cfg = load_config()
    logger.info(
        "Starting CHIBI Terminal Foundation | api=http://%s:%d | db=%s | auth=%s | trading_authority=false",
        cfg.TERMINAL_HOST,
        cfg.TERMINAL_PORT,
        cfg.TERMINAL_DUCKDB_PATH,
        bool(cfg.TERMINAL_API_KEY.strip()),
    )
    app = create_app(config=cfg)
    uvicorn.run(
        app,
        host=cfg.TERMINAL_HOST,
        port=cfg.TERMINAL_PORT,
        log_level="info",
    )


if __name__ == "__main__":
    run()
