from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.models import VerificationStatus


EntryType = Literal["observation", "analysis", "calculation", "strategy", "gap"]
EntryStatus = Literal["active", "disputed", "superseded"]
SignalType = Literal["question", "convergence_gap", "contradiction_resolution", "source_gap"]
SignalPriority = Literal["low", "medium", "high", "critical"]
SignalStatus = Literal["open", "addressed", "expired"]
ReadStatus = Literal["unread", "partially_read", "fully_read"]
OperatingMode = Literal["local", "deployed"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EvidenceReference(BaseModel):
    """Source provenance attached to a blackboard entry."""

    document: Optional[str] = None
    section: Optional[str] = None
    evidence: Optional[str] = None
    source_file: Optional[str] = None
    source_sha: Optional[str] = None
    line_range: Optional[str] = None

    def to_mcp_source(self) -> Optional[Dict[str, str]]:
        """Convert to the official @iqidis/blackboard-mcp source object when doc ID exists."""
        doc_id = (self.document or "").strip()
        if not doc_id:
            return None
        payload: Dict[str, str] = {"document": doc_id}
        if self.section:
            payload["section"] = self.section
        ev_parts = []
        if self.evidence:
            ev_parts.append(self.evidence)
        elif self.source_file:
            loc = self.source_file
            if self.line_range:
                loc = f"{loc}:{self.line_range}"
            if self.source_sha:
                loc = f"{loc}@{self.source_sha[:7]}"
            ev_parts.append(loc)
        if ev_parts:
            payload["evidence"] = ev_parts[0]
        return payload


class EntryInput(BaseModel):
    """Input payload for adding a structured finding."""

    type: EntryType = "observation"
    label: Optional[str] = None
    content: str = Field(..., min_length=1)
    source: Optional[EvidenceReference] = None
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    tags: List[str] = Field(default_factory=list)
    opens_questions: List[str] = Field(default_factory=list)
    supports_entries: List[str] = Field(default_factory=list)
    contradicts_entries: List[str] = Field(default_factory=list)
    supersedes_entries: List[str] = Field(default_factory=list)
    addresses_signals: List[str] = Field(default_factory=list)
    verification_status: Optional[VerificationStatus] = None
    external_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def content_fingerprint(self) -> str:
        """
        Deterministic SHA-256 prefix over entry content and provenance for exact deduplication.
        NOTE: `external_id` identifies the logical claim key (used for conflict detection),
        NOT content equality — two entries with the same `external_id` and different content
        must produce distinct fingerprints so SyncManager catches stale-vs-new conflicts.
        """
        src_doc = (self.source.document or "") if self.source else ""
        src_file = (self.source.source_file or "") if self.source else ""
        src_sha = (self.source.source_sha or "") if self.source else ""
        norm = json.dumps(
            {
                "type": self.type,
                "content": " ".join(self.content.strip().lower().split()),
                "doc": src_doc,
                "file": src_file,
                "sha": src_sha,
            },
            sort_keys=True,
        )
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]

    def to_mcp_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type,
            "content": self.content,
            "confidence": self.confidence,
        }
        if self.label:
            payload["label"] = self.label
        if self.source:
            mcp_src = self.source.to_mcp_source()
            if mcp_src:
                payload["source"] = mcp_src
        if self.tags:
            payload["tags"] = self.tags
        if self.opens_questions:
            payload["opens_questions"] = self.opens_questions
        if self.supports_entries:
            payload["supports_entries"] = self.supports_entries
        if self.contradicts_entries:
            payload["contradicts_entries"] = self.contradicts_entries
        if self.supersedes_entries:
            payload["supersedes_entries"] = self.supersedes_entries
        if self.addresses_signals:
            payload["addresses_signals"] = self.addresses_signals
        return payload


class Entry(BaseModel):
    """Persisted structured reasoning entry."""

    id: str
    type: EntryType = "observation"
    label: Optional[str] = None
    content: str
    source: Optional[EvidenceReference] = None
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    status: EntryStatus = "active"
    worker_id: str = "agent"
    tags: List[str] = Field(default_factory=list)
    supports_entries: List[str] = Field(default_factory=list)
    contradicts_entries: List[str] = Field(default_factory=list)
    supersedes_entries: List[str] = Field(default_factory=list)
    opens_questions: List[str] = Field(default_factory=list)
    addresses_signals: List[str] = Field(default_factory=list)
    iteration_created: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    verification_status: Optional[VerificationStatus] = None
    external_id: Optional[str] = None
    content_hash: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_mcp_dict(cls, raw: Dict[str, Any]) -> "Entry":
        raw_src = raw.get("source")
        source_obj: Optional[EvidenceReference] = None
        if isinstance(raw_src, dict):
            source_obj = EvidenceReference(
                document=raw_src.get("document"),
                section=raw_src.get("section"),
                evidence=raw_src.get("evidence"),
                source_file=raw_src.get("source_file"),
                source_sha=raw_src.get("source_sha"),
                line_range=raw_src.get("line_range"),
            )
        entry_type = raw.get("type", "observation")
        if entry_type not in ("observation", "analysis", "calculation", "strategy", "gap"):
            entry_type = "observation"
        status = raw.get("status", "active")
        if status not in ("active", "disputed", "superseded"):
            status = "active"
        conf = raw.get("confidence", 0.7)
        try:
            conf_f = min(max(float(conf), 0.0), 1.0)
        except (TypeError, ValueError):
            conf_f = 0.7
        return cls(
            id=str(raw.get("id", "")),
            type=entry_type,  # type: ignore[arg-type]
            label=raw.get("label"),
            content=str(raw.get("content", "")),
            source=source_obj,
            confidence=conf_f,
            status=status,  # type: ignore[arg-type]
            worker_id=str(raw.get("worker_id") or raw.get("worker") or "agent"),
            tags=list(raw.get("tags") or []),
            supports_entries=list(raw.get("supports_entries") or []),
            contradicts_entries=list(raw.get("contradicts_entries") or []),
            supersedes_entries=list(raw.get("supersedes_entries") or []),
            opens_questions=list(raw.get("opens_questions") or []),
            addresses_signals=list(raw.get("addresses_signals") or []),
            iteration_created=int(raw.get("iteration_created") or raw.get("iteration") or 0),
            created_at=raw.get("created_at") or raw.get("timestamp"),
            updated_at=raw.get("updated_at"),
            verification_status=raw.get("verification_status"),
            external_id=raw.get("external_id"),
            content_hash=raw.get("content_hash"),
            metadata=dict(raw.get("metadata") or {}),
        )


class Signal(BaseModel):
    """Unresolved question, gap, or contradiction signal."""

    id: str
    type: SignalType = "question"
    content: str
    priority: SignalPriority = "medium"
    status: SignalStatus = "open"
    origin_entry: str = ""
    addressed_by: Optional[str] = None
    iteration_created: int = 0

    @classmethod
    def from_mcp_dict(cls, raw: Dict[str, Any]) -> "Signal":
        sig_type = raw.get("type") or raw.get("signal_type") or "question"
        if sig_type not in ("question", "convergence_gap", "contradiction_resolution", "source_gap"):
            sig_type = "question"
        priority = raw.get("priority", "medium")
        if priority not in ("low", "medium", "high", "critical"):
            priority = "medium"
        status = raw.get("status", "open")
        if status not in ("open", "addressed", "expired"):
            status = "open"
        return cls(
            id=str(raw.get("id", "")),
            type=sig_type,  # type: ignore[arg-type]
            content=str(raw.get("content", "")),
            priority=priority,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            origin_entry=str(raw.get("origin_entry") or ""),
            addressed_by=raw.get("addressed_by"),
            iteration_created=int(raw.get("iteration_created") or 0),
        )


class Document(BaseModel):
    """Registered source document with reading coverage metadata."""

    id: str
    name: str
    text: str = ""
    text_length: int = 0
    sections: List[str] = Field(default_factory=list)
    sections_read: List[str] = Field(default_factory=list)
    read_status: ReadStatus = "unread"

    @classmethod
    def from_mcp_dict(cls, raw: Dict[str, Any]) -> "Document":
        text = str(raw.get("text") or "")
        text_length = int(raw.get("text_length") or len(text))
        read_status = raw.get("read_status", "unread")
        if read_status not in ("unread", "partially_read", "fully_read"):
            read_status = "unread"
        return cls(
            id=str(raw.get("id") or raw.get("doc_id") or ""),
            name=str(raw.get("name", "")),
            text=text,
            text_length=text_length,
            sections=list(raw.get("sections") or []),
            sections_read=list(raw.get("sections_read") or []),
            read_status=read_status,  # type: ignore[arg-type]
        )


class Blackboard(BaseModel):
    """Unified representation of a persistent blackboard."""

    id: str
    task: str
    metadata: Dict[str, Any] = Field(default_factory=dict)
    iteration: int = 0
    entries: List[Entry] = Field(default_factory=list)
    signals: List[Signal] = Field(default_factory=list)
    documents: List[Document] = Field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    adapter: str = "local"
    summary: Dict[str, Any] = Field(default_factory=dict)


class BlackboardListItem(BaseModel):
    blackboard_id: str
    task: str
    entries: int = 0
    open_signals: int = 0
    documents: List[str] = Field(default_factory=list)
    entry_types: Dict[str, int] = Field(default_factory=dict)
    iteration: int = 0
    updated_at: str = ""
    adapter: str = "local"
    is_legacy: bool = False


class AddEntriesResult(BaseModel):
    created_entries: List[Entry] = Field(default_factory=list)
    skipped_duplicates: List[str] = Field(default_factory=list)
    new_signals: List[Signal] = Field(default_factory=list)
    summary: Dict[str, Any] = Field(default_factory=dict)


class AddSignalResult(BaseModel):
    signal: Optional[Signal] = None
    deduped: bool = False
    summary: Dict[str, Any] = Field(default_factory=dict)


class DocumentSearchHit(BaseModel):
    doc_id: str
    name: str
    start: int = 0
    end: int = 0
    snippet: str = ""


class EntrySearchHit(BaseModel):
    entry_id: str
    type: EntryType = "observation"
    content: str = ""
    confidence: float = 0.7
    status: EntryStatus = "active"


class SearchResult(BaseModel):
    query: str
    document_results: List[DocumentSearchHit] = Field(default_factory=list)
    entry_results: List[EntrySearchHit] = Field(default_factory=list)
    total_documents: int = 0
    total_entries: int = 0


class ConvergenceReport(BaseModel):
    converged: bool
    blockers: List[str] = Field(default_factory=list)
    critical_signals: List[Signal] = Field(default_factory=list)
    high_signals: List[Signal] = Field(default_factory=list)
    disputed_entries: List[Entry] = Field(default_factory=list)
    unread_documents: List[Document] = Field(default_factory=list)
    partially_read_documents: List[Document] = Field(default_factory=list)
    summary: Dict[str, Any] = Field(default_factory=dict)


class SynthesisPacket(BaseModel):
    task: str
    must_include_entries: List[Entry] = Field(default_factory=list)
    disputed_entries: List[Entry] = Field(default_factory=list)
    open_signals: List[Signal] = Field(default_factory=list)
    documents: List[Dict[str, str]] = Field(default_factory=list)
    summary: Dict[str, Any] = Field(default_factory=dict)


class SnapshotInfo(BaseModel):
    path: str
    blackboard_id: str
    label: Optional[str] = None
    summary: Dict[str, Any] = Field(default_factory=dict)


class IterateResult(BaseModel):
    iteration: int
    expired_signals: List[Signal] = Field(default_factory=list)
    summary: Dict[str, Any] = Field(default_factory=dict)


class AgentExecution(BaseModel):
    """Structured audit record for each agent run."""

    execution_id: str
    agent: str
    repo_key: str
    session_id: Optional[str] = None
    blackboard_id: Optional[str] = None
    operation: str
    status: Literal["completed", "cached", "failed", "skipped"] = "completed"
    findings_count: int = 0
    persisted: bool = False
    sync_status: Literal["synced", "local_only", "pending", "failed", "skipped"] = "local_only"
    provider: str = "local"
    error: Optional[str] = None
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: Optional[str] = None
    duration_ms: float = 0.0


class SyncConflict(BaseModel):
    entry_id: str
    content_hash: str
    reason: str
    local_updated_at: Optional[str] = None
    remote_updated_at: Optional[str] = None
    resolution: Literal["kept_remote", "kept_local", "pending_review"] = "pending_review"


class SyncStatus(BaseModel):
    state: Literal["idle", "syncing", "synced", "degraded", "pending_remote_transport", "failed"] = "idle"
    mode: OperatingMode = "local"
    adapter: str = "local"
    active_blackboard_id: Optional[str] = None
    last_sync_at: Optional[str] = None
    pending_ops: int = 0
    synced_ops: int = 0
    failed_ops: int = 0
    conflict_count: int = 0
    last_error: Optional[str] = None
    conflicts: List[SyncConflict] = Field(default_factory=list)
    details: Dict[str, Any] = Field(default_factory=dict)


class AdapterHealth(BaseModel):
    adapter: str
    mode: OperatingMode = "local"
    available: bool = False
    connected: bool = False
    status: str = "disconnected"
    transport: str = "none"
    deployment_status: Literal["ready_local", "pending_remote_transport", "connected_remote", "unavailable"] = "unavailable"
    tool_count: int = 0
    error: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
