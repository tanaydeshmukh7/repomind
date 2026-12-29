# RepoMind Architecture

This document describes the **implemented** architecture of RepoMind as verified in the repository.

## High-Level System Overview

```text
React 19 + Vite 6 + TypeScript + Tailwind CSS v4 (frontend/)
  │  HTTP/JSON via /api/* (Vite dev proxy -> http://localhost:8000, or VITE_API_BASE_URL)
  ▼
FastAPI + Uvicorn + Pydantic v2 + HTTPX (backend/app/main.py)
  ├── SecurityMiddleware (backend/app/security.py)
  │     ├── Optional bearer auth in local dev; fail-closed in production/deployed mode
  │     └── Process-local sliding-window per-client rate limiter
  ├── GitHubClient (backend/app/github.py)
  │     └── Async GitHub REST API client + in-memory TTL cache (300s / 180s issues)
  ├── Static Analyzer (backend/app/analyzer.py)
  │     └── Repo stats, architecture graph, Python AST / regex symbols, static bug checks
  ├── AI Provider Layer (backend/app/ai.py + backend/app/irys_adapter.py)
  │     └── local (default) | openai_compatible | gemini | irys (pending official API)
  ├── Five Specialized Agents (backend/app/agents/swarm.py)
  │     └── RepositoryResearchAgent, CodeAnalysisAgent, BugDetectionAgent,
  │         ContributionRecommendationAgent, ResponseSynthesisAgent
  └── Unified Blackboard Layer (backend/app/blackboard/)
        ├── LocalBlackboardAdapter  (atomic JSON: <store_dir>/<id>/state.json + snapshots/)
        ├── IrysMcpAdapter          (StdioMcpTransport JSON-RPC 2.0 in local mode;
        │                            pending_remote_transport in deployed mode)
        ├── SyncManager             (client-side dedup, conflict detection, persistent queue)
        ├── AgentBlackboardBridge   (context reads, persistence, ActivityStore audit log)
        ├── BlackboardRegistry      (explicitly separates MCP, Supabase, hosted Irys AI)
        ├── BlackboardService       (runtime singleton powering /api/blackboard/*)
        └── SupabaseStore           (optional backend-only PostgREST client for 3 tables)
```

## Three Explicitly Separated Integrations

RepoMind keeps these three integrations independent so a missing or pending component never breaks core analysis:

1. **Blackboard MCP (`@iqidis/blackboard-mcp@0.2.4`)** — Persistent structured reasoning store (documents, typed entries, edges, disputes, signals, convergence, synthesis, snapshots).
   - **Local mode (`REPO_MIND_MODE=local`):** Uses genuine newline-delimited JSON-RPC 2.0 over stdio (`StdioMcpTransport`) with `BLACKBOARD_MCP_OUTPUT=json` for tool payload formatting.
   - **Deployed mode (`REPO_MIND_MODE=deployed`):** `@iqidis/blackboard-mcp@0.2.4` supports stdio only. Without a verified remote transport URL, `IrysMcpAdapter` honestly reports `pending_remote_transport`.
2. **Supabase Persistence (`backend/app/blackboard/supabase_store.py`)** — Optional backend-only cloud store covering `public.swarm_blackboards`, `public.repositories`, and `public.chat_messages` defined in `backend/supabase_schema.sql`. Uses `SUPABASE_SERVICE_ROLE_KEY` exclusively server-side.
3. **Hosted Irys AI Inference (`backend/app/irys_adapter.py`)** — Separate pending API integration. `DedicatedIrysAdapter` exposes 5 connection states and 5 use-case interfaces but refuses HTTP requests (`error_code="unverified"`) until official endpoint specifications and approved credentials are verified.

## Frontend Architecture

- **Framework:** React 19, Vite 6, TypeScript 5.7, Tailwind CSS v4, React Router v7, `lucide-react`, `react-markdown` + `remark-gfm`.
- **Routes (8 total in `frontend/src/App.tsx`):** `/`, `/dashboard`, `/explorer`, `/explain`, `/bugs`, `/contributions`, `/chat`, `/settings`.
- **State:** `RepoContext` (`frontend/src/hooks/useRepoContext.tsx`) stores `recentRepos` and `lastRepoUrl` in `localStorage`. In-memory `analysis`, `bugReport`, `contributions`, and `chatMessages` reset on full browser reload (see Known Limitations).
- **API Client:** `frontend/src/services/api.ts` wraps all backend endpoints including `getBlackboardStatus()`, `getBlackboardActivity()`, and `syncBlackboard()`.
- **Settings & Blackboard UI:** `frontend/src/components/BlackboardStatusPanel.tsx` renders inside `SettingsPage.tsx`, displaying runtime mode, active blackboard ID, separate statuses for MCP / Supabase / Hosted Irys AI, real metrics (`—` when unavailable), security boundary notes, sync trigger, and the persisted `AgentExecution` / sync log activity panel.

## Backend API Surface (14 Endpoints)

**Original 11 endpoints (contracts preserved):**
- `GET /api/health`
- `GET /api/integrations/status`
- `POST /api/repos/analyze`
- `GET /api/repos/file`
- `POST /api/explain`
- `POST /api/bugs/scan`
- `GET /api/contributions`
- `POST /api/chat`
- `GET /api/swarm/state`
- `GET /api/irys/status`
- `POST /api/compare`

**Phase G Blackboard endpoints (3 new):**
- `GET /api/blackboard/status?probe_mcp=true|false`
- `GET /api/blackboard/activity?limit=50` (validated `1..200`)
- `POST /api/blackboard/sync` (optional `{ "blackboard_id": "..." }`)

## Dual Local Storage Layout & Legacy Preservation

- **Legacy SHA-cache store:** `backend/data/blackboards/<owner>__<repo>.json` (managed by `SwarmBlackboard` for `(path, sha)` explanation/bug caching and existing `/api/swarm/state` responses). Existing files are preserved untouched; `LocalBlackboardAdapter` exposes them read-only (`adapter: "local_legacy_readonly"`).
- **Unified blackboard store:** `backend/data/unified_blackboards/<bb_id>/state.json` (plus `snapshots/` and `_sync/` holding `sync_queue.json`, `sync_meta.json`, and `activity_log.json`). Both runtime directories are gitignored.

## Data Flow & Failure Handling

1. Request enters `CORSMiddleware` → `SecurityMiddleware` → FastAPI route handler.
2. GitHub fetches run via `GitHubClient` (URL/path-traversal validated; tree capped at 2,500 items; file display capped at 120,000 chars; bug scans capped at 8 files).
3. The route constructs an `AgentBlackboardBridge` pointing to the local unified store (never mutating legacy files or external blackboards like `ff5a35c2` directly).
4. The agent reads prior Blackboard context, runs deterministic/LLM analysis, stores legacy SHA cache on `SwarmBlackboard`, persists structured findings locally first via `SyncManager`, and records an `AgentExecution`.
5. If a remote MCP server is offline or `pending_remote_transport`, findings remain safely saved locally and queued in `sync_queue.json`.
6. When Supabase is configured, `SwarmBlackboard.sync_to_supabase()` guards against stale overwrites, retries transient failures, and records redacted errors instead of silently failing.
