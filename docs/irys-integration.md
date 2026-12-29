# Irys Stateful Swarms & Blackboard MCP Integration

This document covers the actual **Blackboard MCP** integration in RepoMind and distinguishes it clearly from **hosted Irys AI inference**.

## Two Separate Irys Integrations

| Integration | Package / Module | Status |
|-------------|------------------|--------|
| **Blackboard MCP** (persistent structured reasoning) | `@iqidis/blackboard-mcp@0.2.4` via `backend/app/blackboard/irys_mcp_adapter.py` | **Implemented & verified locally** (stdio JSON-RPC 2.0); `pending_remote_transport` in deployed mode |
| **Hosted Irys AI Inference** (LLM completions API) | `DedicatedIrysAdapter` in `backend/app/irys_adapter.py` | **Pending** official API docs, endpoint paths, auth scheme, and approved credentials |

RepoMind does **not** invent Irys REST endpoints, SDK methods, model names, or mock responses.

## Verified `@iqidis/blackboard-mcp@0.2.4` Transport Details

Inspection of the installed package (`dist/index.js`, `dist/store.js`, `README.md`) confirmed:

- **Transport:** `StdioServerTransport` **only** (no built-in HTTP, SSE, or Streamable HTTP transport).
- **Framing:** Newline-delimited UTF-8 JSON-RPC 2.0 messages over stdin/stdout.
- **Supported env vars:**
  - `BLACKBOARD_MCP_OUTPUT=json` — requests JSON-formatted tool result payloads (does **not** change transport framing).
  - `CLAUDE_PROJECT_DIR` — overrides the parent directory for `.blackboard/` (defaults to `process.cwd()`).
- **Storage:** Atomic local JSON files in `.blackboard/<id>/state.json` (plus `snapshots/` and `exports/`). No remote database, auth, or multi-tenancy built in.

## JSON-RPC Lifecycle (`StdioMcpTransport`)

`StdioMcpTransport` (`backend/app/blackboard/irys_mcp_adapter.py`) uses Python stdlib `asyncio.create_subprocess_exec`:

1. Resolves executable via `shutil.which(command)` (handles `npx` / `npx.cmd` on Windows).
2. Starts subprocess with `BLACKBOARD_MCP_OUTPUT=json` and optional `CLAUDE_PROJECT_DIR`.
3. Launches a concurrent stderr drain task (keeping last 50 scrubbed lines for diagnostics).
4. Sends `initialize` (`protocolVersion: "2024-11-05"`) and waits for matching JSON-RPC `id`.
5. Sends `notifications/initialized`.
6. Invokes `tools/list` (discovers all 14 tools) and `tools/call`.
7. Parses `content[0].text` as JSON and checks both `isError` and single-key `{"error": ...}` payloads (which `@iqidis/blackboard-mcp` emits on errors).
8. Enforces request timeout (`BLACKBOARD_TIMEOUT_SECONDS`) and bounded exponential backoff retries on transient failures.
9. Gracefully closes stdin, terminates, and kills on timeout during `close()`.

## Available Blackboard MCP Tools (14)

- **Core workflow:** `bb_create`, `bb_add_document`, `bb_add_entries`, `bb_add_signal`, `bb_iterate`
- **Inspection:** `bb_list`, `bb_get_state`, `bb_search`, `bb_mark_read`
- **Synthesis & gates:** `bb_convergence`, `bb_synthesis`
- **Persistence & export:** `bb_snapshot`, `bb_diagram`, `bb_export`

The unified Python `BlackboardAdapter` implements 13 operations matching the core, inspection, synthesis, snapshot, and iterate workflows (`bb_diagram` and `bb_export` are used directly from MCP clients).

## Data Semantics Preserved

- **Entry types:** `observation`, `analysis`, `calculation`, `strategy`, `gap`
- **Statuses:** `active`, `disputed`, `superseded`
- **Confidence:** float in `[0.0, 1.0]`
- **Provenance:** `EvidenceReference` (`document`, `section`, `evidence`, `source_file`, `source_sha`, `line_range`)
- **Edges:** `supports_entries`, `contradicts_entries`, `supersedes_entries`, `opens_questions`, `addresses_signals`
- **Signals:** `question`, `convergence_gap`, `contradiction_resolution`, `source_gap` (`low` | `medium` | `high` | `critical`)
- **Document coverage:** `unread` | `partially_read` | `fully_read`
- **Important nuance:** `@iqidis/blackboard-mcp@0.2.4` deduplicates open **signals** server-side, but does **not** deduplicate **entries**. RepoMind's `SyncManager` therefore enforces client-side content-hash deduplication before calling `bb_add_entries`.

## Local Setup & Troubleshooting

```powershell
# Verify Node.js >= 18 is installed
node --version

# Run isolated automated MCP tests (never touches blackboard ff5a35c2)
cd backend
python -m pytest -v -p no:cacheprovider tests/test_blackboard_adapters.py
```

Common issues:
- **`command_not_found`:** Ensure Node.js `>=18` and `npx` (or `node`) are on `PATH`, or configure `BLACKBOARD_MCP_COMMAND`.
- **First-run timeout:** `npx --yes @iqidis/blackboard-mcp` may take several seconds to download on a fresh machine; raise `BLACKBOARD_TIMEOUT_SECONDS` if needed.
- **Empty metrics on `/api/blackboard/status`:** When `BLACKBOARD_DEFAULT_ID` is unset and no sync has run yet, `metrics.persisted_entries`, `open_signals`, and `disputed_entries` intentionally return `null` rather than fake zeros.
- **Deployed mode shows `pending_remote_transport`:** Expected until a verified remote MCP transport URL or Node.js sidecar + persistent disk is deployed.

## Existing Project Blackboard Safety

The existing Antigravity project blackboard `ff5a35c2` (22 entries `e1`–`e22`, 5 documents `doc_1`–`doc_5`, 21/21 sections read, 7 open signals `s1`–`s7`) is **never** targeted or modified by automated tests. All integration tests run inside isolated `tmp_path` directories via `CLAUDE_PROJECT_DIR`.
