#!/usr/bin/env python3
"""End-to-end smoke test for local, Cloudflare Tunnel, or deployed Vercel dashboard URL."""

from __future__ import annotations

import argparse
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Chibi backend or Vercel dashboard deployment.")
    parser.add_argument(
        "--url",
        default="http://localhost:3000",
        help="Base URL of dashboard (http://localhost:3000 or https://your-app.vercel.app) or backend (http://127.0.0.1:8002)",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Optional Bearer token (needed only when hitting backend/tunnel directly; Vercel proxy injects its own).",
    )
    parser.add_argument(
        "--direct-backend",
        action="store_true",
        help="Check /health instead of /api/health (for direct backend or Cloudflare Tunnel checks).",
    )
    args = parser.parse_args()

    base = args.url.rstrip("/")
    headers = {"Authorization": f"Bearer {args.api_key}"} if args.api_key else {}
    health_path = "/health" if args.direct_backend else "/api/health"

    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        print(f"1. Checking {base}{health_path} ...")
        r_health = client.get(f"{base}{health_path}", headers=headers)
        if r_health.status_code != 200:
            print(f"FAIL: {health_path} returned HTTP {r_health.status_code}: {r_health.text}")
            return 1
        print(f"   OK: {r_health.json()}")

        print(f"2. Checking {base}/api/telemetry ...")
        r_tel = client.get(f"{base}/api/telemetry", headers=headers)
        if r_tel.status_code != 200:
            print(f"FAIL: /api/telemetry returned HTTP {r_tel.status_code}: {r_tel.text}")
            return 1
        data = r_tel.json()
        required_keys = [
            "focus_state",
            "execution_mode",
            "sol_balance",
            "daily_pnl_sol",
            "chart_positions",
            "whale_positions",
            "active_watchlist",
            "whale_discovery",
            "recent_trades",
            "updated_at",
        ]
        missing = [k for k in required_keys if k not in data]
        if missing:
            print(f"FAIL: /api/telemetry missing keys: {missing}")
            return 1
        print(
            f"   OK: mode={data['execution_mode']} focus={data['focus_state']} "
            f"sol={data['sol_balance']} open={len(data['active_positions'])}"
        )

    print("PASS: All smoke checks succeeded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
