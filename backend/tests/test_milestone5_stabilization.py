from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.blackboard import (
    BlackboardError,
    Entry,
    EntryInput,
    EvidenceReference,
    LocalBlackboardAdapter,
    SyncManager,
)
from app.blackboard.base import BlackboardAdapter
from app.blackboard.models import (
    AdapterHealth,
    AddEntriesResult,
    AddSignalResult,
    Blackboard,
    BlackboardListItem,
    ConvergenceReport,
    Document,
    IterateResult,
    SearchResult,
    Signal,
    SignalPriority,
    SignalType,
    SnapshotInfo,
    SynthesisPacket,
)


class IsolatedReplayRemote(BlackboardAdapter):
    """Non-deduplicating remote simulating @iqidis/blackboard-mcp for replay verification."""

    name = "isolated_replay_remote"
    transport = "fake_stdio"

    def __init__(self, *, offline: bool = False) -> None:
        self.offline = offline
        self.docs: Dict[str, List[Document]] = {}
        self.entries: Dict[str, List[Entry]] = {}
        self.signals: Dict[str, List[Signal]] = {}

    def _guard(self) -> None:
        if self.offline:
            raise BlackboardError("Offline", code="transport_closed", retryable=True)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(adapter=self.name, connected=not self.offline, available=not self.offline, status="connected" if not self.offline else "disconnected", transport=self.transport)

    async def list_blackboards(self) -> List[BlackboardListItem]:
        self._guard()
        return []

    async def create_blackboard(self, task: str, metadata: Dict[str, Any] | None = None) -> Blackboard:
        self._guard()
        return Blackboard(id="iso-1", task=task, metadata=metadata or {}, adapter=self.name)

    async def get_state(self, blackboard_id: str, *, entry_status: str = "active,disputed", max_entries: int = 100) -> Blackboard:
        self._guard()
        return Blackboard(
            id=blackboard_id,
            task="Isolated Replay",
            entries=list(self.entries.get(blackboard_id, []))[:max_entries],
            signals=list(self.signals.get(blackboard_id, [])),
            documents=list(self.docs.get(blackboard_id, [])),
            adapter=self.name,
        )

    async def add_document(self, blackboard_id: str, name: str, text: str, sections: List[str] | None = None) -> Document:
        self._guard()
        doc = Document(id=f"doc_{len(self.docs.get(blackboard_id, [])) + 1}", name=name, text=text, sections=sections or [])
        self.docs.setdefault(blackboard_id, []).append(doc)
        return doc

    async def add_entries(self, blackboard_id: str, entries: List[EntryInput], *, worker_id: str = "agent") -> AddEntriesResult:
        self._guard()
        bucket = self.entries.setdefault(blackboard_id, [])
        created: List[Entry] = []
        for item in entries:
            e = Entry(
                id=f"e{len(bucket) + 1}",
                type=item.type,
                label=item.label,
                content=item.content,
                source=item.source,
                confidence=item.confidence,
                worker_id=worker_id,
                tags=item.tags,
                verification_status=item.verification_status,
                external_id=item.external_id,
                created_at="2026-12-30T00:00:00+00:00",
            )
            bucket.append(e)
            created.append(e)
        return AddEntriesResult(created_entries=created)

    async def add_signal(self, blackboard_id: str, signal_type: SignalType, content: str, *, priority: SignalPriority = "medium", origin_entry: str | None = None) -> AddSignalResult:
        self._guard()
        bucket = self.signals.setdefault(blackboard_id, [])
        if any(s.content.lower() == content.lower() for s in bucket):
            return AddSignalResult(deduped=True)
        sig = Signal(id=f"s{len(bucket) + 1}", type=signal_type, content=content, priority=priority, origin_entry=origin_entry or "")
        bucket.append(sig)
        return AddSignalResult(signal=sig, deduped=False)

    async def search(self, blackboard_id: str, query: str, *, max_results: int = 20, context_chars: int = 500) -> SearchResult:
        self._guard()
        return SearchResult(query=query)

    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        self._guard()
        return SynthesisPacket(task="Isolated Replay")

    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        self._guard()
        return ConvergenceReport(converged=True)

    async def snapshot(self, blackboard_id: str, *, label: str | None = None) -> SnapshotInfo:
        self._guard()
        return SnapshotInfo(path="/tmp/iso.json", blackboard_id=blackboard_id, label=label)

    async def mark_read(self, blackboard_id: str, doc_id: str, sections: List[str] | None = None) -> Document:
        self._guard()
        return Document(id=doc_id, name="doc", read_status="fully_read")

    async def iterate(self, blackboard_id: str, *, expire_stale: bool = True) -> IterateResult:
        self._guard()
        return IterateResult(iteration=1)


@pytest.mark.asyncio
async def test_replay_duplicate_replay_conflict_and_offline_recovery(tmp_path: Path):
    local = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
    remote = IsolatedReplayRemote(offline=True)
    sync = SyncManager(local, remote, state_dir=tmp_path / "sync", max_retries=0, backoff_seconds=0.01)
    bb = await local.create_blackboard("Isolated Replay Test")

    # 1. Simulate offline queuing of docs + entries + signal
    await sync.write_document(bb.id, "README.md", "# Demo")
    await sync.write_document(bb.id, "metadata.json", "# Meta")
    entry_a = EntryInput(
        type="observation",
        label="Architecture verified",
        content="FastAPI + React",
        source=EvidenceReference(source_file="backend/app/main.py"),
        confidence=0.9,
        external_id="demo:arch",
    )
    entry_b = EntryInput(
        type="analysis",
        label="Explain main.py",
        content="Handles API routing",
        source=EvidenceReference(source_file="backend/app/main.py", source_sha="abc1234"),
        confidence=0.6,
        external_id="demo:explain:main",
    )
    await sync.write_entries(bb.id, [entry_a, entry_b], worker_id="ResearchAgent")
    await sync.write_signal(bb.id, "convergence_gap", "High severity finding", priority="high")
    assert sync.get_status().pending_ops == 4

    # 2. Come back online and replay successfully
    remote.offline = False
    outcome = await sync.flush_pending()
    assert outcome.status == "synced"
    assert outcome.synced_entries == 2
    assert outcome.remaining_pending == 0
    assert len(remote.docs[bb.id]) == 2
    assert len(remote.entries[bb.id]) == 2
    assert len(remote.signals[bb.id]) == 1

    # 3. Duplicate replay produces ZERO duplicate entries/docs/signals on non-deduping remote
    await sync.write_document(bb.id, "README.md", "# Demo")
    await sync.write_entries(bb.id, [entry_a, entry_b], worker_id="ResearchAgent")
    dup_sig = await sync.write_signal(bb.id, "convergence_gap", "High severity finding", priority="high")
    assert dup_sig.skipped_duplicates == 1
    assert len(remote.docs[bb.id]) == 2
    assert len(remote.entries[bb.id]) == 2
    assert len(remote.signals[bb.id]) == 1

    # 4. Conflict protection: newer remote entry is never overwritten by stale local candidate
    remote.entries[bb.id][0].updated_at = "2099-01-01T00:00:00+00:00"
    stale_override = EntryInput(
        type="observation",
        label="Architecture verified",
        content="Stale Flask claim",
        source=EvidenceReference(source_file="backend/app/main.py"),
        confidence=0.4,
        external_id="demo:arch",
        metadata={"updated_at": "2020-01-01T00:00:00+00:00"},
    )
    conflict_out = await sync.write_entries(bb.id, [stale_override], worker_id="ResearchAgent")
    assert conflict_out.status == "partial"
    assert len(conflict_out.conflicts) == 1
    assert conflict_out.conflicts[0].resolution == "kept_remote"
    assert len(remote.entries[bb.id]) == 2
