from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.blackboard.agent_bridge import ActivityStore, AgentBlackboardBridge
from app.blackboard.base import BlackboardError
from app.blackboard.irys_mcp_adapter import IrysMcpAdapter
from app.blackboard.local_adapter import LocalBlackboardAdapter
from app.blackboard.models import utc_now_iso
from app.blackboard.registry import BlackboardRegistry
from app.blackboard.supabase_store import SupabaseStore
from app.blackboard.sync_manager import SyncManager
from app.config import get_settings
from app.irys_adapter import DedicatedIrysAdapter, scrub_sensitive
from app.irys_swarms_runtime import get_irys_swarms_runtime

logger = logging.getLogger(__name__)

_PATH_LIKE_RE = re.compile(r"(?:[A-Za-z]:\\[^\s\"']+|/(?:Users|home|tmp|var|opt|app)/[^\s\"']+)")


def sanitize_public_text(text: Optional[str]) -> Optional[str]:
    """Strip credentials and local filesystem paths before returning errors/logs to clients."""
    if not text:
        return None
    settings = get_settings()
    cleaned = scrub_sensitive(
        text,
        settings.api_auth_token,
        settings.supabase_service_role_key,
        settings.irys_api_key,
        settings.github_token,
    )
    return _PATH_LIKE_RE.sub("[path]", cleaned)


def _safe_blackboard_id(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    clean = raw.strip()
    if not clean or not re.match(r"^[A-Za-z0-9._\-]+$", clean) or ".." in clean:
        return None
    return clean


class BlackboardService:
    """
    Runtime service wiring RepoMind's three explicitly separated integrations:
      1. Blackboard MCP (@iqidis/blackboard-mcp stdio or honest pending_remote_transport)
      2. Supabase persistence (optional cloud backing store)
      3. Hosted Irys AI inference (DedicatedIrysAdapter — separate pending API)
    """

    def __init__(self) -> None:
        settings = get_settings()
        unified_dir = settings.unified_blackboard_path
        self.local = LocalBlackboardAdapter(
            store_dir=unified_dir,
            legacy_dir=settings.blackboard_path,
        )
        self.mcp: Optional[IrysMcpAdapter] = (
            IrysMcpAdapter(
                mode=settings.repo_mind_mode,
                command=settings.blackboard_mcp_command,
                args=settings.parsed_mcp_args,
                project_dir=settings.mcp_project_dir_path,
                remote_transport_url=settings.blackboard_remote_transport_url or None,
                timeout_seconds=settings.blackboard_timeout_seconds,
                max_retries=settings.max_sync_retries,
            )
            if settings.blackboard_mcp_enabled
            else None
        )
        self.registry = BlackboardRegistry(
            mode=settings.repo_mind_mode,
            local_adapter=self.local,
            mcp_adapter=self.mcp,
            mcp_enabled=settings.blackboard_mcp_enabled,
            active_blackboard_id=settings.blackboard_default_id.strip() or None,
        )
        self.sync_manager = SyncManager(
            local=self.local,
            remote=self.mcp,
            state_dir=unified_dir / "_sync",
            mode=settings.repo_mind_mode,
            max_retries=settings.max_sync_retries,
        )
        self.activity_store = ActivityStore(unified_dir / "_sync" / "activity_log.json")
        self.supabase_store = SupabaseStore(max_retries=settings.max_sync_retries)

    async def build_bridge(
        self,
        repo_key: str,
        *,
        blackboard_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> AgentBlackboardBridge:
        """
        Resolve and initialize a safe, isolated local unified blackboard ID plus verified
        remote MCP board mapping BEFORE any agent attempts to read or sync findings.
        """
        settings = get_settings()
        norm_repo = repo_key.strip().lower()
        safe_key = norm_repo.replace("/", "__").replace("..", "")
        bb_id = _safe_blackboard_id(blackboard_id) or f"repo-{safe_key}"
        try:
            existing = await self.local.get_state(bb_id, max_entries=1)
            if existing.adapter == "local_legacy_readonly":
                # Keep legacy JSON strictly untouched; use separate unified ID
                bb_id = f"unified-{safe_key}"
                await self._ensure_local_bb(bb_id, f"RepoMind analysis: {norm_repo}", repo_key=norm_repo)
        except BlackboardError:
            await self._ensure_local_bb(bb_id, f"RepoMind analysis: {norm_repo}", repo_key=norm_repo)

        remote_id = (
            _safe_blackboard_id(settings.blackboard_default_id)
            or self.sync_manager.active_blackboard_id
            or self.sync_manager.repo_blackboard_map.get(norm_repo)
        )
        if self.mcp is not None:
            ensured = await self.sync_manager.ensure_remote_blackboard(
                remote_id,
                repo_key=norm_repo,
                session_id=session_id,
                task_hint="RepoMind — Local Repository Intelligence Blackboard",
            )
            if ensured:
                remote_id = ensured
                self.registry.active_blackboard_id = ensured
        logger.info(
            "blackboard_bridge_ready repo=%s session=%s bb_local=%s bb_remote=%s",
            norm_repo,
            session_id or "-",
            bb_id,
            remote_id or "none",
        )
        return AgentBlackboardBridge(
            blackboard_id=bb_id,
            adapter=self.local,
            sync_manager=self.sync_manager,
            remote_blackboard_id=remote_id,
            activity_store=self.activity_store,
            repo_key=norm_repo,
            session_id=session_id,
        )

    async def _ensure_local_bb(self, bb_id: str, task: str, *, repo_key: Optional[str] = None) -> None:
        # Ensure deterministic ID without mutating legacy store (thread-safe per board)
        with self.local._board_lock(bb_id):
            if not self.local._state_path(bb_id).exists():
                now = utc_now_iso()
                raw = {
                    "id": bb_id,
                    "task": task,
                    "iteration": 0,
                    "entries": [],
                    "signals": [],
                    "documents": [],
                    "metadata": {"source": "repomind_runtime", "repo_key": repo_key or ""},
                    "created_at": now,
                    "updated_at": now,
                }
                self.local._save_raw(raw)

    async def get_status(self, *, probe_mcp: bool = True) -> Dict[str, Any]:
        settings = get_settings()
        local_health = await self.local.health()
        mcp_health = None
        if self.mcp is not None:
            if settings.repo_mind_mode == "deployed" and not settings.blackboard_remote_transport_url.strip():
                mcp_health = await self.mcp.health()
            elif probe_mcp:
                mcp_health = await self.mcp.health()

        # Hosted Irys AI inference (explicitly separate from self-hosted Irys Stateful Swarms & Blackboard MCP)
        irys_ai = DedicatedIrysAdapter().safe_status_dict()

        # Self-hosted Irys Stateful Swarms open-source Python runtime (separate from Hosted Irys AI)
        irys_runtime_status = await get_irys_swarms_runtime().get_status(probe=probe_mcp, verify_gemini=False)
        latest_exec = self.activity_store.latest_completed()
        irys_runtime_status["last_completed_execution_at"] = (
            (latest_exec.finished_at or latest_exec.started_at) if latest_exec else None
        )
        irys_runtime_status["last_completed_execution_agent"] = latest_exec.agent if latest_exec else None

        # Supabase persistence status (explicitly separate; never claims connected without real verification)
        supabase_status = self.supabase_store.get_status_dict()

        sync_st = self.sync_manager.get_status()
        active_bb_id = (
            _safe_blackboard_id(settings.blackboard_default_id)
            or sync_st.active_blackboard_id
        )

        # Real metrics only when backed by actual state — never fabricated
        persisted_entries: Optional[int] = None
        documents_count: Optional[int] = None
        open_signals: Optional[int] = None
        disputed_entries: Optional[int] = None
        remote_exists: Optional[bool] = None
        remote_board_status = "unknown"
        recent_errors: List[str] = []

        if settings.repo_mind_mode == "deployed" and not settings.blackboard_remote_transport_url.strip():
            remote_board_status = "pending_remote_transport"

        if mcp_health is not None and mcp_health.connected and self.mcp is not None:
            try:
                listed = await self.mcp.list_blackboards()
                if active_bb_id:
                    remote_exists = any(item.blackboard_id == active_bb_id for item in listed)
                    remote_board_status = "exists" if remote_exists else "missing"
                else:
                    remote_exists = False
                    remote_board_status = "not_initialized"
            except BlackboardError as exc:
                err = sanitize_public_text(exc.message)
                if err:
                    recent_errors.append(err)

        if active_bb_id:
            # Prefer verified remote state when MCP is connected and board exists
            if remote_exists is True and self.mcp is not None:
                try:
                    bb_remote = await self.mcp.get_state(active_bb_id, max_entries=500)
                    persisted_entries = int(bb_remote.summary.get("entries_total", len(bb_remote.entries)))
                    documents_count = int(bb_remote.summary.get("documents_total", len(bb_remote.documents)))
                    open_signals = int(bb_remote.summary.get("signals_open", len(bb_remote.signals)))
                    disputed_entries = int(bb_remote.summary.get("entries_disputed", 0))
                except BlackboardError as exc:
                    err = sanitize_public_text(exc.message)
                    if err:
                        recent_errors.append(err)
            # Fall back to local unified state if remote wasn't probed/available
            if persisted_entries is None:
                try:
                    bb_local = await self.local.get_state(active_bb_id, max_entries=500)
                    if bb_local.adapter != "local_legacy_readonly":
                        persisted_entries = int(bb_local.summary.get("entries_total", len(bb_local.entries)))
                        documents_count = int(bb_local.summary.get("documents_total", len(bb_local.documents)))
                        open_signals = int(bb_local.summary.get("signals_open", len(bb_local.signals)))
                        disputed_entries = int(bb_local.summary.get("entries_disputed", 0))
                except BlackboardError:
                    pass

        if sync_st.last_error:
            err = sanitize_public_text(sync_st.last_error)
            if err and err not in recent_errors:
                recent_errors.append(err)
        if mcp_health and mcp_health.error:
            err = sanitize_public_text(mcp_health.error)
            if err and err not in recent_errors:
                recent_errors.append(err)

        return {
            "mode": settings.repo_mind_mode,
            "active_blackboard_id": active_bb_id,
            "blackboard_mcp": {
                "enabled": settings.blackboard_mcp_enabled,
                "status": mcp_health.status if mcp_health else ("disabled" if not settings.blackboard_mcp_enabled else "not_probed"),
                "connected": bool(mcp_health.connected) if mcp_health else False,
                "transport": mcp_health.transport if mcp_health else "none",
                "deployment_status": mcp_health.deployment_status if mcp_health else "unavailable",
                "tool_count": mcp_health.tool_count if mcp_health else 0,
                "error": sanitize_public_text(mcp_health.error) if (mcp_health and mcp_health.error) else None,
            },
            "local_blackboard": {
                "status": local_health.status,
                "available": local_health.available,
                "transport": local_health.transport,
            },
            "supabase": supabase_status,
            "hosted_irys_ai": {
                "connection_state": irys_ai["connection_state"],
                "connection_state_label": irys_ai["connection_state_label"],
                "api_key_set": irys_ai["api_key_set"],
                "base_url_set": irys_ai["base_url_set"],
                "protocol_verified": irys_ai["protocol_verified"],
                "portal_url": irys_ai["portal_url"],
            },
            "irys_stateful_swarms": irys_runtime_status,
            "sync": {
                "state": sync_st.state,
                "last_sync_at": sync_st.last_sync_at,
                "pending_ops": sync_st.pending_ops,
                "synced_ops": sync_st.synced_ops,
                "failed_ops": sync_st.failed_ops,
                "conflict_count": sync_st.conflict_count,
                "last_error": sanitize_public_text(sync_st.last_error),
            },
            "metrics": {
                "persisted_entries": persisted_entries,
                "documents_count": documents_count,
                "open_signals": open_signals,
                "disputed_entries": disputed_entries,
                "pending_sync_ops": sync_st.pending_ops,
            },
            "remote_board": {
                "configured_id": active_bb_id,
                "exists": remote_exists,
                "status": remote_board_status,
            },
            "recent_errors": recent_errors[:5],
            "security": {
                "auth_required": settings.auth_required,
                "auth_configured": settings.auth_configured,
                "rate_limit_per_min": settings.api_rate_limit_per_min,
                "rate_limit_scope": "process_local_in_memory",
                "multi_tenant_isolated": False,
                "production_ready": False,
            },
        }

    def get_activity(self, *, limit: int = 50) -> Dict[str, Any]:
        safe_limit = min(max(limit, 1), 200)
        executions = [
            {
                **ex.model_dump(),
                "error": sanitize_public_text(ex.error),
            }
            for ex in reversed(self.activity_store.read(limit=safe_limit))
        ]
        sync_st = self.sync_manager.get_status()
        raw_logs = list(sync_st.details.get("recent_logs", []))
        sync_logs = [
            {
                **log,
                "detail": sanitize_public_text(str(log.get("detail", ""))) or "",
            }
            for log in reversed(raw_logs[-safe_limit:])
        ]
        all_executions = self.activity_store.read(limit=self.activity_store.max_entries)
        failed_sync_count = sum(1 for ex in all_executions if ex.sync_status == "failed")
        failed_not_found_count = sum(
            1
            for ex in all_executions
            if ex.sync_status == "failed" and ex.error and "blackboard not found" in ex.error.lower()
        )
        return {
            "executions": executions,
            "sync_logs": sync_logs,
            "total_executions": len(executions),
            "total_sync_logs": len(sync_logs),
            "pending_sync_ops": sync_st.pending_ops,
            "failed_sync_count": failed_sync_count,
            "failed_not_found_count": failed_not_found_count,
        }

    async def resync_and_cleanup_activity(
        self,
        *,
        action: str = "mark_synced",
        blackboard_id: Optional[str] = None,
        clear_stale_logs: bool = True,
    ) -> Dict[str, Any]:
        """
        Flush any pending sync queue ops (auto-initializing or reusing the active remote board)
        and reconcile/clear historical 'Blackboard not found' execution records & sync warnings.
        """
        safe_action = action if action in ("mark_synced", "clear") else "mark_synced"
        target_bb = _safe_blackboard_id(blackboard_id) or self.sync_manager.active_blackboard_id
        if self.mcp is not None:
            ensured = await self.sync_manager.ensure_remote_blackboard(target_bb)
            if ensured:
                target_bb = ensured
                self.registry.active_blackboard_id = ensured

        flush_outcome = await self.sync_manager.flush_pending(retarget_blackboard_id=target_bb)

        reconciled = 0
        cleared_logs = 0
        if flush_outcome.remaining_pending == 0 or safe_action == "clear":
            reconciled = self.activity_store.reconcile_failed_sync(
                action=safe_action,
                only_blackboard_not_found=True,
            )
            if clear_stale_logs:
                cleared_logs = self.sync_manager.clear_resolved_not_found_logs()

        remaining_execs = self.activity_store.read(limit=self.activity_store.max_entries)
        remaining_failed = sum(1 for ex in remaining_execs if ex.sync_status == "failed")
        return {
            "status": flush_outcome.status,
            "action": safe_action,
            "active_blackboard_id": target_bb,
            "synced_entries": flush_outcome.synced_entries,
            "skipped_duplicates": flush_outcome.skipped_duplicates,
            "remaining_pending": flush_outcome.remaining_pending,
            "reconciled_executions": reconciled,
            "cleared_logs": cleared_logs,
            "remaining_failed_executions": remaining_failed,
            "error": sanitize_public_text(flush_outcome.error),
        }

    async def initialize_blackboard(
        self,
        *,
        task: str = "RepoMind — Local Repository Intelligence Blackboard",
        blackboard_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Explicit user-triggered initialization for the configured Blackboard MCP target.
        - Never called automatically during status probes or sync operations.
        - Checks MCP health and required tools (`bb_list`, `bb_create`, `bb_get_state`).
        - Reuses existing board without modifying it if found; creates via `bb_create` only when absent.
        - Verifies created board via `bb_list` + `bb_get_state` before persisting its ID as active.
        """
        settings = get_settings()
        if self.mcp is None:
            return {
                "status": "disabled",
                "blackboard_id": None,
                "verified": False,
                "existed": False,
                "error": "Blackboard MCP adapter is disabled (BLACKBOARD_MCP_ENABLED=false).",
            }
        health = await self.mcp.health()
        if not health.connected:
            return {
                "status": health.deployment_status if health.deployment_status == "pending_remote_transport" else "disconnected",
                "blackboard_id": None,
                "verified": False,
                "existed": False,
                "error": sanitize_public_text(health.error) or "Blackboard MCP is not connected.",
            }
        tools = set(health.details.get("tools") or [])
        required = {"bb_list", "bb_create", "bb_get_state"}
        missing_tools = sorted(required - tools)
        if missing_tools:
            return {
                "status": "failed",
                "blackboard_id": None,
                "verified": False,
                "existed": False,
                "error": f"Required MCP tools missing: {', '.join(missing_tools)}.",
            }

        target_id = _safe_blackboard_id(blackboard_id) or _safe_blackboard_id(settings.blackboard_default_id) or self.sync_manager.active_blackboard_id
        try:
            listed = await self.mcp.list_blackboards()
            if target_id and any(item.blackboard_id == target_id for item in listed):
                state = await self.mcp.get_state(target_id, max_entries=100)
                self.sync_manager.active_blackboard_id = target_id
                self.registry.active_blackboard_id = target_id
                self.sync_manager._persist_state()
                return {
                    "status": "already_exists",
                    "blackboard_id": target_id,
                    "verified": True,
                    "existed": True,
                    "documents_count": int(state.summary.get("documents_total", len(state.documents))),
                    "entries_count": int(state.summary.get("entries_total", len(state.entries))),
                    "signals_count": int(state.summary.get("signals_open", len(state.signals))),
                    "error": None,
                }

            meta_payload = dict(metadata or {})
            meta_payload.setdefault("project", "RepoMind")
            meta_payload.setdefault("mode", settings.repo_mind_mode)
            meta_payload.setdefault("initialized_by", "explicit_user_action")
            created = await self.mcp.create_blackboard(task.strip() or "RepoMind Blackboard", metadata=meta_payload)
            new_id = created.id

            # Verify through BOTH bb_list and bb_get_state before persisting as active target
            listed_after = await self.mcp.list_blackboards()
            state_after = await self.mcp.get_state(new_id, max_entries=100)
            in_list = any(item.blackboard_id == new_id for item in listed_after)
            if not in_list or state_after.id != new_id:
                return {
                    "status": "failed",
                    "blackboard_id": new_id,
                    "verified": False,
                    "existed": False,
                    "error": f"Created board '{new_id}' could not be verified via bb_list/bb_get_state.",
                }

            self.sync_manager.active_blackboard_id = new_id
            self.registry.active_blackboard_id = new_id
            self.sync_manager._log("info", "blackboard_initialized", new_id, f"Initialized and verified MCP blackboard '{new_id}'.")
            self.sync_manager._persist_state()
            return {
                "status": "created",
                "blackboard_id": new_id,
                "verified": True,
                "existed": False,
                "documents_count": int(state_after.summary.get("documents_total", len(state_after.documents))),
                "entries_count": int(state_after.summary.get("entries_total", len(state_after.entries))),
                "signals_count": int(state_after.summary.get("signals_open", len(state_after.signals))),
                "error": None,
            }
        except BlackboardError as exc:
            return {
                "status": "failed",
                "blackboard_id": target_id,
                "verified": False,
                "existed": False,
                "error": sanitize_public_text(exc.message),
            }

    async def trigger_sync(
        self,
        *,
        blackboard_id: Optional[str] = None,
        retarget_to_active: bool = False,
    ) -> Dict[str, Any]:
        retarget_id: Optional[str] = None
        if blackboard_id is not None:
            safe_id = _safe_blackboard_id(blackboard_id)
            if not safe_id:
                raise BlackboardError("Invalid blackboard_id format.", code="invalid_id")
            self.sync_manager.active_blackboard_id = safe_id
            if retarget_to_active:
                retarget_id = safe_id
        elif retarget_to_active and self.sync_manager.active_blackboard_id:
            retarget_id = self.sync_manager.active_blackboard_id
        outcome = await self.sync_manager.flush_pending(retarget_blackboard_id=retarget_id)
        sync_st = self.sync_manager.get_status()
        return {
            "status": outcome.status,
            "synced_entries": outcome.synced_entries,
            "skipped_duplicates": outcome.skipped_duplicates,
            "conflicts": [c.model_dump() for c in outcome.conflicts],
            "failed_ops": outcome.failed_ops,
            "remaining_pending": outcome.remaining_pending,
            "error": sanitize_public_text(outcome.error),
            "sync_status": {
                "state": sync_st.state,
                "last_sync_at": sync_st.last_sync_at,
                "pending_ops": sync_st.pending_ops,
                "synced_ops": sync_st.synced_ops,
                "failed_ops": sync_st.failed_ops,
                "conflict_count": sync_st.conflict_count,
                "last_error": sanitize_public_text(sync_st.last_error),
            },
        }


_service_instance: Optional[BlackboardService] = None


def get_blackboard_service() -> BlackboardService:
    global _service_instance
    if _service_instance is None:
        _service_instance = BlackboardService()
    return _service_instance


def reset_blackboard_service() -> None:
    """Helper for tests to rebuild service cleanly after env changes."""
    global _service_instance
    _service_instance = None
