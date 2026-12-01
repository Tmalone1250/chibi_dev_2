# Chibi Solana Trading Agent (`chibi_dev_2`)

Clean-room, modular Solana memecoin trading agent built with **LangGraph**, **DuckDB**, **FastAPI**, **Gemini Decisions (`gemini-decision-1`, `v1beta`)**, **Jupiter Swap V2**, and a **Next.js 15 / Vercel Dashboard** wired through server-side API proxies.

## Architecture

- **`backend/`**: Unified Python 3.12 package (`chibi`) running the 3-State Focus Machine (`SCANNING -> IN_POSITION -> WATCHING_REENTRY`), Dual-Lane 3+3 concurrency (Chart + Whale Scalp), DuckDB persistence (`256MB` / `2 threads` Pi-safe limits), and FastAPI on **`127.0.0.1:8002`**.
- **`dashboard/`**: Next.js 15 App Router dashboard. Every browser request calls same-origin `/api/*` Route Handlers, which proxy server-side to `BACKEND_API_URL` with optional `Authorization: Bearer <BACKEND_API_KEY>` (zero Mixed Content, CORS, or leaked secrets).

---

## 1. Local Laptop Quick Start

```bash
# Backend setup
cd backend
cp .env.example .env
# Fill in GEMINI_API_KEY, JUPITER_API_KEY (and optional TELEMETRY_API_KEY)
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# Dashboard setup
cd ../dashboard
cp .env.example .env.local
npm install

# Run both together (backend :8002 + dashboard :3000)
cd ..
chmod +x scripts/dev.sh
./scripts/dev.sh
```

Verify locally:
```bash
backend/.venv/bin/python scripts/smoke_test.py --url http://localhost:3000
```

---

## 2. Connecting Vercel to Laptop or Raspberry Pi (Cloudflare Tunnel)

1. Set a strong secret in `backend/.env`:
   ```env
   TELEMETRY_HOST=127.0.0.1
   TELEMETRY_PORT=8002
   TELEMETRY_API_KEY=your-long-random-secret
   ```
2. Expose `http://127.0.0.1:8002` over HTTPS using Cloudflare Tunnel (`cloudflared`):
   - Quick test on laptop: `cloudflared tunnel --url http://127.0.0.1:8002`
   - Named tunnel on Pi/laptop: see `deploy/raspberry-pi/cloudflared-config.yml`.
3. Deploy `dashboard/` to **Vercel**:
   - Set **Root Directory** to `dashboard`.
   - Set **Environment Variables** in Vercel Project Settings:
     - `BACKEND_API_URL` = `https://chibi-api.yourdomain.com` (your Cloudflare Tunnel URL)
     - `BACKEND_API_KEY` = `your-long-random-secret` (matches `TELEMETRY_API_KEY`)
4. Run the smoke test against your deployed Vercel URL:
   ```bash
   backend/.venv/bin/python scripts/smoke_test.py --url https://your-app.vercel.app
   ```

---

## 3. Migrating from Laptop to Raspberry Pi (ARM64)

1. Clone `chibi_dev_2` on your 64-bit Raspberry Pi OS and install `backend/.venv`.
2. Copy your `backend/.env` and `backend/data/chibi_agent.duckdb` snapshot from the laptop.
3. Install the systemd service from `deploy/raspberry-pi/chibi-agent.service` and `cloudflared`:
   ```bash
   sudo cp deploy/raspberry-pi/chibi-agent.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now chibi-agent
   ```
4. Point your Cloudflare Tunnel (`chibi-api.yourdomain.com`) to `http://127.0.0.1:8002` on the Pi — Vercel requires **zero changes**.

---

## 4. Running Tests

```bash
# Backend unit + integration + full-lifecycle paper E2E tests
cd backend && .venv/bin/pytest -v

# Dashboard typecheck, production build, and Playwright E2E
cd dashboard && npm run typecheck && npm run build && npm run test:e2e
```
