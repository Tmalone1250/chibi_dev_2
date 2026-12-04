#!/usr/bin/env python3
"""One-time interactive CLI helper to generate backend/data/telegram_caller.session.

Usage:
    backend/.venv/bin/python scripts/telegram_auth.py

Reads TELEGRAM_API_ID, TELEGRAM_API_HASH, and TELEGRAM_SESSION_PATH from backend/.env
(or environment variables). Never commit the resulting .session file.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient


async def _main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    env_file = repo_root / "backend" / ".env"
    if env_file.exists():
        load_dotenv(env_file)

    api_id_raw = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    session_rel = os.environ.get("TELEGRAM_SESSION_PATH", "backend/data/telegram_caller.session").strip()

    if not api_id_raw or not api_hash:
        print(
            "ERROR: Set TELEGRAM_API_ID and TELEGRAM_API_HASH in backend/.env (from https://my.telegram.org/apps).",
            file=sys.stderr,
        )
        return 1

    try:
        api_id = int(api_id_raw)
    except ValueError:
        print("ERROR: TELEGRAM_API_ID must be an integer.", file=sys.stderr)
        return 1

    session_path = Path(session_rel)
    if not session_path.is_absolute():
        session_path = repo_root / session_path
    session_path.parent.mkdir(parents=True, exist_ok=True)

    session_arg = str(session_path)
    if session_arg.endswith(".session"):
        session_arg = session_arg[:-8]

    print(f"Initializing read-only Telegram session at: {session_path}")
    client = TelegramClient(session_arg, api_id, api_hash)
    await client.start()
    me = await client.get_me()
    handle = getattr(me, "username", None) or getattr(me, "first_name", "unknown")
    print(f"Authenticated successfully as @{handle} (id={getattr(me, 'id', 'unknown')}).")
    print("Session file saved. Keep *.session excluded from Git.")
    await client.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
