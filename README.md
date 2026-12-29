# RepoMind

**Understand any codebase. Contribute with confidence.**

RepoMind is a full-stack GitHub repository intelligence platform built for developers to explore unfamiliar repositories, map software architecture, explain code at beginner or advanced depth, run bug/quality analysis, discover real open-source contribution opportunities, and ask grounded questions about live repository files.

---

## Tech Stack

- **Frontend:** React 19, Vite 6, TypeScript, Tailwind CSS v4, Lucide React, React Router, `react-markdown` + `remark-gfm`
- **Backend:** Python, FastAPI, Uvicorn, Pydantic v2, HTTPX
- **Repository Data:** GitHub REST API (public repositories, trees, files, README, languages, open issues)
- **AI Adapter:** Interchangeable provider layer (`local`, `openai_compatible`, `gemini`, `irys`)
- **Multi-Agent State:** Persistent typed blackboard modeled on open-source [Irys Stateful Swarms](https://github.com/dl1683/irys-stateful-swarms) (+ optional Supabase sync)
- **Deployment:** Vercel (`frontend/vercel.json`) + Render (`backend/render.yaml`)

---

## Features & Pages

1. **Landing Page (`/`)** — Validate and launch any public GitHub URL (`https://github.com/owner/repo` or `owner/repo`) with one-click live examples.
2. **Repository Overview (`/dashboard`)** — Metadata KPIs, language breakdown, research brief, interactive architecture layer map, live README viewer, and Swarm Blackboard log.
3. **File Explorer (`/explorer`)** — Filterable hierarchical repository tree, line-numbered source viewer, detected symbols bar, and quick actions to Explain or Scan Bugs.
4. **AI Code Explainer (`/explain`)** — File or specific symbol explanation in `beginner` or `advanced` mode with imports, execution flow, tips, and SHA-based blackboard caching.
5. **Bug Detection (`/bugs`)** — Scan up to 8 source files with deterministic Python AST & cross-language static checks clearly separated (`verified_static`) from AI/heuristic suggestions (`ai_suggestion` / `heuristic_suggestion`).
6. **Contribution Opportunities (`/contributions`)** — Live GitHub open issues with beginner-friendly filter, direct GitHub links, structural improvement ideas, and a 3-step PR roadmap.
7. **AI Repository Chat (`/chat`)** — Context-aware Q&A grounded in fetched GitHub files with clickable source references, inline code excerpts, and agent swarm execution trace.
8. **Settings & Irys Status (`/settings`)** — Live integration health check, interchangeable AI provider summary, honest Irys integration status, and live Blackboard packet JSON inspector.

---

## Project Structure

```text
repo mind/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI routes & CORS
│   │   ├── config.py            # Environment settings
│   │   ├── github.py            # Async GitHub REST API client + TTL cache
│   │   ├── analyzer.py          # Stats, architecture graph, AST/symbols, static bug checks
│   │   ├── ai.py                # Interchangeable AI provider adapter
│   │   ├── agents/
│   │   │   ├── blackboard.py    # Persistent typed Swarm Blackboard (SHA cache + Supabase sync)
│   │   │   └── swarm.py         # 5 specialized agents
│   │   └── schemas/
│   │       └── models.py        # Pydantic schemas
│   ├── tests/test_api.py        # Backend unit & API tests
│   ├── requirements.txt
│   ├── render.yaml
│   ├── supabase_schema.sql
│   └── .env.example
└── frontend/
    ├── src/
    │   ├── components/          # UI primitives & ArchitectureGraph
    │   ├── layouts/             # Responsive DashboardLayout
    │   ├── pages/               # All 8 application pages
    │   ├── hooks/               # RepoContext global state
    │   ├── services/api.ts      # Typed FastAPI client
    │   └── types/index.ts
    ├── vercel.json
    ├── vite.config.ts
    └── .env.example
```

---

## Honest Status of Irys AI & Stateful Swarms

- **Implemented & Active:** A persistent, typed, provenance-tracked **Stateful Swarm Blackboard** (`backend/app/agents/blackboard.py`) modeled after the open-source MIT-licensed [`dl1683/irys-stateful-swarms`](https://github.com/dl1683/irys-stateful-swarms) architecture. The 5 agents (`RepositoryResearchAgent`, `CodeAnalysisAgent`, `BugDetectionAgent`, `ContributionRecommendationAgent`, `ResponseSynthesisAgent`) share structured records (`observation`, `analysis`, `finding`, `recommendation`, `synthesis`) and cache per-file analyses by Git blob SHA so unchanged files are never re-analyzed.
- **Not Yet Connected:** The hosted **Irys AI API** ([irys.ai/irys-api](https://www.irys.ai/irys-api)) requires approved developer access and credentials. RepoMind **does not invent or mock any Irys REST endpoints**. Once official credentials and endpoint specifications are available, wire them inside `IrysAdapter` in `backend/app/ai.py` and set `AI_PROVIDER=irys`, `IRYS_API_KEY`, and `IRYS_API_BASE_URL` in `backend/.env`.

---

## Local Setup

### 1. Backend (FastAPI)

```powershell
cd backend
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Optional: add GITHUB_TOKEN (raises rate limit from 60 to 5000 req/hr)
# Optional: set AI_PROVIDER=openai_compatible + AI_API_KEY, or AI_PROVIDER=gemini + GEMINI_API_KEY
python -m uvicorn app.main:app --reload --port 8000
```

Run backend tests:
```powershell
cd backend
python -m pytest -v
```

### 2. Frontend (React + Vite)

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api/*` directly to `http://localhost:8000`.

---

## Optional Supabase Setup

1. Create a Supabase project.
2. Run `backend/supabase_schema.sql` in the Supabase SQL Editor.
3. Add `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` to `backend/.env` (never in frontend env vars).
4. RepoMind will automatically sync Swarm Blackboard updates to `public.swarm_blackboards`.

---

## Deployment

### Backend → Render
- Deploy `backend/` using `backend/render.yaml`.
- Set `ALLOWED_ORIGINS` to your deployed Vercel URL (e.g. `https://repomind.vercel.app`).
- Optionally set `GITHUB_TOKEN`, `AI_PROVIDER`, `AI_API_KEY` / `GEMINI_API_KEY`, and Supabase secrets.

### Frontend → Vercel
- Set root directory to `frontend`.
- Framework preset: **Vite** (`npm run build`, output `dist`).
- Set environment variable `VITE_API_BASE_URL` to your Render backend URL (e.g. `https://repomind-api.onrender.com`).
- `frontend/vercel.json` handles SPA route rewrites automatically.
