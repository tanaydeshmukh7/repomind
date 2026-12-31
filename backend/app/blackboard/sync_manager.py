from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from app.blackboard.base import BlackboardAdapter, BlackboardError
from app.blackboard.local_adapter import LocalBlackboardAdapter
from app.blackboard.models import (
    Blackboard,
    Entry,
    EntryInput,
    EvidenceReference,
    OperatingMode,
    SignalPriority,
    SignalType,
    SyncConflict,
    SyncStatus,
    utc_now_iso,
)
from app.irys_adapter import scrub_sensitive

logger = logging.getLogger(__name__)


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def entry_fingerprint(entry: Entry) -> str:
    """
    Compute canonical cross-boundary deduplication fingerprint over fields preserved
    verbatim by @iqidis/blackboard-mcp (`type` and normalized `content`).
    Note: @iqidis/blackboard-mcp strips `source_file`, `source_sha`, `external_id`,
    and `content_hash`, so comparing those fields against remote MCP entries causes
    false verification failures and duplicate replays.
    """
    norm = json.dumps(
        {
            "type": entry.type,
            "content": " ".join(entry.content.strip().lower().split()),
        },
        sort_keys=True,
    )
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def input_portable_fingerprint(item: EntryInput) -> str:
    """Match `entry_fingerprint()` for outbound EntryInput candidates."""
    norm = json.dumps(
        {
            "type": item.type,
            "content": " ".join(item.content.strip().lower().split()),
        },
        sort_keys=True,
    )
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def entry_logical_key(
    *,
    external_id: Optional[str],
    entry_type: str,
    label: Optional[str],
    source: Optional[EvidenceReference],
) -> Optional[str]:
    """
    Identify whether two entries with *different* content represent the same logical claim
    so we can detect stale-vs-new conflicts instead of blindly appending or overwriting.
    """
    if external_id:
        return f"ext:{external_id.strip()}"
    if source and source.source_file and label:
        return f"file:{source.source_file.strip().lower()}|{entry_type}|{label.strip().lower()}"
    if source and source.document and label:
        return f"doc:{source.document.strip().lower()}|{entry_type}|{label.strip().lower()}"
    return None


class SyncQueueItem(BaseModel):
    """Persistent pending synchronization operation."""

    op_id: str = Field(default_factory=lambda: f"op-{uuid.uuid4().hex[:10]}")
    operation: Literal["add_document", "add_entries", "add_signal"]
    blackboard_id: str
    worker_id: str = "agent"
    payload: Dict[str, Any] = Field(default_factory=dict)
    attempts: int = 0
    last_error: Optional[str] = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class SyncLogEntry(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    level: Literal["info", "warning", "error"] = "info"
    event: str
    blackboard_id: Optional[str] = None
    detail: str = ""


class SyncOutcome(BaseModel):
    """Detailed outcome returned after a sync or queue flush attempt."""

    status: Literal["synced", "partial", "local_only", "pending_remote_transport", "failed"]
    synced_entries: int = 0
    skipped_duplicates: int = 0
    conflicts: List[SyncConflict] = Field(default_factory=list)
    failed_ops: int = 0
    remaining_pending: int = 0
    error: Optional[str] = None
    logs: List[SyncLogEntry] = Field(default_factory=list)


class SyncManager:
    """
    Safe, idempotent synchronization coordinator between LocalBlackboardAdapter
    and an optional remote/MCP BlackboardAdapter.

    Guarantees:
    - Writes to local storage first so repository analysis never loses data offline.
    - Client-side entry deduplication (critical because @iqidis/blackboard-mcp does not
      deduplicate entries server-side).
    - Conflict detection using logical keys, content fingerprints, and ISO timestamps:
      never silently overwrites a newer remote finding with stale local data.
    - Bounded exponential backoff retries on transient errors.
    - Persistent pending-operation queue (`sync_queue.json`) surviving backend restarts.
    - Explicit partial-failure reporting and structured sync logs.
    """

    def __init__(
        self,
        local: LocalBlackboardAdapter,
        remote: Optional[BlackboardAdapter] = None,
        *,
        state_dir: Optional[Path] = None,
        mode: OperatingMode = "local",
        max_retries: int = 2,
        backoff_seconds: float = 0.2,
    ) -> None:
        self.local = local
        self.remote = remote
        self.mode: OperatingMode = mode
        self.state_dir = Path(state_dir) if state_dir else local.store_dir
        self.queue_path = self.state_dir / "sync_queue.json"
        self.meta_path = self.state_dir / "sync_meta.json"
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = max(0.01, backoff_seconds)

        self._queue: List[SyncQueueItem] = []
        self._logs: List[SyncLogEntry] = []
        self._conflicts: List[SyncConflict] = []
        self.last_sync_at: Optional[str] = None
        self.last_error: Optional[str] = None
        self.synced_ops: int = 0
        self.failed_ops: int = 0
        self.active_blackboard_id: Optional[str] = None
        self.repo_blackboard_map: Dict[str, str] = {}
        self._file_lock = threading.Lock()
        self._init_locks: Dict[int, asyncio.Lock] = {}
        self._flush_locks: Dict[int, asyncio.Lock] = {}
        self._load_state()

    def _get_loop_lock(self, pool: Dict[int, asyncio.Lock]) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        lock = pool.get(loop_id)
        if lock is None:
            lock = asyncio.Lock()
            pool[loop_id] = lock
        return lock

    def _load_state(self) -> None:
        if self.queue_path.exists():
            try:
                raw_q = json.loads(self.queue_path.read_text(encoding="utf-8"))
                if isinstance(raw_q, list):
                    self._queue = [SyncQueueItem.model_validate(item) for item in raw_q]
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Failed to load sync queue from %s: %s", self.queue_path, exc)
                self._queue = []
        if self.meta_path.exists():
            try:
                meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict):
                    self.last_sync_at = meta.get("last_sync_at")
                    self.last_error = meta.get("last_error")
                    self.synced_ops = int(meta.get("synced_ops") or 0)
                    self.failed_ops = int(meta.get("failed_ops") or 0)
                    self.active_blackboard_id = meta.get("active_blackboard_id")
                    raw_map = meta.get("repo_blackboard_map")
                    if isinstance(raw_map, dict):
                        self.repo_blackboard_map = {
                            str(k).lower(): str(v) for k, v in raw_map.items() if k and v
                        }
                    self._conflicts = [
                        SyncConflict.model_validate(c) for c in (meta.get("conflicts") or [])[-50:]
                    ]
                    self._logs = [
                        SyncLogEntry.model_validate(l) for l in (meta.get("logs") or [])[-100:]
                    ]
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Failed to load sync metadata from %s: %s", self.meta_path, exc)

    @staticmethod
    def _atomic_write_json(target: Path, payload: Any) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        last_exc: Optional[OSError] = None
        for attempt in range(3):
            try:
                tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                tmp.replace(target)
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

    def _persist_state(self) -> None:
        with self._file_lock:
            self._atomic_write_json(self.queue_path, [item.model_dump() for item in self._queue])
            meta = {
                "last_sync_at": self.last_sync_at,
                "last_error": self.last_error,
                "synced_ops": self.synced_ops,
                "failed_ops": self.failed_ops,
                "active_blackboard_id": self.active_blackboard_id,
                "repo_blackboard_map": dict(self.repo_blackboard_map),
                "conflicts": [c.model_dump() for c in self._conflicts[-50:]],
                "logs": [l.model_dump() for l in self._logs[-100:]],
            }
            self._atomic_write_json(self.meta_path, meta)

    def _log(
        self,
        level: Literal["info", "warning", "error"],
        event: str,
        blackboard_id: Optional[str],
        detail: str,
        *,
        repo_key: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> SyncLogEntry:
        clean_detail = scrub_sensitive(detail)
        entry = SyncLogEntry(level=level, event=event, blackboard_id=blackboard_id, detail=clean_detail)
        with self._file_lock:
            self._logs.append(entry)
            if len(self._logs) > 100:
                self._logs = self._logs[-100:]
        getattr(logger, level)(
            "blackboard_sync event=%s bb=%s repo=%s session=%s detail=%s",
            event,
            blackboard_id,
            repo_key or "-",
            session_id or "-",
            clean_detail,
        )
        return entry

    def _enqueue(self, item: SyncQueueItem) -> None:
        # Avoid enqueuing identical pending op payloads twice
        with self._file_lock:
            serialized = json.dumps(item.payload, sort_keys=True)
            for existing in self._queue:
                if (
                    existing.operation == item.operation
                    and existing.blackboard_id == item.blackboard_id
                    and json.dumps(existing.payload, sort_keys=True) == serialized
                ):
                    return
            self._queue.append(item)
        self._persist_state()

    async def _call_with_retry(self, coro_factory):
        last_exc: Optional[BlackboardError] = None
        total_attempts = self.max_retries + 1
        for attempt in range(1, total_attempts + 1):
            try:
                return await coro_factory()
            except BlackboardError as exc:
                last_exc = exc
                if not exc.retryable or attempt >= total_attempts:
                    raise
                await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)))
        if last_exc:
            raise last_exc

    def _filter_entries_for_remote(
        self,
        candidates: List[EntryInput],
        remote_state: Blackboard,
        local_updated_at: Optional[str] = None,
    ) -> Tuple[List[EntryInput], int, List[SyncConflict]]:
        """
        Client-side deduplication and stale-vs-new conflict protection against remote state.
        Returns (entries_to_push, skipped_duplicate_count, detected_conflicts).
        """
        remote_hashes = {entry_fingerprint(e) for e in remote_state.entries}
        remote_by_key: Dict[str, Entry] = {}
        for re_entry in remote_state.entries:
            lkey = entry_logical_key(
                external_id=re_entry.external_id,
                entry_type=re_entry.type,
                label=re_entry.label,
                source=re_entry.source,
            )
            if lkey:
                prev = remote_by_key.get(lkey)
                if prev is None:
                    remote_by_key[lkey] = re_entry
                else:
                    prev_ts = _parse_iso(prev.updated_at or prev.created_at)
                    curr_ts = _parse_iso(re_entry.updated_at or re_entry.created_at)
                    if curr_ts and (prev_ts is None or curr_ts > prev_ts):
                        remote_by_key[lkey] = re_entry

        local_ts = _parse_iso(local_updated_at) or _parse_iso(utc_now_iso())
        to_push: List[EntryInput] = []
        skipped = 0
        conflicts: List[SyncConflict] = []

        for item in candidates:
            fp = input_portable_fingerprint(item)
            if fp in remote_hashes:
                skipped += 1
                continue

            lkey = entry_logical_key(
                external_id=item.external_id,
                entry_type=item.type,
                label=item.label,
                source=item.source,
            )
            if lkey and lkey in remote_by_key:
                remote_entry = remote_by_key[lkey]
                remote_ts = _parse_iso(remote_entry.updated_at or remote_entry.created_at)
                # Explicit item timestamp overrides batch timestamp if supplied
                item_ts = _parse_iso(str(item.metadata.get("updated_at") or item.metadata.get("created_at") or "")) or local_ts
                if remote_ts and item_ts and remote_ts >= item_ts:
                    conflicts.append(
                        SyncConflict(
                            entry_id=remote_entry.id,
                            content_hash=fp,
                            reason=f"Remote entry '{remote_entry.id}' is newer or equal in timestamp for key '{lkey}'; kept remote.",
                            local_updated_at=item_ts.isoformat() if item_ts else None,
                            remote_updated_at=remote_ts.isoformat(),
                            resolution="kept_remote",
                        )
                    )
                    continue
                # Local is strictly newer: still refuse blind overwrite — flag for review
                conflicts.append(
                    SyncConflict(
                        entry_id=remote_entry.id,
                        content_hash=fp,
                        reason=f"Local candidate differs from remote entry '{remote_entry.id}' for key '{lkey}'; held for explicit review.",
                        local_updated_at=item_ts.isoformat() if item_ts else None,
                        remote_updated_at=remote_ts.isoformat() if remote_ts else None,
                        resolution="pending_review",
                    )
                )
                continue

            to_push.append(item)
            remote_hashes.add(fp)

        return to_push, skipped, conflicts

    @staticmethod
    def _is_not_found_error(exc: BlackboardError) -> bool:
        return exc.code == "not_found" or "blackboard not found" in (exc.message or "").lower()

    async def _ensure_local_blackboard(self, local_bb_id: str, *, task_hint: Optional[str] = None) -> None:
        """Guarantee local unified blackboard state exists before any agent write."""
        try:
            await self.local.get_state(local_bb_id, max_entries=1)
        except BlackboardError as exc:
            if not self._is_not_found_error(exc):
                raise
            now = utc_now_iso()
            raw = {
                "id": local_bb_id,
                "task": task_hint or f"RepoMind analysis: {local_bb_id}",
                "iteration": 0,
                "entries": [],
                "signals": [],
                "documents": [],
                "metadata": {"source": "repomind_runtime", "auto_initialized": True},
                "created_at": now,
                "updated_at": now,
            }
            self.local._save_raw(raw)

    async def ensure_remote_blackboard(
        self,
        candidate_bb_id: Optional[str] = None,
        *,
        repo_key: Optional[str] = None,
        session_id: Optional[str] = None,
        task_hint: Optional[str] = None,
    ) -> Optional[str]:
        """
        Idempotently resolve or initialize the remote MCP blackboard before agent sync writes.
        Never raises on unavailable/offline remote; returns None if remote cannot be initialized.
        """
        if self.remote is None:
            return None
        norm_repo = repo_key.strip().lower() if repo_key else None
        async with self._get_loop_lock(self._init_locks):
            # 1. Reuse active_blackboard_id if it already exists on remote
            if self.active_blackboard_id:
                try:
                    await self._call_with_retry(
                        lambda: self.remote.get_state(self.active_blackboard_id, max_entries=1)
                    )
                    if norm_repo and self.repo_blackboard_map.get(norm_repo) != self.active_blackboard_id:
                        self.repo_blackboard_map[norm_repo] = self.active_blackboard_id
                        self._persist_state()
                    return self.active_blackboard_id
                except BlackboardError as exc:
                    if not self._is_not_found_error(exc):
                        return None

            # 2. Check cached per-repository remote board mapping
            if norm_repo and norm_repo in self.repo_blackboard_map:
                mapped_id = self.repo_blackboard_map[norm_repo]
                try:
                    await self._call_with_retry(lambda: self.remote.get_state(mapped_id, max_entries=1))
                    self.active_blackboard_id = mapped_id
                    self._persist_state()
                    return mapped_id
                except BlackboardError as exc:
                    if not self._is_not_found_error(exc):
                        return None
                    self.repo_blackboard_map.pop(norm_repo, None)

            # 3. If caller supplied a candidate ID, check whether it exists remotely
            if candidate_bb_id and candidate_bb_id != self.active_blackboard_id:
                try:
                    await self._call_with_retry(
                        lambda: self.remote.get_state(candidate_bb_id, max_entries=1)
                    )
                    self.active_blackboard_id = candidate_bb_id
                    if norm_repo:
                        self.repo_blackboard_map[norm_repo] = candidate_bb_id
                    self._persist_state()
                    return candidate_bb_id
                except BlackboardError as exc:
                    if not self._is_not_found_error(exc):
                        return None

            # 4. Inspect existing remote boards to reuse an existing RepoMind board instead of duplicating
            try:
                listed = await self._call_with_retry(lambda: self.remote.list_blackboards())
                if candidate_bb_id:
                    for item in listed:
                        if item.blackboard_id == candidate_bb_id:
                            self.active_blackboard_id = item.blackboard_id
                            if norm_repo:
                                self.repo_blackboard_map[norm_repo] = item.blackboard_id
                            self._persist_state()
                            return item.blackboard_id
                for item in listed:
                    if item.task.startswith("RepoMind"):
                        self.active_blackboard_id = item.blackboard_id
                        if norm_repo:
                            self.repo_blackboard_map[norm_repo] = item.blackboard_id
                        self._persist_state()
                        self._log(
                            "info",
                            "blackboard_reused",
                            item.blackboard_id,
                            f"Reused existing remote RepoMind blackboard '{item.blackboard_id}'.",
                            repo_key=norm_repo,
                            session_id=session_id,
                        )
                        return item.blackboard_id
            except BlackboardError:
                return None

            # 5. Auto-create a missing remote blackboard idempotently
            board_task = task_hint or (
                f"RepoMind — {norm_repo}"
                if norm_repo
                else (
                    f"RepoMind — {candidate_bb_id}"
                    if candidate_bb_id
                    else "RepoMind — Local Repository Intelligence Blackboard"
                )
            )
            try:
                created = await self._call_with_retry(
                    lambda: self.remote.create_blackboard(
                        board_task,
                        metadata={
                            "project": "RepoMind",
                            "mode": self.mode,
                            "repo_key": norm_repo or "",
                            "source_id": candidate_bb_id or "",
                            "initialized_by": "auto_sync_ensure",
                        },
                    )
                )
                if created.id:
                    self.active_blackboard_id = created.id
                    if norm_repo:
                        self.repo_blackboard_map[norm_repo] = created.id
                    self._log(
                        "info",
                        "blackboard_auto_initialized",
                        created.id,
                        f"Auto-initialized remote blackboard '{created.id}' (requested '{candidate_bb_id or 'default'}').",
                        repo_key=norm_repo,
                        session_id=session_id,
                    )
                    self._persist_state()
                    return created.id
            except BlackboardError as exc:
                self._log(
                    "warning",
                    "blackboard_auto_init_failed",
                    candidate_bb_id,
                    f"Could not auto-initialize remote blackboard: {exc.message}",
                    repo_key=norm_repo,
                    session_id=session_id,
                )
                return None
            return None

    def clear_resolved_not_found_logs(self) -> int:
        """
        Prune historical 'Blackboard not found' warning/error log entries once sync queue
        is clean and active remote board is healthy.
        """
        before = len(self._logs)
        self._logs = [
            log
            for log in self._logs
            if not (
                log.level in ("warning", "error")
                and "blackboard not found" in (log.detail or "").lower()
            )
        ]
        removed = before - len(self._logs)
        if removed:
            if not self._queue and self.last_error and "blackboard not found" in self.last_error.lower():
                self.last_error = None
            self.failed_ops = max(0, self.failed_ops - removed)
            self._persist_state()
        return removed

    async def write_document(
        self,
        local_bb_id: str,
        name: str,
        text: str,
        *,
        sections: Optional[List[str]] = None,
        remote_bb_id: Optional[str] = None,
        repo_key: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Tuple[str, SyncOutcome]:
        """Write document locally first, then safely register on remote if missing."""
        await self._ensure_local_blackboard(local_bb_id, task_hint=f"RepoMind analysis: {repo_key}" if repo_key else None)
        local_doc = await self.local.add_document(local_bb_id, name, text, sections=sections)
        target_bb = remote_bb_id or self.active_blackboard_id or local_bb_id
        if self.remote is None:
            return local_doc.id, SyncOutcome(status="local_only", remaining_pending=len(self._queue))

        logs: List[SyncLogEntry] = []
        for attempt_init in range(2):
            try:
                state = await self._call_with_retry(lambda: self.remote.get_state(target_bb, max_entries=200))
                if any(d.name == name for d in state.documents):
                    logs.append(self._log("info", "doc_dedup_skip", target_bb, f"Document '{name}' already registered remotely.", repo_key=repo_key, session_id=session_id))
                    return local_doc.id, SyncOutcome(status="synced", skipped_duplicates=1, remaining_pending=len(self._queue), logs=logs)
                await self._call_with_retry(lambda: self.remote.add_document(target_bb, name, text, sections=sections))
                self.synced_ops += 1
                self.last_sync_at = utc_now_iso()
                self.last_error = None
                self.active_blackboard_id = target_bb
                if repo_key:
                    self.repo_blackboard_map[repo_key.lower()] = target_bb
                logs.append(self._log("info", "doc_synced", target_bb, f"Registered document '{name}'.", repo_key=repo_key, session_id=session_id))
                self._persist_state()
                return local_doc.id, SyncOutcome(status="synced", remaining_pending=len(self._queue), logs=logs)
            except BlackboardError as exc:
                if attempt_init == 0 and self._is_not_found_error(exc):
                    resolved = await self.ensure_remote_blackboard(target_bb, repo_key=repo_key, session_id=session_id)
                    if resolved:
                        target_bb = resolved
                        continue
                msg = scrub_sensitive(exc.message)
                self.last_error = msg
                self.failed_ops += 1
                if exc.code == "pending_remote_transport":
                    logs.append(self._log("warning", "doc_pending_remote", target_bb, msg, repo_key=repo_key, session_id=session_id))
                    self._enqueue(SyncQueueItem(operation="add_document", blackboard_id=target_bb, payload={"name": name, "text": text, "sections": sections or []}))
                    return local_doc.id, SyncOutcome(status="pending_remote_transport", error=msg, remaining_pending=len(self._queue), logs=logs)
                self._enqueue(SyncQueueItem(operation="add_document", blackboard_id=target_bb, payload={"name": name, "text": text, "sections": sections or []}))
                logs.append(self._log("warning", "doc_queued_offline", target_bb, f"Queued document '{name}': {msg}", repo_key=repo_key, session_id=session_id))
                return local_doc.id, SyncOutcome(status="failed", failed_ops=1, error=msg, remaining_pending=len(self._queue), logs=logs)
        return local_doc.id, SyncOutcome(status="failed", failed_ops=1, remaining_pending=len(self._queue), logs=logs)

    async def write_entries(
        self,
        local_bb_id: str,
        entries: List[EntryInput],
        *,
        worker_id: str = "agent",
        remote_bb_id: Optional[str] = None,
        repo_key: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> SyncOutcome:
        """
        Persist entries locally first, then deduplicate/conflict-check against remote
        before pushing to MCP. Never loses findings when remote is offline, and NEVER
        reports `synced` purely because entries were already cached locally without
        confirming remote presence.
        """
        await self._ensure_local_blackboard(local_bb_id, task_hint=f"RepoMind analysis: {repo_key}" if repo_key else None)
        local_res = await self.local.add_entries(local_bb_id, entries, worker_id=worker_id)
        local_skipped = len(local_res.skipped_duplicates)
        logs: List[SyncLogEntry] = []

        if not entries:
            return SyncOutcome(status="local_only", skipped_duplicates=local_skipped, remaining_pending=len(self._queue))

        if self.remote is None:
            logs.append(self._log("info", "entries_local_only", local_bb_id, f"Saved {len(local_res.created_entries)} entry/entries locally.", repo_key=repo_key, session_id=session_id))
            return SyncOutcome(
                status="local_only",
                synced_entries=0,
                skipped_duplicates=local_skipped,
                remaining_pending=len(self._queue),
                logs=logs,
            )

        target_bb = remote_bb_id or self.active_blackboard_id or local_bb_id
        # Always verify remote presence even when all entries already existed locally —
        # otherwise a previous failed remote sync would falsely report 'synced' on re-run!
        candidates = [
            item for item in entries
            if item.content_fingerprint() not in set(local_res.skipped_duplicates)
        ] or list(entries)

        for attempt_init in range(2):
            try:
                remote_state = await self._call_with_retry(
                    lambda: self.remote.get_state(target_bb, entry_status="active,disputed,superseded", max_entries=500)
                )
                to_push, remote_skipped, conflicts = self._filter_entries_for_remote(
                    candidates,
                    remote_state,
                    local_updated_at=utc_now_iso(),
                )
                if conflicts:
                    with self._file_lock:
                        self._conflicts.extend(conflicts)
                        self._conflicts = self._conflicts[-50:]
                    for c in conflicts:
                        logs.append(self._log("warning", "entry_conflict", target_bb, c.reason, repo_key=repo_key, session_id=session_id))

                pushed = 0
                if to_push:
                    await self._call_with_retry(
                        lambda: self.remote.add_entries(target_bb, to_push, worker_id=worker_id)
                    )
                    # Verify remote state contains pushed fingerprints before acknowledging sync
                    verify_state = await self._call_with_retry(
                        lambda: self.remote.get_state(target_bb, entry_status="active,disputed,superseded", max_entries=500)
                    )
                    verified_hashes = {entry_fingerprint(e) for e in verify_state.entries}
                    missing = [e for e in to_push if input_portable_fingerprint(e) not in verified_hashes]
                    if missing:
                        raise BlackboardError(
                            f"Remote verification failed: {len(missing)}/{len(to_push)} pushed entry/entries not confirmed in remote state.",
                            code="verification_failed",
                            retryable=False,
                        )
                    pushed = len(to_push)
                    self.synced_ops += 1
                    self.last_sync_at = utc_now_iso()
                    self.last_error = None
                    self.active_blackboard_id = target_bb
                    if repo_key:
                        self.repo_blackboard_map[repo_key.lower()] = target_bb
                    logs.append(self._log("info", "entries_synced", target_bb, f"Verified {pushed} entry/entries remotely; skipped {local_skipped + remote_skipped} duplicate(s).", repo_key=repo_key, session_id=session_id))
                else:
                    self.last_sync_at = utc_now_iso()
                    self.active_blackboard_id = target_bb
                    if repo_key:
                        self.repo_blackboard_map[repo_key.lower()] = target_bb
                    logs.append(self._log("info", "entries_remote_verified", target_bb, f"All {len(candidates)} entry/entries already confirmed remotely ({remote_skipped} remote dedup, {local_skipped} local dedup, {len(conflicts)} conflict(s)).", repo_key=repo_key, session_id=session_id))

                self._persist_state()
                return SyncOutcome(
                    status="partial" if conflicts else "synced",
                    synced_entries=pushed,
                    skipped_duplicates=max(local_skipped, remote_skipped),
                    conflicts=conflicts,
                    remaining_pending=len(self._queue),
                    logs=logs,
                )
            except BlackboardError as exc:
                if attempt_init == 0 and self._is_not_found_error(exc):
                    resolved = await self.ensure_remote_blackboard(target_bb, repo_key=repo_key, session_id=session_id)
                    if resolved:
                        target_bb = resolved
                        continue
                msg = scrub_sensitive(exc.message)
                self.last_error = msg
                self.failed_ops += 1
                self._enqueue(
                    SyncQueueItem(
                        operation="add_entries",
                        blackboard_id=target_bb,
                        worker_id=worker_id,
                        payload={"entries": [e.model_dump() for e in candidates]},
                    )
                )
                status: Literal["pending_remote_transport", "failed"] = (
                    "pending_remote_transport" if exc.code == "pending_remote_transport" else "failed"
                )
                logs.append(self._log("warning", "entries_queued_offline", target_bb, f"Queued {len(candidates)} entry/entries ({status}): {msg}", repo_key=repo_key, session_id=session_id))
                return SyncOutcome(
                    status=status,
                    skipped_duplicates=local_skipped,
                    failed_ops=1,
                    error=msg,
                    remaining_pending=len(self._queue),
                    logs=logs,
                )
        return SyncOutcome(status="failed", skipped_duplicates=local_skipped, failed_ops=1, remaining_pending=len(self._queue), logs=logs)

    async def write_signal(
        self,
        local_bb_id: str,
        signal_type: SignalType,
        content: str,
        *,
        priority: SignalPriority = "medium",
        origin_entry: Optional[str] = None,
        remote_bb_id: Optional[str] = None,
        repo_key: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> SyncOutcome:
        await self._ensure_local_blackboard(local_bb_id, task_hint=f"RepoMind analysis: {repo_key}" if repo_key else None)
        await self.local.add_signal(
            local_bb_id,
            signal_type,
            content,
            priority=priority,
            origin_entry=origin_entry,
        )
        if self.remote is None:
            return SyncOutcome(status="local_only", remaining_pending=len(self._queue))
        target_bb = remote_bb_id or self.active_blackboard_id or local_bb_id
        logs: List[SyncLogEntry] = []
        for attempt_init in range(2):
            try:
                res = await self._call_with_retry(
                    lambda: self.remote.add_signal(
                        target_bb,
                        signal_type,
                        content,
                        priority=priority,
                        origin_entry=origin_entry,
                    )
                )
                self.synced_ops += 1
                self.last_sync_at = utc_now_iso()
                self.last_error = None
                self.active_blackboard_id = target_bb
                if repo_key:
                    self.repo_blackboard_map[repo_key.lower()] = target_bb
                self._persist_state()
                logs.append(self._log("info", "signal_synced", target_bb, f"Signal synced (deduped={res.deduped}).", repo_key=repo_key, session_id=session_id))
                return SyncOutcome(
                    status="synced",
                    skipped_duplicates=1 if res.deduped else 0,
                    remaining_pending=len(self._queue),
                    logs=logs,
                )
            except BlackboardError as exc:
                if attempt_init == 0 and self._is_not_found_error(exc):
                    resolved = await self.ensure_remote_blackboard(target_bb, repo_key=repo_key, session_id=session_id)
                    if resolved:
                        target_bb = resolved
                        continue
                msg = scrub_sensitive(exc.message)
                self.last_error = msg
                self.failed_ops += 1
                self._enqueue(
                    SyncQueueItem(
                        operation="add_signal",
                        blackboard_id=target_bb,
                        payload={
                            "signal_type": signal_type,
                            "content": content,
                            "priority": priority,
                            "origin_entry": origin_entry,
                        },
                    )
                )
                status: Literal["pending_remote_transport", "failed"] = (
                    "pending_remote_transport" if exc.code == "pending_remote_transport" else "failed"
                )
                logs.append(self._log("warning", "signal_queued_offline", target_bb, msg, repo_key=repo_key, session_id=session_id))
                return SyncOutcome(status=status, failed_ops=1, error=msg, remaining_pending=len(self._queue), logs=logs)
        return SyncOutcome(status="failed", failed_ops=1, remaining_pending=len(self._queue), logs=logs)

    async def flush_pending(self, *, retarget_blackboard_id: Optional[str] = None) -> SyncOutcome:
        """
        Drain queued offline operations safely with client-side deduplication,
        remote read-back verification before acknowledging, and partial-failure handling.
        If `retarget_blackboard_id` is explicitly supplied, ops are replayed against
        that verified board while preserving op_id, provenance, confidence, and fingerprints.
        """
        if self.remote is None:
            return SyncOutcome(status="local_only", remaining_pending=len(self._queue))
        async with self._get_loop_lock(self._flush_locks):
            return await self._flush_pending_locked(retarget_blackboard_id=retarget_blackboard_id)

    async def _flush_pending_locked(self, *, retarget_blackboard_id: Optional[str] = None) -> SyncOutcome:
        if not self._queue:
            return SyncOutcome(status="synced", remaining_pending=0)

        remaining: List[SyncQueueItem] = []
        synced_entries = 0
        skipped_dups = 0
        all_conflicts: List[SyncConflict] = []
        failed_ops = 0
        last_err: Optional[str] = None
        saw_pending_transport = False
        logs: List[SyncLogEntry] = []

        for item in self._queue:
            target_bb = retarget_blackboard_id or item.blackboard_id
            op_completed = False
            for attempt_init in range(2):
                try:
                    if item.operation == "add_document":
                        doc_name = str(item.payload.get("name", ""))
                        state = await self._call_with_retry(lambda: self.remote.get_state(target_bb, max_entries=200))
                        if any(d.name == doc_name for d in state.documents):
                            skipped_dups += 1
                            logs.append(self._log("info", "flush_op_dedup", target_bb, f"add_document ({item.op_id}): '{doc_name}' already present."))
                        else:
                            await self._call_with_retry(
                                lambda: self.remote.add_document(
                                    target_bb,
                                    doc_name,
                                    str(item.payload.get("text", "")),
                                    sections=item.payload.get("sections") or None,
                                )
                            )
                            verify = await self._call_with_retry(lambda: self.remote.get_state(target_bb, max_entries=200))
                            if not any(d.name == doc_name for d in verify.documents):
                                raise BlackboardError(
                                    f"Remote verification failed: document '{doc_name}' not found after write.",
                                    code="verification_failed",
                                    retryable=False,
                                )
                            self.synced_ops += 1
                            logs.append(self._log("info", "flush_op_verified", target_bb, f"add_document ({item.op_id}): verified '{doc_name}'."))
                    elif item.operation == "add_entries":
                        parsed = [EntryInput.model_validate(e) for e in item.payload.get("entries", [])]
                        state = await self._call_with_retry(
                            lambda: self.remote.get_state(target_bb, entry_status="active,disputed,superseded", max_entries=500)
                        )
                        to_push, sk, conflicts = self._filter_entries_for_remote(parsed, state, local_updated_at=item.created_at)
                        skipped_dups += sk
                        if conflicts:
                            all_conflicts.extend(conflicts)
                            self._conflicts.extend(conflicts)
                        if to_push:
                            await self._call_with_retry(
                                lambda: self.remote.add_entries(target_bb, to_push, worker_id=item.worker_id)
                            )
                            verify = await self._call_with_retry(
                                lambda: self.remote.get_state(target_bb, entry_status="active,disputed,superseded", max_entries=500)
                            )
                            verified_hashes = {entry_fingerprint(e) for e in verify.entries}
                            missing = [e for e in to_push if input_portable_fingerprint(e) not in verified_hashes]
                            if missing:
                                raise BlackboardError(
                                    f"Remote verification failed: {len(missing)}/{len(to_push)} entry/entries missing after write.",
                                    code="verification_failed",
                                    retryable=False,
                                )
                            synced_entries += len(to_push)
                            self.synced_ops += 1
                            logs.append(self._log("info", "flush_op_verified", target_bb, f"add_entries ({item.op_id}): verified {len(to_push)} entry/entries."))
                        elif conflicts:
                            # Keep conflicted ops queued for explicit human resolution — never discard silently
                            remaining.append(item)
                            logs.append(self._log("warning", "flush_op_conflict", target_bb, f"add_entries ({item.op_id}): retained due to {len(conflicts)} conflict(s)."))
                            op_completed = True
                            break
                        else:
                            logs.append(self._log("info", "flush_op_dedup", target_bb, f"add_entries ({item.op_id}): all {sk} entry/entries already present."))
                    elif item.operation == "add_signal":
                        sig_content = str(item.payload["content"])
                        res = await self._call_with_retry(
                            lambda: self.remote.add_signal(
                                target_bb,
                                item.payload["signal_type"],
                                sig_content,
                                priority=item.payload.get("priority", "medium"),
                                origin_entry=item.payload.get("origin_entry"),
                            )
                        )
                        verify = await self._call_with_retry(lambda: self.remote.get_state(target_bb, max_entries=200))
                        if not any(s.content.strip().lower() == sig_content.strip().lower() for s in verify.signals):
                            raise BlackboardError(
                                f"Remote verification failed: signal not found in open signals after write.",
                                code="verification_failed",
                                retryable=False,
                            )
                        if res.deduped:
                            skipped_dups += 1
                        self.synced_ops += 1
                        logs.append(self._log("info", "flush_op_verified", target_bb, f"add_signal ({item.op_id}): verified (deduped={res.deduped})."))
                    op_completed = True
                    break
                except BlackboardError as exc:
                    if attempt_init == 0 and self._is_not_found_error(exc):
                        resolved = await self.ensure_remote_blackboard(target_bb)
                        if resolved:
                            target_bb = resolved
                            item.blackboard_id = resolved
                            continue
                    item.attempts += 1
                    item.last_error = scrub_sensitive(exc.message)
                    item.updated_at = utc_now_iso()
                    remaining.append(item)
                    failed_ops += 1
                    last_err = item.last_error
                    if exc.code == "pending_remote_transport":
                        saw_pending_transport = True
                    logs.append(self._log("warning", "flush_op_failed", target_bb, f"{item.operation} ({item.op_id}): {item.last_error}"))
                    op_completed = True
                    break
            if not op_completed:
                remaining.append(item)
                failed_ops += 1

        self._queue = remaining
        if failed_ops == 0:
            self.last_sync_at = utc_now_iso()
            self.last_error = None
            status: Literal["synced", "partial", "local_only", "pending_remote_transport", "failed"] = (
                "partial" if all_conflicts else "synced"
            )
            logs.append(self._log("info", "flush_completed", retarget_blackboard_id or self.active_blackboard_id, f"Flushed queue; synced={synced_entries}, dedup={skipped_dups}, conflicts={len(all_conflicts)}."))
        elif saw_pending_transport:
            self.last_error = last_err
            status = "pending_remote_transport"
        elif synced_entries > 0 or skipped_dups > 0:
            self.last_error = last_err
            self.failed_ops += failed_ops
            status = "partial"
        else:
            self.last_error = last_err
            self.failed_ops += failed_ops
            status = "failed"

        self._persist_state()
        return SyncOutcome(
            status=status,
            synced_entries=synced_entries,
            skipped_duplicates=skipped_dups,
            conflicts=all_conflicts,
            failed_ops=failed_ops,
            remaining_pending=len(remaining),
            error=last_err,
            logs=logs,
        )

    def get_status(self) -> SyncStatus:
        if self.remote is None:
            state: Literal["idle", "syncing", "synced", "degraded", "pending_remote_transport", "failed"] = "idle"
        elif self.last_error and "pending_remote_transport" in self.last_error:
            state = "pending_remote_transport"
        elif self._queue and self.last_error:
            state = "degraded"
        elif self._conflicts:
            state = "degraded"
        elif self.last_sync_at:
            state = "synced"
        else:
            state = "idle"

        return SyncStatus(
            state=state,
            mode=self.mode,
            adapter=self.remote.name if self.remote else self.local.name,
            active_blackboard_id=self.active_blackboard_id,
            last_sync_at=self.last_sync_at,
            pending_ops=len(self._queue),
            synced_ops=self.synced_ops,
            failed_ops=self.failed_ops,
            conflict_count=len(self._conflicts),
            last_error=self.last_error,
            conflicts=list(self._conflicts[-10:]),
            details={"recent_logs": [l.model_dump() for l in self._logs[-10:]]},
        )
