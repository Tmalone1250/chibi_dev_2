#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "[Chibi] Starting backend on http://127.0.0.1:8002 ..."
(
  cd "$ROOT_DIR/backend"
  exec .venv/bin/python -m chibi.main
) &
BACKEND_PID=$!

echo "[Chibi] Starting Next.js dashboard on http://localhost:3000 ..."
(
  cd "$ROOT_DIR/dashboard"
  export BACKEND_API_URL="${BACKEND_API_URL:-http://127.0.0.1:8002}"
  exec npm run dev
) &
FRONTEND_PID=$!

cleanup() {
  echo "[Chibi] Shutting down..."
  kill "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
}
trap cleanup INT TERM EXIT

wait "$BACKEND_PID" "$FRONTEND_PID"
