from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.blackboard.base import BlackboardAdapter, BlackboardError
from app.blackboard.models import (
    AgentExecution,
    Blackboard,
    EntryInput,
    SignalPriority,
    SignalType,
    SynthesisPacket,
    utc_now_iso,
)
from app.blackboard.sync_manager import SyncManager
from app.irys_adapter import scrub_sensitive

logger = logging.getLogger(__name__)


class ActivityStore:
    """Lightweight persistent JSON log of AgentExecution records."""

    def __init__(self, path: Path, max_entries: int = 200) -> None:
        self.path = Path(path)
        self.max_entries = max_entries
        self._lock = threading.Lock()

    def append(self, execution: AgentExecution) -> None:
        with self._lock:
            items = self._read_unlocked(limit=self.max_entries)
            items.append(execution)
            self._write_all_unlocked(items)

    def read(self, *, limit: int = 50) -> List[AgentExecution]:
        with self._lock:
            return self._read_unlocked(limit=limit)

    def _read_unlocked(self, *, limit: int = 50) -> List[AgentExecution]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read activity log at %s: %s", self.path, exc)
            return []
        if not isinstance(raw, list):
            return []
        items: List[AgentExecution] = []
        for entry in raw[-max(1, limit):]:
            try:
                items.append(AgentExecution.model_validate(entry))
            except ValueError:
                continue
        return items

    def _write_all(self, items: List[AgentExecution]) -> None:
        with self._lock:
            self._write_all_unlocked(items)

    def _write_all_unlocked(self, items: List[AgentExecution]) -> None:
        if len(items) > self.max_entries:
            items = items[-self.max_entries:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        last_exc: Optional[OSError] = None
        for attempt in range(3):
            try:
                tmp.write_text(json.dumps([i.model_dump() for i in items], indent=2), encoding="utf-8")
                tmp.replace(self.path)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
            except OSError as exc:
                last_exc = exc
                break
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        if last_exc:
            raise last_exc

    def latest_completed(self) -> Optional[AgentExecution]:
        """Return the most recent AgentExecution with status == 'completed'."""
        for ex in reversed(self.read(limit=self.max_entries)):
            if ex.status == "completed":
                return ex
        return None

    def reconcile_failed_sync(
        self,
        *,
        action: str = "mark_synced",
        only_blackboard_not_found: bool = True,
    ) -> int:
        """
        Reconcile or remove historical failed sync execution records.
        action:
          - 'mark_synced': flip resolved failed entries to sync_status='synced', error=None
          - 'clear': remove resolved failed entries from the audit trail
        """
        with self._lock:
            items = self._read_unlocked(limit=self.max_entries)
            if not items:
                return 0

            changed = 0
            kept: List[AgentExecution] = []
            for ex in items:
                is_target = ex.sync_status == "failed"
                if is_target and only_blackboard_not_found:
                    is_target = bool(ex.error and "blackboard not found" in ex.error.lower())
                if not is_target:
                    kept.append(ex)
                    continue
                changed += 1
                if action == "clear":
                    continue
                kept.append(
                    ex.model_copy(
                        update={
                            "persisted": True,
                            "sync_status": "synced",
                            "error": None,
                        }
                    )
                )

            if changed:
                self._write_all_unlocked(kept)
            return changed


class AgentBlackboardBridge:
    """
    Reusable bridge connecting RepoMind's five agents to the unified BlackboardAdapter
    and SyncManager while guaranteeing graceful offline degradation.
    """

    def __init__(
        self,
        *,
        blackboard_id: Optional[str] = None,
        adapter: Optional[BlackboardAdapter] = None,
        sync_manager: Optional[SyncManager] = None,
        remote_blackboard_id: Optional[str] = None,
        activity_store: Optional[ActivityStore] = None,
        repo_key: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        self.blackboard_id = blackboard_id
        self.remote_blackboard_id = remote_blackboard_id
        self.adapter = adapter
        self.sync_manager = sync_manager
        self.activity_store = activity_store
        self.repo_key = repo_key.lower() if repo_key else None
        self.session_id = session_id
        self.executions: List[AgentExecution] = []

    def _entry_belongs_to_repo(self, entry: Any) -> bool:
        """Prevent accidental cross-repository contamination when reading shared state."""
        if not self.repo_key:
            return True
        meta_repo = str((getattr(entry, "metadata", None) or {}).get("repo_key") or "").strip().lower()
        if meta_repo:
            return meta_repo == self.repo_key
        ext_id = str(getattr(entry, "external_id", None) or "").strip().lower()
        if ":" in ext_id and "/" in ext_id.split(":", 1)[0]:
            return ext_id.startswith(f"{self.repo_key}:")
        return True

    def _active_reader(self) -> Optional[BlackboardAdapter]:
        if self.adapter is not None:
            return self.adapter
        if self.sync_manager is not None:
            return self.sync_manager.local
        return None

    async def read_context(self) -> Optional[Blackboard]:
        reader = self._active_reader()
        if reader is None or not self.blackboard_id:
            return None
        try:
            state = await reader.get_state(self.blackboard_id, max_entries=100)
            if self.repo_key:
                filtered = [e for e in state.entries if self._entry_belongs_to_repo(e)]
                if len(filtered) != len(state.entries):
                    state = state.model_copy(update={"entries": filtered})
            return state
        except (BlackboardError, OSError) as exc:
            logger.warning(
                "blackboard_read_unavailable repo=%s session=%s bb=%s error=%s",
                self.repo_key,
                self.session_id,
                self.blackboard_id,
                scrub_sensitive(str(exc)),
            )
            return None

    async def read_synthesis(self) -> Optional[SynthesisPacket]:
        reader = self._active_reader()
        if reader is None or not self.blackboard_id:
            return None
        try:
            packet = await reader.synthesis(self.blackboard_id)
            if self.repo_key:
                packet = packet.model_copy(
                    update={
                        "must_include_entries": [e for e in packet.must_include_entries if self._entry_belongs_to_repo(e)],
                        "disputed_entries": [e for e in packet.disputed_entries if self._entry_belongs_to_repo(e)],
                    }
                )
            return packet
        except BlackboardError as exc:
            logger.warning(
                "blackboard_synthesis_unavailable repo=%s session=%s bb=%s error=%s",
                self.repo_key,
                self.session_id,
                self.blackboard_id,
                scrub_sensitive(exc.message),
            )
            return None

    async def ensure_document(
        self,
        name: str,
        text: str,
        sections: Optional[List[str]] = None,
    ) -> Optional[str]:
        if not self.blackboard_id:
            return None
        if self.sync_manager is not None:
            try:
                try:
                    existing = await self.sync_manager.local.get_state(self.blackboard_id, max_entries=50)
                    for doc in existing.documents:
                        if doc.name == name:
                            return doc.id
                except BlackboardError as read_exc:
                    if read_exc.code != "not_found":
                        raise
                doc_id, _ = await self.sync_manager.write_document(
                    self.blackboard_id,
                    name,
                    text,
                    sections=sections,
                    remote_bb_id=self.remote_blackboard_id,
                    repo_key=self.repo_key,
                    session_id=self.session_id,
                )
                return doc_id
            except BlackboardError as exc:
                logger.warning(
                    "blackboard_doc_failed repo=%s session=%s bb=%s doc=%s error=%s",
                    self.repo_key,
                    self.session_id,
                    self.blackboard_id,
                    name,
                    scrub_sensitive(exc.message),
                )
                return None
        if self.adapter is not None:
            try:
                existing = await self.adapter.get_state(self.blackboard_id, max_entries=50)
                for doc in existing.documents:
                    if doc.name == name:
                        return doc.id
                doc = await self.adapter.add_document(self.blackboard_id, name, text, sections=sections)
                return doc.id
            except BlackboardError as exc:
                logger.warning(
                    "blackboard_doc_failed repo=%s session=%s bb=%s doc=%s error=%s",
                    self.repo_key,
                    self.session_id,
                    self.blackboard_id,
                    name,
                    scrub_sensitive(exc.message),
                )
                return None
        return None

    async def persist_entries(
        self,
        entries: List[EntryInput],
        *,
        worker_id: str,
    ) -> Tuple[bool, str, Optional[str]]:
        """Persist structured entries safely; returns (persisted, sync_status, error)."""
        if not entries or not self.blackboard_id:
            return False, "skipped", None
        if self.sync_manager is not None:
            try:
                outcome = await self.sync_manager.write_entries(
                    self.blackboard_id,
                    entries,
                    worker_id=worker_id,
                    remote_bb_id=self.remote_blackboard_id,
                    repo_key=self.repo_key,
                    session_id=self.session_id,
                )
                # Keep bridge pinned to the resolved/auto-created remote board for subsequent calls
                if self.sync_manager.active_blackboard_id and not self.remote_blackboard_id:
                    self.remote_blackboard_id = self.sync_manager.active_blackboard_id
                if outcome.status in ("synced", "partial"):
                    return True, "synced", outcome.error
                if outcome.status == "local_only":
                    return True, "local_only", None
                if outcome.status == "pending_remote_transport":
                    return True, "pending", outcome.error
                return True, "failed", outcome.error
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning(
                    "blackboard_entries_failed repo=%s session=%s bb=%s worker=%s error=%s",
                    self.repo_key,
                    self.session_id,
                    self.blackboard_id,
                    worker_id,
                    err,
                )
                return False, "failed", err
        if self.adapter is not None:
            try:
                await self.adapter.add_entries(self.blackboard_id, entries, worker_id=worker_id)
                return True, "synced" if self.adapter.name != "local" else "local_only", None
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning(
                    "blackboard_entries_failed repo=%s session=%s bb=%s worker=%s error=%s",
                    self.repo_key,
                    self.session_id,
                    self.blackboard_id,
                    worker_id,
                    err,
                )
                return False, "failed", err
        return False, "skipped", None

    async def persist_signal(
        self,
        signal_type: SignalType,
        content: str,
        *,
        priority: SignalPriority = "medium",
        origin_entry: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        if not self.blackboard_id:
            return False, None
        if self.sync_manager is not None:
            try:
                outcome = await self.sync_manager.write_signal(
                    self.blackboard_id,
                    signal_type,
                    content,
                    priority=priority,
                    origin_entry=origin_entry,
                    remote_bb_id=self.remote_blackboard_id,
                    repo_key=self.repo_key,
                    session_id=self.session_id,
                )
                return outcome.status in ("synced", "local_only", "pending_remote_transport"), outcome.error
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning(
                    "blackboard_signal_failed repo=%s session=%s bb=%s error=%s",
                    self.repo_key,
                    self.session_id,
                    self.blackboard_id,
                    err,
                )
                return False, err
        if self.adapter is not None:
            try:
                await self.adapter.add_signal(
                    self.blackboard_id,
                    signal_type,
                    content,
                    priority=priority,
                    origin_entry=origin_entry,
                )
                return True, None
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning(
                    "blackboard_signal_failed repo=%s session=%s bb=%s error=%s",
                    self.repo_key,
                    self.session_id,
                    self.blackboard_id,
                    err,
                )
                return False, err
        return False, None

    def record_execution(
        self,
        *,
        agent: str,
        repo_key: str,
        operation: str,
        status: str,
        findings_count: int,
        persisted: bool,
        sync_status: str,
        provider: str,
        started_perf: float,
        started_at: str,
        error: Optional[str] = None,
    ) -> AgentExecution:
        clean_err = scrub_sensitive(error) if error else None
        rec = AgentExecution(
            execution_id=f"exec-{uuid.uuid4().hex[:10]}",
            agent=agent,
            repo_key=repo_key,
            session_id=self.session_id,
            blackboard_id=self.blackboard_id,
            operation=operation,
            status=status,  # type: ignore[arg-type]
            findings_count=findings_count,
            persisted=persisted,
            sync_status=sync_status,  # type: ignore[arg-type]
            provider=provider,
            error=clean_err,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_ms=round((time.perf_counter() - started_perf) * 1000, 2),
        )
        self.executions.append(rec)
        logger.info(
            "agent_execution agent=%s repo=%s session=%s bb=%s op=%s status=%s sync=%s findings=%d ms=%.1f%s",
            agent,
            repo_key,
            self.session_id,
            self.blackboard_id,
            operation,
            status,
            sync_status,
            findings_count,
            rec.duration_ms,
            f" error={clean_err}" if clean_err else "",
        )
        if self.activity_store is not None:
            try:
                self.activity_store.append(rec)
            except OSError as exc:
                logger.warning("Failed to persist AgentExecution record: %s", exc)
        return rec
