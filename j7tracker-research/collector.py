"""Isolated J7Tracker Socket.IO v4 research collector (read-only, bounded duration)."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import socketio
from dotenv import load_dotenv

IGNORED_MINTS = frozenset({
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    "11111111111111111111111111111111",
})
_B58_RE = re.compile(r"\b([1-9A-HJ-NP-Za-km-z]{32,44})\b")

DOCUMENTED_EVENTS = (
    "initialTweets",
    "tweet",
    "tweet_update",
    "tweet_deleted",
    "quoted_tweet",
    "external_message",
    "token_meta",
    "following_update",
    "unfollowing_update",
    "affiliated_update",
    "unaffiliated_update",
    "follow_scan",
    "profile_update",
    "auth_error",
)


def _parse_ts_epoch(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return v / 1000.0 if v > 1e12 else v
    if isinstance(val, str):
        s = val.strip()
        try:
            v = float(s)
            return v / 1000.0 if v > 1e12 else v
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return None
    return None


def _extract_mints(obj: Any) -> list[str]:
    text = json.dumps(obj, ensure_ascii=False)
    out: list[str] = []
    seen: set[str] = set()
    for m in _B58_RE.findall(text):
        if m in seen or m in IGNORED_MINTS:
            continue
        if not any(ch.isdigit() for ch in m):
            continue
        seen.add(m)
        out.append(m)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=600)
    parser.add_argument("--out", type=str, default="/tmp/j7_capture/events.jsonl")
    args = parser.parse_args()

    env_path = Path(__file__).resolve().parent / ".env"
    load_dotenv(env_path)
    jwt = (os.environ.get("J7TRACKER_JWT") or "").strip()
    if not jwt:
        print("ERROR: J7TRACKER_JWT missing", file=sys.stderr)
        sys.exit(2)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path = out_path.parent / "session_meta.json"

    stats = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": args.duration,
        "connect_count": 0,
        "disconnect_count": 0,
        "connect_errors": [],
        "auth_errors": [],
        "unrecognized_events": {},
        "event_counts": {},
    }

    sio = socketio.Client(reconnection=True, logger=False, engineio_logger=False)
    fp = out_path.open("a", encoding="utf-8")

    def _record(event_name: str, payload: Any, *, recognized: bool = True) -> None:
        now_dt = datetime.now(timezone.utc)
        now_ep = now_dt.timestamp()
        stats["event_counts"][event_name] = stats["event_counts"].get(event_name, 0) + 1
        if not recognized:
            stats["unrecognized_events"][event_name] = stats["unrecognized_events"].get(event_name, 0) + 1

        if event_name == "initialTweets" and isinstance(payload, list):
            items = payload
            is_backlog = True
        else:
            items = [payload]
            is_backlog = False

        for item in items:
            d = item if isinstance(item, dict) else {"raw": item}
            platform = str(
                d.get("platform")
                or ("webhook" if d.get("isWebhook") else None)
                or (d.get("source") if d.get("source") == "external" else None)
                or ("x" if event_name in ("tweet", "tweet_update", "tweet_deleted", "quoted_tweet", "following_update", "unfollowing_update", "affiliated_update", "unaffiliated_update", "follow_scan", "profile_update", "initialTweets") else "unknown")
            )
            author = d.get("author") or d.get("user") or {}
            source_id = (
                author.get("handle")
                or author.get("username")
                or author.get("screen_name")
                or author.get("name")
                or d.get("channel")
                or d.get("channelName")
                or d.get("source_handle")
                or ""
            )
            msg_id = str(d.get("id") or d.get("tweetId") or d.get("messageId") or d.get("mint") or "")
            orig_raw = d.get("createdAt") or d.get("timestamp") or d.get("ts") or d.get("publishedAt")
            orig_ep = _parse_ts_epoch(orig_raw)
            lat = round(now_ep - orig_ep, 3) if (orig_ep is not None and not is_backlog) else None
            rec = {
                "received_at_utc": now_dt.isoformat(),
                "received_epoch": now_ep,
                "event_type": event_name,
                "recognized": recognized,
                "is_backlog": is_backlog,
                "platform": platform,
                "source_identity": str(source_id),
                "message_id": msg_id,
                "originating_ts": orig_raw,
                "originating_epoch": orig_ep,
                "live_latency_s": lat,
                "solana_mints": _extract_mints(d),
                "payload": d,
            }
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fp.flush()

    @sio.event
    def connect() -> None:
        stats["connect_count"] += 1
        sio.emit("user_connected", jwt)

    @sio.event
    def disconnect() -> None:
        stats["disconnect_count"] += 1

    @sio.event
    def connect_error(data: Any) -> None:
        stats["connect_errors"].append({"ts": datetime.now(timezone.utc).isoformat(), "err": str(data)[:200]})

    for ev in DOCUMENTED_EVENTS:
        def _make_handler(name: str):
            def _h(data: Any = None) -> None:
                if name == "auth_error":
                    stats["auth_errors"].append({"ts": datetime.now(timezone.utc).isoformat(), "err": data})
                _record(name, data, recognized=True)
            return _h
        sio.on(ev, _make_handler(ev))

    @sio.on("*")
    def catch_all(event: str, data: Any = None) -> None:
        if event not in DOCUMENTED_EVENTS and event not in ("connect", "disconnect", "connect_error"):
            _record(event, data, recognized=False)

    stop = False

    def _sig(*_: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    sio.connect("https://dfw.j7tracker.io", transports=["websocket"], auth={"token": jwt}, wait_timeout=15)
    t_end = time.monotonic() + args.duration
    while not stop and time.monotonic() < t_end:
        time.sleep(1.0)

    try:
        sio.disconnect()
    except Exception:
        pass
    fp.close()
    stats["ended_at_utc"] = datetime.now(timezone.utc).isoformat()
    meta_path.write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in stats.items() if k != "auth_errors"}, indent=2))


if __name__ == "__main__":
    main()
