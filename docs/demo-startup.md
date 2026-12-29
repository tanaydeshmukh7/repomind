# RepoMind Local Demo Startup Guide (Windows PowerShell)

This guide ensures the **correct** backend process, port, frontend proxy, and **isolated** Blackboard MCP directory are used for local demos without touching existing user data or blackboard `ff5a35c2`.

## 1. Check for Stale Processes Before Starting

Never run two backends on the same port. Check listeners read-only first:

```powershell
Get-NetTCPConnection -LocalPort 8000,5173 -State Listen -ErrorAction SilentlyContinue |
  ForEach-Object {
    $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue
    [PSCustomObject]@{ Port=$_.LocalPort; Address=$_.LocalAddress; PID=$_.OwningProcess; Process=$p.ProcessName }
  } | Format-Table -AutoSize
```

Verify whether an existing listener on port `8000` is the **current** backend (Phase G+):

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod "http://127.0.0.1:8000/api/blackboard/status?probe_mcp=false"
```

- If `/api/blackboard/status` returns **`404 Not Found`**, a **stale pre-Phase-G backend** is occupying port `8000`.
- Stop a stale process explicitly (only after confirming its PID is your old RepoMind server):

```powershell
Stop-Process -Id <PID>
```

## 2. Configure Isolated Local Demo Environment

To avoid touching unrelated blackboards (such as `ff5a35c2` or legacy runtime files), point `BLACKBOARD_MCP_PROJECT_DIR` and `UNIFIED_BLACKBOARD_DIR` at a dedicated demo folder:

```powershell
$demoDir = "$env:TEMP\repomind-demo"
New-Item -ItemType Directory -Force -Path $demoDir | Out-Null
```

## 3. Start the Backend (Terminal 1)

```powershell
cd "c:\Users\tanay\OneDrive\Desktop\repo mind\backend"
$env:APP_ENV = "development"
$env:REPO_MIND_MODE = "local"
$env:ALLOWED_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"
$env:BLACKBOARD_MCP_ENABLED = "true"
$env:BLACKBOARD_MCP_COMMAND = "npx"
$env:BLACKBOARD_MCP_ARGS = "--yes @iqidis/blackboard-mcp"
$env:BLACKBOARD_MCP_PROJECT_DIR = "$env:TEMP\repomind-demo\mcp"
$env:UNIFIED_BLACKBOARD_DIR = "$env:TEMP\repomind-demo\unified"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

> **Windows tip:** On Windows, `config.py` parses `BLACKBOARD_MCP_ARGS` with `shlex.split(raw, posix=False)` so Windows backslashes are preserved if you pass a direct path to `node` + `dist\index.js`.

Confirm the backend is up:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod "http://127.0.0.1:8000/api/blackboard/status?probe_mcp=true"
```

Expected: `blackboard_mcp.status = "connected"`, `tool_count = 14`, `deployment_status = "ready_local"`.

## 4. Start the Frontend (Terminal 2)

```powershell
cd "c:\Users\tanay\OneDrive\Desktop\repo mind\frontend"
# Vite proxies /api/* to http://localhost:8000 automatically.
# Only set VITE_API_BASE_URL if your backend runs on a different port or host.
Remove-Item Env:VITE_API_BASE_URL -ErrorAction SilentlyContinue
npm run dev -- --host 127.0.0.1 --port 5173
```

Open **http://127.0.0.1:5173**.

## 5. Stop Cleanly

Press **`Ctrl + C`** in both PowerShell terminals (Backend and Frontend).

Confirm both ports are released:

```powershell
Get-NetTCPConnection -LocalPort 8000,5173 -State Listen -ErrorAction SilentlyContinue
```

## 6. Running an Alternate Isolated Port (Optional)

If port `8000` must stay untouched:

- Backend: set `$env:ALLOWED_ORIGINS = "http://127.0.0.1:5174"` and `--port 8010`.
- Frontend: set `$env:VITE_API_BASE_URL = "http://127.0.0.1:8010"` and `--port 5174`.

## Safety Notes

- Never set `API_AUTH_TOKEN`, `SUPABASE_SERVICE_ROLE_KEY`, or `GITHUB_TOKEN` inside `frontend/.env` or any `VITE_*` variable.
- Never point `BLACKBOARD_MCP_PROJECT_DIR` at the folder storing `ff5a35c2` during testing.
- Production/deployed mode (`APP_ENV=production` or `REPO_MIND_MODE=deployed`) fails closed without `API_AUTH_TOKEN` and honestly reports `pending_remote_transport` for Blackboard MCP without a verified remote transport URL.
