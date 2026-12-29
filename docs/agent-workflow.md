# RepoMind Agent Workflow

RepoMind coordinates five specialized Python agents (`backend/app/agents/swarm.py`) backed by the legacy SHA-keyed `SwarmBlackboard` cache (`backend/app/agents/blackboard.py`) and an optional `AgentBlackboardBridge` (`backend/app/blackboard/agent_bridge.py`) connected to the unified Blackboard adapters and `SyncManager`.

## The Five Agents

| Agent | Route | Responsibility | Persisted Artifacts |
|-------|-------|----------------|---------------------|
| `RepositoryResearchAgent` | `POST /api/repos/analyze` | Computes stats, architecture layers/edges, and research brief | Registers README + metadata docs, architecture `observation` (`verified_static`, `0.90`), brief `analysis` (`ai_suggestion` `0.72` / `heuristic_suggestion` `0.55`), and missing-README `gap` (`0.95`) if absent |
| `CodeAnalysisAgent` | `POST /api/explain` | Explains file or symbol at `beginner`/`advanced` depth with `(path, sha, level, symbol)` cache | `analysis` entry with `source_file`, `source_sha`, dependencies, calibrated confidence (`0.72` AI / `0.60` heuristic); logs `status="cached"` on cache hit |
| `BugDetectionAgent` | `POST /api/bugs/scan` | Runs deterministic Python AST & cross-language static checks + optional LLM review (max 3 findings/file, line-clamped) | Per-finding entry (`observation` for `verified_static` `0.95`; `analysis` for `ai_suggestion` `0.65` / `heuristic_suggestion` `0.55`), plus `high`-priority `convergence_gap` signal when high-severity findings occur |
| `ContributionRecommendationAgent` | `GET /api/contributions` | Pairs real GitHub open issues (excluding PRs) with tailored ideas & 3-step roadmap (strips hallucinated file paths) | `strategy` entries for recommendations (`target_files`, rationale) + `observation` entries for up to 5 real GitHub issues with `html_url` |
| `ResponseSynthesisAgent` | `POST /api/chat` | Answers repository questions grounded in up to 4 fetched GitHub files + blackboard synthesis packet (strips hallucinated citations) | Retrieves prior confirmed facts vs suggestions vs disputed entries vs open signals; persists synthesis `analysis` entry |

## Agent Execution Lifecycle

1. **Context Retrieval:** Each agent calls `unified_bridge.read_context()` (or `read_synthesis()` for `ResponseSynthesisAgent`) before executing. If the blackboard is unavailable, it logs a warning and proceeds safely without breaking the API response.
2. **Cache Check (where applicable):** `CodeAnalysisAgent` and `BugDetectionAgent` check `SwarmBlackboard` keyed by Git blob `(path, sha)` to avoid re-analyzing unchanged files.
3. **Analysis & Grounding:** Deterministic AST/regex checks run first; optional LLM outputs are validated against strict Pydantic schemas (`ExplainLLMOutput`, `BugScanLLMOutput`, `ChatLLMOutput`, `ContributionLLMOutput`) with hallucinated file paths and out-of-range line numbers stripped/clamped.
4. **Provenance-Tagged Persistence:** Findings are written as `EntryInput` objects carrying `verification_status` (`verified_static`, `ai_suggestion`, `heuristic_suggestion`), `confidence`, `source` (`document`, `section`, `evidence`, `source_file`, `source_sha`, `line_range`), `external_id`, `tags`, and timestamps.
5. **Audit Logging:** `AgentBlackboardBridge.record_execution()` persists an `AgentExecution` record to `ActivityStore` (`activity_log.json`) containing agent name, `repo_key`, `blackboard_id`, `operation`, `status` (`completed`/`cached`/`failed`/`skipped`), `findings_count`, `persisted`, `sync_status`, `provider`, `duration_ms`, and redacted error (if any).

## Safe Synchronization & Conflict Resolution (`SyncManager`)

Because `@iqidis/blackboard-mcp@0.2.4` does **not** deduplicate entries server-side, `SyncManager` (`backend/app/blackboard/sync_manager.py`) enforces:

1. **Local-first write:** Entries, documents, and signals are committed atomically to `LocalBlackboardAdapter` first so no data is lost if the remote server is offline.
2. **Content-hash deduplication:** `EntryInput.content_fingerprint()` hashes `(type, normalized content, doc, file, sha)` — intentionally *not* `external_id` — so exact duplicates are skipped before calling `remote.add_entries()`.
3. **Conflict detection:** `entry_logical_key()` groups entries by `external_id` or `(source_file/document, type, label)`. When two entries share a logical key with *different* content hashes:
   - If remote timestamp `>=` local timestamp → `SyncConflict(resolution="kept_remote")` (remote is never overwritten).
   - If local timestamp `>` remote timestamp → `SyncConflict(resolution="pending_review")` (held for explicit review instead of blind overwrite).
4. **Bounded retries & persistent queue:** Transient `BlackboardError(retryable=True)` errors retry with exponential backoff; persistent failures are appended to `sync_queue.json` and survive restarts.
5. **Partial failure & recovery:** `flush_pending()` drains queued items independently — succeeding operations are removed while failing operations remain queued with incremented `attempts` and redacted `last_error`.
6. **Honest `pending_remote_transport` handling:** In deployed mode without a remote transport URL, operations queue safely locally with status `pending_remote_transport`.

## Example End-to-End Walkthrough

1. User enters `https://github.com/fastapi/fastapi` on `/` → `POST /api/repos/analyze`.
2. `RepositoryResearchAgent` registers README + metadata docs, records architecture observation (`verified_static`) and brief (`heuristic_suggestion` or `ai_suggestion`), and logs `AgentExecution`.
3. User opens `/explain` on a Python file → `CodeAnalysisAgent` reads prior context, explains symbols/imports, caches by Git SHA, and persists the entry. Re-running returns `cached=true` and logs `status="cached"`.
4. User runs `/bugs` on up to 8 files → `BugDetectionAgent` flags `eval()` / bare `except:` as `verified_static` (`0.95`) and opens a `high` `convergence_gap` signal for high-severity findings.
5. User opens `/contributions` → `ContributionRecommendationAgent` pulls live GitHub open issues and stores real issue URLs plus onboarding ideas.
6. User asks a question on `/chat` → `ResponseSynthesisAgent` calls `synthesis()` to separate **confirmed facts**, **suggestions**, **disputed entries**, and **open signals**, cites only fetched files, and persists the synthesis.
7. User inspects `/settings` → `BlackboardStatusPanel` displays real adapter statuses, counts, `AgentExecution` records, and sync logs.

All five agents also run cleanly with `unified_bridge=None` (no Blackboard connection required).
