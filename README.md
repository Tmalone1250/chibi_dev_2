# CHIBI Manual Solana Trading Terminal

Clean manual Solana trading terminal foundation built selectively from reusable infrastructure in `Tmalone1250/chibi_dev_2`.

> **Implementation Phase:** Step 1 — Clean Application Foundation (`feat/chibi-terminal-v1`).
> Zero autonomous trading workers, zero wallet signing, and zero live transaction submission exist in this step.

## Architecture Overview

- **Backend (`backend/`)**: Minimal FastAPI service (`chibi-terminal`) with Bearer token authentication, CORS, an isolated DuckDB database (`data/chibi_terminal.duckdb`), bounded memory/thread guards, and reused read-only / quote-only market data clients (Birdeye, DexScreener, GeckoTerminal, Helius, Jupiter, RugCheck).
- **Frontend (`dashboard/`)**: Minimal Next.js 15 App Router shell with a secure server-side proxy (`src/lib/backend-proxy.ts`) forwarding requests to the FastAPI backend without exposing API keys to the browser.
- **Database Isolation**: Uses `backend/data/chibi_terminal.duckdb` by default. Legacy autonomous trading databases (`chibi_agent.duckdb`) on `master` are never touched.

## Local Setup & Startup

### 1. Backend Setup

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Optional: set `TERMINAL_API_KEY` in `backend/.env` and matching `BACKEND_API_KEY` in `dashboard/.env.local` to enable Bearer token authentication on `/api/v1/health/providers`.

### 2. Frontend Setup

```bash
cd dashboard
npm install
cp .env.example .env.local
```

### 3. Run Locally

Start both backend (`http://127.0.0.1:8002`) and frontend (`http://localhost:3000`):

```bash
./scripts/dev.sh
```

Or run each service individually:

```bash
# Terminal 1 — Backend
cd backend
.venv/bin/python -m chibi.main

# Terminal 2 — Frontend
cd dashboard
npm run dev
```

## Verification Commands

```bash
# Backend unit & API tests
cd backend && .venv/bin/pytest -q

# Frontend typecheck, unit tests, and production build
cd dashboard && npm run typecheck && npm test && npm run build
```

## Roadmap

1. **Step 1 (Current):** Clean application foundation, isolated DuckDB, secure proxy, provider clients, health endpoints, minimal shell.
2. **Step 2:** Discovery and market intelligence.
3. **Step 3:** Manual trading and user-configured position protection.
4. **Step 4:** Trading UI and final integration.
