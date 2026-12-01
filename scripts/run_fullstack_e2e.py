#!/usr/bin/env python3
"""Cross-process E2E verification: Real Uvicorn Backend (:8012) <-> Real Next.js Production Server (:3012)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
BACKEND_PY = ROOT / "backend" / ".venv" / "bin" / "python"
DASHBOARD_DIR = ROOT / "dashboard"
API_KEY = "e2e-vercel-proxy-secret"
BACKEND_PORT = 8012
FRONTEND_PORT = 3012


def _wait_ready(url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=2.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                r = client.get(url)
                if r.status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.4)
    raise RuntimeError(f"Timed out waiting for {url}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "e2e_test.duckdb"
        backend_env = {
            **os.environ,
            "DUCKDB_PATH": str(db_path),
            "TELEMETRY_HOST": "127.0.0.1",
            "TELEMETRY_PORT": str(BACKEND_PORT),
            "TELEMETRY_API_KEY": API_KEY,
            "PAPER_STARTING_SOL": "1.5",
        }
        backend_code = (
            "import uvicorn; "
            "from chibi.api.app import create_app; "
            "from chibi.config import load_config; "
            "cfg = load_config(); "
            "app = create_app(config=cfg); "
            "uvicorn.run(app, host=cfg.TELEMETRY_HOST, port=cfg.TELEMETRY_PORT, log_level='warning')"
        )
        backend_proc = subprocess.Popen(
            [str(BACKEND_PY), "-c", backend_code],
            cwd=str(ROOT / "backend"),
            env=backend_env,
        )

        frontend_env = {
            **os.environ,
            "BACKEND_API_URL": f"http://127.0.0.1:{BACKEND_PORT}",
            "BACKEND_API_KEY": API_KEY,
            "PORT": str(FRONTEND_PORT),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
        frontend_proc = subprocess.Popen(
            ["npx", "next", "start", "-p", str(FRONTEND_PORT)],
            cwd=str(DASHBOARD_DIR),
            env=frontend_env,
        )

        try:
            _wait_ready(f"http://127.0.0.1:{BACKEND_PORT}/health")
            _wait_ready(f"http://127.0.0.1:{FRONTEND_PORT}/api/health")

            with httpx.Client(timeout=10.0, trust_env=False) as client:
                # 1. Direct backend without Bearer key MUST return 401
                r_unauth = client.get(f"http://127.0.0.1:{BACKEND_PORT}/api/telemetry")
                assert r_unauth.status_code == 401, f"Expected 401, got {r_unauth.status_code}"

                # 2. Next.js server-side proxy injects BACKEND_API_KEY and returns 200
                r_health = client.get(f"http://127.0.0.1:{FRONTEND_PORT}/api/health")
                assert r_health.status_code == 200 and r_health.json()["auth_enabled"] is True

                r_tel = client.get(f"http://127.0.0.1:{FRONTEND_PORT}/api/telemetry")
                assert r_tel.status_code == 200
                tel = r_tel.json()
                assert tel["sol_balance"] == 1.5
                assert tel["focus_state"] == "SCANNING"

                # 3. CSV export proxy works end-to-end
                r_csv = client.get(f"http://127.0.0.1:{FRONTEND_PORT}/api/export/actions")
                assert r_csv.status_code == 200
                assert "timestamp_utc,bot,mode,action" in r_csv.text

                # 4. Helius sync proxy works end-to-end
                r_sync = client.post(f"http://127.0.0.1:{FRONTEND_PORT}/api/webhooks/helius/sync")
                assert r_sync.status_code == 200

                # 5. Dashboard SSR HTML renders cleanly
                r_html = client.get(f"http://127.0.0.1:{FRONTEND_PORT}/")
                assert r_html.status_code == 200
                assert "Chibi Trading Agent" in r_html.text

                # 6. Graceful 503 when backend goes offline
                backend_proc.terminate()
                backend_proc.wait(timeout=5)
                r_down = client.get(f"http://127.0.0.1:{FRONTEND_PORT}/api/telemetry")
                assert r_down.status_code == 503
                assert r_down.json()["detail"] == "Backend unreachable"

            print("PASS: Full-stack cross-process E2E (FastAPI + Bearer Auth <-> Next.js Proxy <-> SSR) succeeded!")
            return 0
        finally:
            if backend_proc.poll() is None:
                backend_proc.terminate()
            if frontend_proc.poll() is None:
                frontend_proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
