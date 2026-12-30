from __future__ import annotations

import json
import logging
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

    def append(self, execution: AgentExecution) -> None:
        items = self.read(limit=self.max_entries)
        items.append(execution)
        if len(items) > self.max_entries:
            items = items[-self.max_entries:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([i.model_dump() for i in items], indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def read(self, *, limit: int = 50) -> List[AgentExecution]:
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
    ) -> None:
        self.blackboard_id = blackboard_id
        self.remote_blackboard_id = remote_blackboard_id
        self.adapter = adapter
        self.sync_manager = sync_manager
        self.activity_store = activity_store
        self.executions: List[AgentExecution] = []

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
            return await reader.get_state(self.blackboard_id, max_entries=100)
        except (BlackboardError, OSError) as exc:
            logger.warning("Blackboard context read unavailable (%s): %s", self.blackboard_id, scrub_sensitive(str(exc)))
            return None

    async def read_synthesis(self) -> Optional[SynthesisPacket]:
        reader = self._active_reader()
        if reader is None or not self.blackboard_id:
            return None
        try:
            return await reader.synthesis(self.blackboard_id)
        except BlackboardError as exc:
            logger.warning("Blackboard synthesis unavailable (%s): %s", self.blackboard_id, scrub_sensitive(exc.message))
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
                existing = await self.sync_manager.local.get_state(self.blackboard_id, max_entries=50)
                for doc in existing.documents:
                    if doc.name == name:
                        return doc.id
                doc_id, _ = await self.sync_manager.write_document(
                    self.blackboard_id,
                    name,
                    text,
                    sections=sections,
                    remote_bb_id=self.remote_blackboard_id,
                )
                return doc_id
            except BlackboardError as exc:
                logger.warning("Failed to register document '%s': %s", name, scrub_sensitive(exc.message))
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
                logger.warning("Failed to register document '%s': %s", name, scrub_sensitive(exc.message))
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
                )
                if outcome.status in ("synced", "partial"):
                    return True, "synced", outcome.error
                if outcome.status == "local_only":
                    return True, "local_only", None
                if outcome.status == "pending_remote_transport":
                    return True, "pending", outcome.error
                return True, "failed", outcome.error
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning("SyncManager write_entries failed: %s", err)
                return False, "failed", err
        if self.adapter is not None:
            try:
                await self.adapter.add_entries(self.blackboard_id, entries, worker_id=worker_id)
                return True, "synced" if self.adapter.name != "local" else "local_only", None
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning("Adapter add_entries failed: %s", err)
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
                )
                return outcome.status in ("synced", "local_only", "pending_remote_transport"), outcome.error
            except BlackboardError as exc:
                err = scrub_sensitive(exc.message)
                logger.warning("SyncManager write_signal failed: %s", err)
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
                logger.warning("Adapter add_signal failed: %s", err)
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
        rec = AgentExecution(
            execution_id=f"exec-{uuid.uuid4().hex[:10]}",
            agent=agent,
            repo_key=repo_key,
            blackboard_id=self.blackboard_id,
            operation=operation,
            status=status,  # type: ignore[arg-type]
            findings_count=findings_count,
            persisted=persisted,
            sync_status=sync_status,  # type: ignore[arg-type]
            provider=provider,
            error=scrub_sensitive(error) if error else None,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_ms=round((time.perf_counter() - started_perf) * 1000, 2),
        )
        self.executions.append(rec)
        if self.activity_store is not None:
            try:
                self.activity_store.append(rec)
            except OSError as exc:
                logger.warning("Failed to persist AgentExecution record: %s", exc)
        return rec
