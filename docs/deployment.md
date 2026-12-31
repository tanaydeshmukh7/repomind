# RepoMind Deployment & Local Setup Guide

## Windows Local Setup

### 1. Prerequisites
- Python 3.11+ (verified on Python 3.14.0)
- Node.js 18+ (verified on Node v22.21.0 / npm 10.9.4)
- Git

### 2. Backend Setup (FastAPI)

```powershell
cd backend
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Run backend tests (always from backend/)
python -m pytest -v -p no:cacheprovider
# Start API server
python -m uvicorn app.main:app --reload --port 8000
```

> Note: Running `pytest` from the repository root fails with `ModuleNotFoundError: No module named 'app'` because there is no root `pyproject.toml`/`pytest.ini` pythonpath config. Always run from `backend/`.

### 3. Frontend Setup (React + Vite)

```powershell
cd frontend
npm install
npx tsc --noEmit
npm run build
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api/*` to `http://localhost:8000` (configured in `frontend/vite.config.ts`).

## Environment Variables (`backend/.env`)

| Variable | Default | Purpose |
|----------|---------|---------|
| `APP_ENV` | `development` | `development` or `production` |
| `REPO_MIND_MODE` | `local` | `local` (stdio MCP enabled) or `deployed` (honest `pending_remote_transport` without remote URL) |
| `ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated CORS origins |
| `PORT` | `8000` | Server port |
| `GITHUB_TOKEN` | *(empty)* | Optional GitHub PAT (raises rate limit from 60 to 5,000 req/hr) |
| `AI_PROVIDER` | `local` | `local` \| `openai_compatible` \| `gemini` \| `irys` |
| `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL` | *(empty / OpenAI / `gpt-4o-mini`)* | OpenAI-compatible provider config |
| `AI_TIMEOUT_SECONDS`, `AI_MAX_RETRIES`, `AI_RETRY_BACKOFF_SECONDS` | `30.0`, `2`, `0.6` | AI HTTP reliability controls |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | *(empty / `gemini-2.0-flash`)* | Google Gemini provider config |
| `IRYS_API_KEY`, `IRYS_API_BASE_URL`, `IRYS_MODEL`, `IRYS_PROTOCOL_VERIFIED` | *(empty / `false`)* | Hosted Irys AI inference (kept pending until official protocol verified) |
| `BLACKBOARD_MCP_ENABLED` | `true` | Enable/disable Blackboard MCP adapter |
| `BLACKBOARD_MCP_COMMAND` | `npx` | Executable used for stdio MCP transport |
| `BLACKBOARD_MCP_ARGS` | `--yes @iqidis/blackboard-mcp` | Arguments passed to MCP command |
| `BLACKBOARD_MCP_PROJECT_DIR` | *(empty)* | Optional `CLAUDE_PROJECT_DIR` override for MCP `.blackboard/` store |
| `BLACKBOARD_DEFAULT_ID` | *(empty)* | Optional active blackboard ID displayed/queried read-only in status |
| `BLACKBOARD_REMOTE_TRANSPORT_URL` | *(empty)* | Reserved for a verified remote MCP transport (none shipped with `@iqidis/blackboard-mcp@0.2.4`) |
| `BLACKBOARD_TIMEOUT_SECONDS` | `15.0` | Timeout for stdio MCP requests (`>0`, `<=120`) |
| `MAX_SYNC_RETRIES` | `2` | Bounded retry count for SyncManager & SupabaseStore (`0..10`) |
| `API_AUTH_TOKEN` | *(empty)* | Optional locally; **REQUIRED** when `APP_ENV=production` or `REPO_MIND_MODE=deployed` |
| `API_RATE_LIMIT_PER_MIN` | `60` | Process-local sliding-window rate limit per client IP (`0` disables) |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | *(empty)* | Optional backend-only Supabase persistence (never put in frontend env) |
| `BLACKBOARD_DIR` | `data/blackboards` | Legacy `SwarmBlackboard` JSON directory |
| `UNIFIED_BLACKBOARD_DIR` | `data/unified_blackboards` | Unified adapter, sync queue, and activity log directory |

Frontend env (`frontend/.env`):
- `VITE_API_BASE_URL` — leave empty in local dev to use Vite's `/api` proxy; set to backend URL in production (never put secrets in `VITE_*` variables).

## Optional Supabase Setup

1. Create a Supabase project.
2. Execute `backend/supabase_schema.sql` in the Supabase SQL Editor (creates `public.repositories`, `public.swarm_blackboards`, and `public.chat_messages`).
3. Set `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` in `backend/.env` (backend-only).
4. `SupabaseStore` handles round-trip upsert/fetch with retry limits, deterministic `chat_messages` deduplication, credential scrubbing, and stale-overwrite protection (`SwarmBlackboard.hydrate_from_supabase()`).

> Status note: Live Supabase round-trip verification requires actual credentials in `backend/.env`. Unit tests use `httpx.MockTransport` and do not prove live connectivity.

## Render + Vercel Production Authentication Architecture

RepoMind uses a **same-origin Vercel server-side proxy** (`frontend/api/proxy.ts`) so `API_AUTH_TOKEN` never reaches the browser:

```
Browser (https://repomind-neon.vercel.app)
  │  GET/POST /api/*   (same-origin, NO secrets in browser JS)
  ▼
Vercel Serverless Function (frontend/api/proxy.ts, Node.js runtime)
  │  1. Strict allowlist of 22 RepoMind routes & methods (no SSRF / open proxy)
  │  2. Same-origin check on POST + 1 MB body cap + AbortController timeout
  │  3. Strips client Authorization/Cookie; injects Authorization: Bearer API_AUTH_TOKEN
  │  4. Forwards client IP via X-Forwarded-For for per-user rate limiting
  │  5. Blocks privileged operational routes unless ADMIN_ACCESS_TOKEN or private opt-in
  ▼
Render FastAPI Backend (https://<your-render-service>.onrender.com)
  │  SecurityMiddleware verifies constant-time Bearer token (fail-closed in production)
  └─ Process-local rate limiter keyed on forwarded client IP
```

> **Important Security Boundary (User Auth vs. Service Token):**
> The shared `API_AUTH_TOKEN` authenticates **Vercel → Render** only. It does **not** provide end-user accounts, login sessions, or multi-tenant data isolation. For a public SaaS deployment with private user repositories or isolated blackboards, add real user authentication (e.g., Supabase Auth, Clerk, or Auth0) and per-user row-level ownership checks.
>
> By default in production, the 6 privileged operational endpoints (`POST /api/blackboard/initialize`, `POST /api/blackboard/sync`, `POST /api/blackboard/activity/resync`, `POST /api/supabase/test`, `POST /api/irys-swarms/test`, `POST /api/irys-swarms/run`) return **HTTP 403** through the proxy unless either:
> - `ADMIN_ACCESS_TOKEN` is set in Vercel (requiring a matching `X-Admin-Token` header), OR
> - `ALLOW_PUBLIC_ADMIN_OPS=true` is explicitly set (use only when protected by **Vercel Deployment Protection** / single-owner access).

## Render Deployment Instructions

`backend/render.yaml` deploys the FastAPI service (`runtime: python`, `startCommand: uvicorn app.main:app --host 0.0.0.0 --port $PORT`, `healthCheckPath: /api/health`):

1. Connect `tanaydeshmukh7/repomind` (branch `main`) to Render with **Root Directory** set to `backend`.
2. Set environment variables in Render Dashboard:
   - `PYTHON_VERSION=3.12.8`
   - `APP_ENV=production`
   - `REPO_MIND_MODE=deployed`
   - `API_AUTH_TOKEN=<strong-random-token>` (**mandatory** — startup fails closed without it)
   - `ALLOWED_ORIGINS=https://repomind-neon.vercel.app` (trailing slashes are stripped automatically)
   - `BLACKBOARD_MCP_ENABLED=false` (stdio MCP cannot run on Render Python runtime)
   - `IRYS_SWARMS_ENABLED=false` (optional local Python 3.12/3.13 CLI venv is not present on Render)
   - `API_RATE_LIMIT_PER_MIN=60`
   - Optional integrations: `GITHUB_TOKEN`, `AI_PROVIDER`, `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `IRYS_API_KEY`, `IRYS_API_BASE_URL`, `IRYS_MODEL`, `IRYS_PROTOCOL_VERIFIED`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`

## Vercel Deployment Instructions (`frontend/`)

1. Keep `VITE_API_BASE_URL` **blank/unset** so the React SPA calls the same-origin proxy at `/api/*`.
2. Configure **server-only** environment variables in Vercel Project Settings → Environment Variables (Production):
   - `BACKEND_API_URL=https://<your-render-service>.onrender.com` (HTTPS origin only, no trailing slash or path)
   - `API_AUTH_TOKEN=<exact same token as Render API_AUTH_TOKEN>`
   - `PROXY_TIMEOUT_MS=55000` *(optional, defaults to `55000`)*
   - `ADMIN_ACCESS_TOKEN=<optional strong token>` *(protects the 6 operational endpoints)*
   - `ALLOW_PUBLIC_ADMIN_OPS=false` *(leave `false` for public deployments)*
   - `PROXY_ALLOWED_ORIGINS=https://repomind-neon.vercel.app` *(optional extra allowed origins for POST)*
3. Redeploy Vercel (`cd frontend && vercel deploy --prod --yes`) so the serverless proxy picks up the new env vars.
4. **Never** put `API_AUTH_TOKEN`, `ADMIN_ACCESS_TOKEN`, `BACKEND_API_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `GEMINI_API_KEY`, `GITHUB_TOKEN`, or `IRYS_API_KEY` into any `VITE_*` variable.

## Security & Production Limitations

- **Fail-closed production auth:** When `APP_ENV=production` or `REPO_MIND_MODE=deployed` and `API_AUTH_TOKEN` is missing, `Settings.validate_startup()` raises `RuntimeError` and `SecurityMiddleware` returns HTTP `503` on all non-health `/api/*` routes.
- **Constant-time comparison:** Bearer tokens are compared with `hmac.compare_digest` on the backend and constant-time comparison in the Vercel proxy.
- **Process-local rate limiting:** `InMemoryRateLimiter` resets on restart and is **not** shared across multiple workers or replicas. Use Redis or an API gateway limiter for distributed deployments.
- **No multi-tenant isolation:** Single-token service auth protects Vercel → Render; it does **not** isolate individual users' blackboards (`multi_tenant_isolated: false`, `production_ready: false`).
- **Ephemeral disk:** Render's default filesystem is ephemeral. Without a persistent disk or configured Supabase hydration, local JSON blackboards, `sync_queue.json`, and `activity_log.json` are lost on redeploy/restart.
- **Remote MCP transport:** `@iqidis/blackboard-mcp@0.2.4` supports stdio only. Render's `runtime: python` service cannot reach a developer's Antigravity MCP session and reports `pending_remote_transport` until a verified remote transport or Node.js sidecar + persistent disk is provisioned.
