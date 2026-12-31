from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.blackboard.base import BlackboardAdapter, BlackboardError
from app.blackboard.models import (
    AdapterHealth,
    AddEntriesResult,
    AddSignalResult,
    Blackboard,
    BlackboardListItem,
    ConvergenceReport,
    Document,
    DocumentSearchHit,
    Entry,
    EntryInput,
    EntrySearchHit,
    EvidenceReference,
    IterateResult,
    SearchResult,
    Signal,
    SignalPriority,
    SignalType,
    SnapshotInfo,
    SynthesisPacket,
    utc_now_iso,
)

_HEADER_RE = re.compile(r"^#{1,4}\s+(.+)$", re.MULTILINE)
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._\-]+$")


def _extract_sections(text: str) -> List[str]:
    return [m.group(1).strip() for m in _HEADER_RE.finditer(text or "") if m.group(1).strip()]


def _compute_summary(raw: Dict[str, Any]) -> Dict[str, Any]:
    entries = raw.get("entries", [])
    signals = raw.get("signals", [])
    documents = raw.get("documents", [])
    active = [e for e in entries if e.get("status", "active") == "active"]
    disputed = [e for e in entries if e.get("status") == "disputed"]
    superseded = [e for e in entries if e.get("status") == "superseded"]
    open_sigs = [s for s in signals if s.get("status", "open") == "open"]
    addressed_sigs = [s for s in signals if s.get("status") == "addressed"]
    type_counts: Dict[str, int] = {}
    for e in active:
        t = e.get("type", "observation")
        type_counts[t] = type_counts.get(t, 0) + 1
    sig_priority_counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for s in open_sigs:
        p = s.get("priority", "medium")
        if p in sig_priority_counts:
            sig_priority_counts[p] += 1
    unread_docs = sum(1 for d in documents if d.get("read_status", "unread") == "unread")
    partial_docs = sum(1 for d in documents if d.get("read_status") == "partially_read")
    sections_total = sum(len(d.get("sections", [])) for d in documents)
    sections_read = sum(len(d.get("sections_read", [])) for d in documents)
    return {
        "iteration": int(raw.get("iteration", 0)),
        "entries_total": len(entries),
        "entries_active": len(active),
        "entries_disputed": len(disputed),
        "entries_superseded": len(superseded),
        "entry_types": type_counts,
        "documents_total": len(documents),
        "documents_unread": unread_docs,
        "documents_partial": partial_docs,
        "sections_total": sections_total,
        "sections_read": sections_read,
        "signals_total": len(signals),
        "signals_open": len(open_sigs),
        "signals_addressed": len(addressed_sigs),
        "signals_by_priority": sig_priority_counts,
    }


def _legacy_record_to_entry(rec: Dict[str, Any], idx: int) -> Entry:
    kind_map = {
        "observation": "observation",
        "analysis": "analysis",
        "finding": "analysis",
        "recommendation": "strategy",
        "open_question": "gap",
        "synthesis": "analysis",
    }
    raw_kind = str(rec.get("kind", "observation"))
    mapped_type = kind_map.get(raw_kind, "observation")
    src = None
    if rec.get("source_file") or rec.get("source_sha") or rec.get("line_range"):
        src = EvidenceReference(
            source_file=rec.get("source_file"),
            source_sha=rec.get("source_sha"),
            line_range=rec.get("line_range"),
        )
    verif = rec.get("verification_status")
    confidence = 0.9 if verif == "verified_static" else 0.7 if verif == "ai_suggestion" else 0.6
    return Entry(
        id=str(rec.get("id") or f"legacy-{idx}"),
        type=mapped_type,  # type: ignore[arg-type]
        label=f"{rec.get('agent', 'agent')} {raw_kind}"[:60],
        content=str(rec.get("summary") or ""),
        source=src,
        confidence=confidence,
        status="active",
        worker_id=str(rec.get("agent") or "agent"),
        tags=[raw_kind, "legacy"],
        created_at=rec.get("timestamp"),
        verification_status=verif if verif in ("verified_static", "ai_suggestion", "heuristic_suggestion") else None,
        metadata={"payload": rec.get("payload") or {}, "legacy_kind": raw_kind},
    )


class LocalBlackboardAdapter(BlackboardAdapter):
    """
    Local filesystem adapter using atomic JSON writes compatible with the
    @iqidis/blackboard-mcp layout (`<store_dir>/<id>/state.json` + `snapshots/`).

    Also exposes read-only visibility into legacy SwarmBlackboard JSON files
    (`<legacy_dir>/<owner>__<repo>.json`) without modifying or resetting them.
    """

    name = "local"
    transport = "local_json"

    def __init__(
        self,
        store_dir: Path,
        *,
        legacy_dir: Optional[Path] = None,
    ) -> None:
        self.store_dir = Path(store_dir)
        self.legacy_dir = Path(legacy_dir) if legacy_dir else None
        self._locks_guard = threading.Lock()
        self._board_locks: Dict[str, threading.Lock] = {}

    def _board_lock(self, blackboard_id: str) -> threading.Lock:
        clean = self._validate_id(blackboard_id)
        with self._locks_guard:
            lock = self._board_locks.get(clean)
            if lock is None:
                lock = threading.Lock()
                self._board_locks[clean] = lock
            return lock

    def _validate_id(self, blackboard_id: str) -> str:
        clean = (blackboard_id or "").strip()
        if not clean or not _SAFE_ID_RE.match(clean) or clean in {".", ".."} or ".." in clean:
            raise BlackboardError(f"Invalid blackboard ID: '{blackboard_id}'.", code="invalid_id")
        return clean

    def _bb_dir(self, blackboard_id: str, *, create: bool = False) -> Path:
        clean = self._validate_id(blackboard_id)
        d = self.store_dir / clean
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def _state_path(self, blackboard_id: str) -> Path:
        return self._bb_dir(blackboard_id) / "state.json"

    def _save_raw(self, raw: Dict[str, Any]) -> None:
        bb_id = self._validate_id(raw["id"])
        d = self._bb_dir(bb_id, create=True)
        raw["updated_at"] = utc_now_iso()
        target = d / "state.json"
        tmp = d / f".state.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        last_exc: Optional[OSError] = None
        for attempt in range(3):
            try:
                tmp.write_text(json.dumps(raw, indent=2), encoding="utf-8")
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
            raise BlackboardError(f"Failed to persist local blackboard '{bb_id}': {last_exc}", code="storage_error") from last_exc

    def _load_raw(self, blackboard_id: str) -> Optional[Dict[str, Any]]:
        path = self._state_path(blackboard_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BlackboardError(
                f"Failed to read local blackboard '{blackboard_id}': {exc}",
                code="storage_error",
            ) from exc
        if not isinstance(data, dict):
            raise BlackboardError(
                f"Corrupt local blackboard '{blackboard_id}': expected JSON object.",
                code="storage_error",
            )
        return data

    def _require_raw(self, blackboard_id: str) -> Dict[str, Any]:
        raw = self._load_raw(blackboard_id)
        if raw is None:
            raise BlackboardError(f"Blackboard '{blackboard_id}' not found.", code="not_found")
        return raw

    def _load_legacy_readonly(self, blackboard_id: str) -> Optional[Blackboard]:
        if not self.legacy_dir or not self.legacy_dir.exists():
            return None
        clean = self._validate_id(blackboard_id)
        candidate = self.legacy_dir / f"{clean}.json"
        if not candidate.exists():
            return None
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BlackboardError(
                f"Failed to read legacy blackboard '{clean}': {exc}",
                code="storage_error",
            ) from exc
        entries = [_legacy_record_to_entry(r, idx) for idx, r in enumerate(data.get("records", []), start=1)]
        signals = [
            Signal(
                id=f"legacy-s{idx}",
                type="question",
                content=str(q.get("question") or q.get("content") or q),
                priority="medium",
                status="open",
                iteration_created=int(data.get("iteration", 0)),
            )
            for idx, q in enumerate(data.get("open_questions", []), start=1)
        ]
        raw_norm = {
            "iteration": int(data.get("iteration", 0)),
            "entries": [e.model_dump() for e in entries],
            "signals": [s.model_dump() for s in signals],
            "documents": [],
        }
        return Blackboard(
            id=clean,
            task=f"Legacy SwarmBlackboard: {data.get('repo_key', clean)}",
            metadata={
                "legacy": True,
                "readonly_view": True,
                "repo_key": data.get("repo_key", clean),
                "analyzed_files_count": len(data.get("analyzed_files", {})),
            },
            iteration=int(data.get("iteration", 0)),
            entries=entries,
            signals=signals,
            documents=[],
            updated_at=data.get("updated_at"),
            adapter="local_legacy_readonly",
            summary=_compute_summary(raw_norm),
        )

    def _next_id(self, prefix: str, items: List[Dict[str, Any]]) -> str:
        max_n = 0
        for item in items:
            raw_id = str(item.get("id", ""))
            if raw_id.startswith(prefix):
                tail = raw_id[len(prefix):]
                if tail.isdigit():
                    max_n = max(max_n, int(tail))
        return f"{prefix}{max_n + 1}"

    def _add_signal_internal(
        self,
        raw: Dict[str, Any],
        signal_type: SignalType,
        content: str,
        priority: SignalPriority,
        origin_entry: str = "",
    ) -> tuple[Optional[Signal], bool]:
        signals: List[Dict[str, Any]] = raw.setdefault("signals", [])
        norm = content.strip().lower()
        for existing in signals:
            if existing.get("status", "open") == "open" and str(existing.get("content", "")).strip().lower() == norm:
                return None, True
        sig = Signal(
            id=self._next_id("s", signals),
            type=signal_type,
            content=content.strip(),
            priority=priority,
            status="open",
            origin_entry=origin_entry,
            addressed_by=None,
            iteration_created=int(raw.get("iteration", 0)),
        )
        signals.append(sig.model_dump())
        return sig, False

    async def health(self) -> AdapterHealth:
        try:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            writable = True
            err = None
        except OSError as exc:
            writable = False
            err = str(exc)
        return AdapterHealth(
            adapter=self.name,
            mode="local",
            available=writable,
            connected=writable,
            status="connected" if writable else "error",
            transport=self.transport,
            deployment_status="ready_local" if writable else "unavailable",
            tool_count=13,
            error=err,
            details={
                "store_dir": str(self.store_dir),
                "legacy_dir": str(self.legacy_dir) if self.legacy_dir else None,
            },
        )

    async def list_blackboards(self) -> List[BlackboardListItem]:
        results: List[BlackboardListItem] = []
        if self.store_dir.exists():
            for child in sorted(self.store_dir.iterdir()):
                state_file = child / "state.json"
                if not child.is_dir() or not state_file.exists():
                    continue
                try:
                    data = json.loads(state_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                entries = data.get("entries", [])
                signals = data.get("signals", [])
                docs = data.get("documents", [])
                type_counts: Dict[str, int] = {}
                for e in entries:
                    if e.get("status", "active") == "active":
                        t = e.get("type", "observation")
                        type_counts[t] = type_counts.get(t, 0) + 1
                results.append(
                    BlackboardListItem(
                        blackboard_id=child.name,
                        task=str(data.get("task", ""))[:200],
                        entries=len(entries),
                        open_signals=sum(1 for s in signals if s.get("status", "open") == "open"),
                        documents=[str(d.get("name", "")) for d in docs[:10]],
                        entry_types=type_counts,
                        iteration=int(data.get("iteration", 0)),
                        updated_at=str(data.get("updated_at", "")),
                        adapter=self.name,
                        is_legacy=False,
                    )
                )
        if self.legacy_dir and self.legacy_dir.exists():
            for f in sorted(self.legacy_dir.glob("*.json")):
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                records = data.get("records", [])
                results.append(
                    BlackboardListItem(
                        blackboard_id=f.stem,
                        task=f"Legacy SwarmBlackboard: {data.get('repo_key', f.stem)}",
                        entries=len(records),
                        open_signals=len(data.get("open_questions", [])),
                        documents=[],
                        entry_types={},
                        iteration=int(data.get("iteration", 0)),
                        updated_at=str(data.get("updated_at", "")),
                        adapter="local_legacy_readonly",
                        is_legacy=True,
                    )
                )
        return results

    async def create_blackboard(
        self,
        task: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Blackboard:
        if not task.strip():
            raise BlackboardError("Blackboard task must not be empty.", code="invalid_input")
        bb_id = uuid.uuid4().hex[:8]
        now = utc_now_iso()
        raw: Dict[str, Any] = {
            "id": bb_id,
            "task": task.strip(),
            "iteration": 0,
            "entries": [],
            "signals": [],
            "documents": [],
            "metadata": dict(metadata or {}),
            "created_at": now,
            "updated_at": now,
        }
        self._save_raw(raw)
        return Blackboard(
            id=bb_id,
            task=raw["task"],
            metadata=raw["metadata"],
            iteration=0,
            created_at=now,
            updated_at=raw["updated_at"],
            adapter=self.name,
            summary=_compute_summary(raw),
        )

    async def get_state(
        self,
        blackboard_id: str,
        *,
        entry_status: str = "active,disputed",
        max_entries: int = 100,
    ) -> Blackboard:
        raw = self._load_raw(blackboard_id)
        if raw is None:
            legacy = self._load_legacy_readonly(blackboard_id)
            if legacy is not None:
                return legacy
            raise BlackboardError(f"Blackboard '{blackboard_id}' not found.", code="not_found")
        allowed = {s.strip() for s in entry_status.split(",") if s.strip()}
        filtered_entries = [
            Entry.from_mcp_dict(e)
            for e in raw.get("entries", [])
            if e.get("status", "active") in allowed
        ][: max(1, max_entries)]
        open_sigs = [Signal.from_mcp_dict(s) for s in raw.get("signals", []) if s.get("status", "open") == "open"]
        docs = [Document.from_mcp_dict(d) for d in raw.get("documents", [])]
        return Blackboard(
            id=str(raw["id"]),
            task=str(raw.get("task", "")),
            metadata=dict(raw.get("metadata") or {}),
            iteration=int(raw.get("iteration", 0)),
            entries=filtered_entries,
            signals=open_sigs,
            documents=docs,
            created_at=raw.get("created_at"),
            updated_at=raw.get("updated_at"),
            adapter=self.name,
            summary=_compute_summary(raw),
        )

    async def add_document(
        self,
        blackboard_id: str,
        name: str,
        text: str,
        sections: Optional[List[str]] = None,
    ) -> Document:
        with self._board_lock(blackboard_id):
            raw = self._require_raw(blackboard_id)
            docs: List[Dict[str, Any]] = raw.setdefault("documents", [])
            # Avoid duplicate document registration when retrying idempotently
            for existing in docs:
                if existing.get("name") == name:
                    return Document.from_mcp_dict(existing)
            doc_id = f"doc_{len(docs) + 1}"
            detected = list(sections) if sections else _extract_sections(text)
            doc_dict = {
                "id": doc_id,
                "name": name,
                "text": text,
                "text_length": len(text),
                "sections": detected,
                "sections_read": [],
                "read_status": "unread",
            }
            docs.append(doc_dict)
            self._save_raw(raw)
            return Document.from_mcp_dict(doc_dict)

    async def add_entries(
        self,
        blackboard_id: str,
        entries: List[EntryInput],
        *,
        worker_id: str = "agent",
    ) -> AddEntriesResult:
        with self._board_lock(blackboard_id):
            return self._add_entries_locked(blackboard_id, entries, worker_id=worker_id)

    def _add_entries_locked(
        self,
        blackboard_id: str,
        entries: List[EntryInput],
        *,
        worker_id: str = "agent",
    ) -> AddEntriesResult:
        raw = self._require_raw(blackboard_id)
        existing_entries: List[Dict[str, Any]] = raw.setdefault("entries", [])
        by_id = {str(e.get("id")): e for e in existing_entries}
        existing_hashes = {e.get("content_hash") for e in existing_entries if e.get("content_hash")}

        created: List[Entry] = []
        skipped: List[str] = []
        new_signals: List[Signal] = []
        now = utc_now_iso()

        for item in entries:
            fp = item.content_fingerprint()
            if fp in existing_hashes:
                skipped.append(fp)
                continue

            entry_id = self._next_id("e", existing_entries)
            entry_obj = Entry(
                id=entry_id,
                type=item.type,
                label=item.label,
                content=item.content,
                source=item.source,
                confidence=item.confidence,
                status="active",
                worker_id=worker_id or "agent",
                tags=list(item.tags),
                supports_entries=list(item.supports_entries),
                contradicts_entries=list(item.contradicts_entries),
                supersedes_entries=list(item.supersedes_entries),
                opens_questions=list(item.opens_questions),
                addresses_signals=list(item.addresses_signals),
                iteration_created=int(raw.get("iteration", 0)),
                created_at=now,
                updated_at=now,
                verification_status=item.verification_status,
                external_id=item.external_id,
                content_hash=fp,
                metadata=dict(item.metadata),
            )
            entry_dict = entry_obj.model_dump()
            existing_entries.append(entry_dict)
            by_id[entry_id] = entry_dict
            existing_hashes.add(fp)

            # Edge side-effects matching @iqidis/blackboard-mcp semantics
            for target_id in item.contradicts_entries:
                target = by_id.get(target_id)
                if target:
                    target["status"] = "disputed"
                    target["updated_at"] = now
                    entry_dict["status"] = "disputed"
                    entry_obj.status = "disputed"
                    sig, deduped = self._add_signal_internal(
                        raw,
                        "contradiction_resolution",
                        f"Resolve contradiction between {entry_id} and {target_id}",
                        "high",
                        origin_entry=entry_id,
                    )
                    if sig and not deduped:
                        new_signals.append(sig)

            for target_id in item.supersedes_entries:
                target = by_id.get(target_id)
                if target:
                    target["status"] = "superseded"
                    target["updated_at"] = now

            for sig_id in item.addresses_signals:
                for sig_d in raw.get("signals", []):
                    if sig_d.get("id") == sig_id and sig_d.get("status", "open") == "open":
                        sig_d["status"] = "addressed"
                        sig_d["addressed_by"] = entry_id

            for q in item.opens_questions:
                if q.strip():
                    sig, deduped = self._add_signal_internal(
                        raw,
                        "question",
                        q.strip(),
                        "medium",
                        origin_entry=entry_id,
                    )
                    if sig and not deduped:
                        new_signals.append(sig)

            created.append(entry_obj)

        if created or new_signals:
            self._save_raw(raw)

        return AddEntriesResult(
            created_entries=created,
            skipped_duplicates=skipped,
            new_signals=new_signals,
            summary=_compute_summary(raw),
        )

    async def add_signal(
        self,
        blackboard_id: str,
        signal_type: SignalType,
        content: str,
        *,
        priority: SignalPriority = "medium",
        origin_entry: Optional[str] = None,
    ) -> AddSignalResult:
        with self._board_lock(blackboard_id):
            raw = self._require_raw(blackboard_id)
            sig, deduped = self._add_signal_internal(
                raw,
                signal_type,
                content,
                priority,
                origin_entry=origin_entry or "",
            )
            if not deduped:
                self._save_raw(raw)
            return AddSignalResult(signal=sig, deduped=deduped, summary=_compute_summary(raw))

    async def search(
        self,
        blackboard_id: str,
        query: str,
        *,
        max_results: int = 20,
        context_chars: int = 500,
    ) -> SearchResult:
        bb = await self.get_state(blackboard_id, entry_status="active,disputed,superseded", max_entries=5000)
        if not query:
            return SearchResult(query=query)
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        doc_hits: List[DocumentSearchHit] = []
        for doc in bb.documents:
            if len(doc_hits) >= max_results:
                break
            for match in pattern.finditer(doc.text or ""):
                if len(doc_hits) >= max_results:
                    break
                half = context_chars // 2
                start = max(0, match.start() - half)
                end = min(len(doc.text), match.end() + half)
                doc_hits.append(
                    DocumentSearchHit(
                        doc_id=doc.id,
                        name=doc.name,
                        start=start,
                        end=end,
                        snippet=doc.text[start:end],
                    )
                )
        entry_hits: List[EntrySearchHit] = []
        for e in bb.entries:
            if len(entry_hits) >= max_results:
                break
            if pattern.search(e.content):
                entry_hits.append(
                    EntrySearchHit(
                        entry_id=e.id,
                        type=e.type,
                        content=e.content,
                        confidence=e.confidence,
                        status=e.status,
                    )
                )
        return SearchResult(
            query=query,
            document_results=doc_hits,
            entry_results=entry_hits,
            total_documents=len(doc_hits),
            total_entries=len(entry_hits),
        )

    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        raw = self._load_raw(blackboard_id)
        if raw is None:
            legacy = self._load_legacy_readonly(blackboard_id)
            if legacy is None:
                raise BlackboardError(f"Blackboard '{blackboard_id}' not found.", code="not_found")
            return SynthesisPacket(
                task=legacy.task,
                must_include_entries=[e for e in legacy.entries if e.status == "active" and e.confidence >= 0.6],
                disputed_entries=[e for e in legacy.entries if e.status == "disputed"],
                open_signals=[s for s in legacy.signals if s.status == "open"],
                documents=[],
                summary=legacy.summary,
            )
        entries = [Entry.from_mcp_dict(e) for e in raw.get("entries", [])]
        high_conf = [e for e in entries if e.status == "active" and e.confidence >= 0.6]
        disputed = [e for e in entries if e.status == "disputed"]
        open_sigs = [Signal.from_mcp_dict(s) for s in raw.get("signals", []) if s.get("status", "open") == "open"]
        docs = [{"name": str(d.get("name", "")), "read_status": str(d.get("read_status", "unread"))} for d in raw.get("documents", [])]
        return SynthesisPacket(
            task=str(raw.get("task", "")),
            must_include_entries=high_conf,
            disputed_entries=disputed,
            open_signals=open_sigs,
            documents=docs,
            summary=_compute_summary(raw),
        )

    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        raw = self._require_raw(blackboard_id)
        open_sigs = [Signal.from_mcp_dict(s) for s in raw.get("signals", []) if s.get("status", "open") == "open"]
        critical = [s for s in open_sigs if s.priority == "critical"]
        high = [s for s in open_sigs if s.priority == "high"]
        disputed = [Entry.from_mcp_dict(e) for e in raw.get("entries", []) if e.get("status") == "disputed"]
        docs = [Document.from_mcp_dict(d) for d in raw.get("documents", [])]
        unread = [d for d in docs if d.read_status == "unread"]
        partial = [d for d in docs if d.read_status == "partially_read"]
        blockers: List[str] = []
        if critical:
            blockers.append(f"{len(critical)} critical signal(s) unresolved")
        if disputed:
            blockers.append(f"{len(disputed)} disputed entry/entries")
        if unread:
            blockers.append(f"{len(unread)} document(s) completely unread")
        return ConvergenceReport(
            converged=len(blockers) == 0,
            blockers=blockers,
            critical_signals=critical,
            high_signals=high,
            disputed_entries=disputed,
            unread_documents=unread,
            partially_read_documents=partial,
            summary=_compute_summary(raw),
        )

    async def snapshot(
        self,
        blackboard_id: str,
        *,
        label: Optional[str] = None,
    ) -> SnapshotInfo:
        raw = self._require_raw(blackboard_id)
        snap_dir = self._bb_dir(blackboard_id, create=True) / "snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        ts = utc_now_iso().replace(":", "-").replace(".", "-")
        safe_label = re.sub(r"[^\w\-]", "_", (label or ""))[:50]
        suffix = f"_{safe_label}" if safe_label else ""
        path = snap_dir / f"{ts}{suffix}.json"
        path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        return SnapshotInfo(
            path=str(path),
            blackboard_id=blackboard_id,
            label=label,
            summary=_compute_summary(raw),
        )

    async def mark_read(
        self,
        blackboard_id: str,
        doc_id: str,
        sections: Optional[List[str]] = None,
    ) -> Document:
        with self._board_lock(blackboard_id):
            raw = self._require_raw(blackboard_id)
            target = next((d for d in raw.get("documents", []) if d.get("id") == doc_id), None)
            if target is None:
                raise BlackboardError(f"Document '{doc_id}' not found in '{blackboard_id}'.", code="not_found")
            if sections is not None:
                read_list = list(target.get("sections_read") or [])
                for s in sections:
                    if s not in read_list:
                        read_list.append(s)
                target["sections_read"] = read_list
                all_secs = target.get("sections") or []
                if all_secs and all(s in read_list for s in all_secs):
                    target["read_status"] = "fully_read"
                elif read_list:
                    target["read_status"] = "partially_read"
            else:
                target["sections_read"] = list(target.get("sections") or [])
                target["read_status"] = "fully_read"
            self._save_raw(raw)
            return Document.from_mcp_dict(target)

    async def iterate(
        self,
        blackboard_id: str,
        *,
        expire_stale: bool = True,
    ) -> IterateResult:
        with self._board_lock(blackboard_id):
            raw = self._require_raw(blackboard_id)
            raw["iteration"] = int(raw.get("iteration", 0)) + 1
            expired: List[Signal] = []
            if expire_stale:
                threshold = raw["iteration"] - 3
                for s in raw.get("signals", []):
                    if (
                        s.get("status", "open") == "open"
                        and s.get("priority") in ("low", "medium")
                        and int(s.get("iteration_created", 0)) < threshold
                    ):
                        s["status"] = "expired"
                        expired.append(Signal.from_mcp_dict(s))
            self._save_raw(raw)
            return IterateResult(
                iteration=int(raw["iteration"]),
                expired_signals=expired,
                summary=_compute_summary(raw),
            )
