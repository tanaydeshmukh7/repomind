from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from app.ai import get_integration_status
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
    AgentExecution,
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
from app.blackboard.service import get_blackboard_service, reset_blackboard_service
from app.config import get_settings
from app.irys_swarms_runtime import reset_irys_swarms_runtime
from app.main import app


class AutoInitRemote(BlackboardAdapter):
    """Remote MCP simulator that only accepts random generated board IDs from create_blackboard."""

    name = "auto_init_remote"
    transport = "fake_stdio"

    def __init__(self) -> None:
        self.boards: Dict[str, Dict[str, Any]] = {}
        self.created_count = 0

    def _require(self, bb_id: str) -> Dict[str, Any]:
        if bb_id not in self.boards:
            raise BlackboardError("Blackboard not found", code="not_found", retryable=False)
        return self.boards[bb_id]

    async def health(self) -> AdapterHealth:
        return AdapterHealth(
            adapter=self.name,
            connected=True,
            available=True,
            status="connected",
            transport=self.transport,
            tool_count=14,
        )

    async def list_blackboards(self) -> List[BlackboardListItem]:
        return [
            BlackboardListItem(
                blackboard_id=bid,
                task=b["task"],
                entries=len(b["entries"]),
                open_signals=len(b["signals"]),
                adapter=self.name,
            )
            for bid, b in self.boards.items()
        ]

    async def create_blackboard(self, task: str, metadata: Dict[str, Any] | None = None) -> Blackboard:
        self.created_count += 1
        bid = f"srv{self.created_count:05d}"
        self.boards[bid] = {"task": task, "docs": [], "entries": [], "signals": [], "metadata": metadata or {}}
        return Blackboard(id=bid, task=task, metadata=metadata or {}, adapter=self.name)

    async def get_state(self, blackboard_id: str, *, entry_status: str = "active,disputed", max_entries: int = 100) -> Blackboard:
        b = self._require(blackboard_id)
        return Blackboard(
            id=blackboard_id,
            task=b["task"],
            entries=list(b["entries"])[:max_entries],
            signals=list(b["signals"]),
            documents=list(b["docs"]),
            adapter=self.name,
        )

    async def add_document(self, blackboard_id: str, name: str, text: str, sections: List[str] | None = None) -> Document:
        b = self._require(blackboard_id)
        doc = Document(id=f"doc_{len(b['docs']) + 1}", name=name, text=text, sections=sections or [])
        b["docs"].append(doc)
        return doc

    async def add_entries(self, blackboard_id: str, entries: List[EntryInput], *, worker_id: str = "agent") -> AddEntriesResult:
        b = self._require(blackboard_id)
        created: List[Entry] = []
        for item in entries:
            e = Entry(
                id=f"e{len(b['entries']) + 1}",
                type=item.type,
                label=item.label,
                content=item.content,
                source=item.source,
                confidence=item.confidence,
                worker_id=worker_id,
            )
            b["entries"].append(e)
            created.append(e)
        return AddEntriesResult(created_entries=created)

    async def add_signal(self, blackboard_id: str, signal_type: SignalType, content: str, *, priority: SignalPriority = "medium", origin_entry: str | None = None) -> AddSignalResult:
        b = self._require(blackboard_id)
        sig = Signal(id=f"s{len(b['signals']) + 1}", type=signal_type, content=content, priority=priority)
        b["signals"].append(sig)
        return AddSignalResult(signal=sig, deduped=False)

    async def search(self, blackboard_id: str, query: str, *, max_results: int = 20, context_chars: int = 500) -> SearchResult:
        return SearchResult(query=query)

    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        return SynthesisPacket(task="demo")

    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        return ConvergenceReport(converged=True)

    async def snapshot(self, blackboard_id: str, *, label: str | None = None) -> SnapshotInfo:
        return SnapshotInfo(path="/tmp/snap.json", blackboard_id=blackboard_id, label=label)

    async def mark_read(self, blackboard_id: str, doc_id: str, sections: List[str] | None = None) -> Document:
        return Document(id=doc_id, name="doc", read_status="fully_read")

    async def iterate(self, blackboard_id: str, *, expire_stale: bool = True) -> IterateResult:
        return IterateResult(iteration=1)


@pytest.mark.asyncio
async def test_sync_manager_auto_initializes_missing_remote_and_local_board(tmp_path: Path):
    local = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
    remote = AutoInitRemote()
    sync = SyncManager(local, remote, state_dir=tmp_path / "sync", max_retries=0, backoff_seconds=0.01)

    # Write directly using a repo-slug ID that does NOT exist locally OR remotely yet
    outcome = await sync.write_entries(
        "repo-pallets__flask",
        [
            EntryInput(
                type="observation",
                label="Stack check",
                content="Flask uses Werkzeug and Jinja2.",
                source=EvidenceReference(source_file="pyproject.toml"),
                confidence=0.9,
            )
        ],
        worker_id="RepositoryResearchAgent",
    )
    assert outcome.status == "synced"
    assert outcome.synced_entries == 1
    assert outcome.remaining_pending == 0
    assert remote.created_count == 1
    assert sync.active_blackboard_id == "srv00001"
    assert len(remote.boards["srv00001"]["entries"]) == 1

    # Second write reuses the auto-created board without creating another
    doc_id, doc_out = await sync.write_document("repo-octocat__hello-world", "README.md", "# Hello")
    assert doc_id
    assert doc_out.status == "synced"
    assert remote.created_count == 1

    # Signal write also succeeds against the reused board
    sig_out = await sync.write_signal("repo-octocat__hello-world", "question", "Need tests?", priority="medium")
    assert sig_out.status == "synced"
    assert len(remote.boards["srv00001"]["signals"]) == 1


@pytest.mark.asyncio
async def test_resync_endpoint_reconciles_failed_activity_and_reports_last_completed(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("BLACKBOARD_MCP_ENABLED", "false")
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("REPO_MIND_MODE", "local")
    get_settings.cache_clear()
    reset_blackboard_service()
    reset_irys_swarms_runtime()

    try:
        svc = get_blackboard_service()
        # Seed historical failed execution + warning log + newer completed execution
        svc.activity_store.append(
            AgentExecution(
                execution_id="exec-old-fail",
                agent="ContributionRecommendationAgent",
                repo_key="tanaydeshmukh7/breathwise",
                blackboard_id="repo-tanaydeshmukh7__breathwise",
                operation="contributions",
                status="completed",
                findings_count=4,
                persisted=True,
                sync_status="failed",
                provider="local",
                error="Blackboard not found",
                started_at="2026-12-30T11:30:14+00:00",
                finished_at="2026-12-30T11:30:14.1+00:00",
                duration_ms=80.0,
            )
        )
        svc.activity_store.append(
            AgentExecution(
                execution_id="exec-latest-ok",
                agent="RepositoryResearchAgent",
                repo_key="pallets/flask",
                blackboard_id="repo-pallets__flask",
                operation="analyze_repository",
                status="completed",
                findings_count=2,
                persisted=True,
                sync_status="synced",
                provider="local",
                error=None,
                started_at="2026-12-31T10:00:00+00:00",
                finished_at="2026-12-31T10:00:01+00:00",
                duration_ms=15.0,
            )
        )
        svc.sync_manager._log(
            "warning",
            "entries_queued_offline",
            "repo-tanaydeshmukh7__breathwise",
            "Queued 2 entry/entries (failed): Blackboard not found",
        )
        svc.sync_manager.failed_ops = 1
        svc.sync_manager._persist_state()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            st = await client.get("/api/blackboard/status?probe_mcp=false")
            assert st.status_code == 200
            st_data = st.json()
            assert st_data["irys_stateful_swarms"]["last_completed_execution_at"] == "2026-12-31T10:00:01+00:00"
            assert st_data["irys_stateful_swarms"]["last_completed_execution_agent"] == "RepositoryResearchAgent"

            act_before = (await client.get("/api/blackboard/activity")).json()
            assert act_before["failed_not_found_count"] == 1
            assert act_before["failed_sync_count"] == 1

            resync = await client.post("/api/blackboard/activity/resync", json={"action": "mark_synced"})
            assert resync.status_code == 200
            r_data = resync.json()
            assert r_data["reconciled_executions"] == 1
            assert r_data["cleared_logs"] == 1
            assert r_data["remaining_failed_executions"] == 0

            act_after = (await client.get("/api/blackboard/activity")).json()
            assert act_after["failed_not_found_count"] == 0
            assert all(ex["sync_status"] == "synced" for ex in act_after["executions"])
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
        reset_irys_swarms_runtime()


def test_integration_status_routes_use_cases_to_active_provider(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-123456")
    monkeypatch.setenv("IRYS_API_KEY", "")
    monkeypatch.setenv("IRYS_API_BASE_URL", "")
    get_settings.cache_clear()
    reset_irys_swarms_runtime()

    try:
        status = get_integration_status()
        assert status.irys_connection_state == "not_configured"
        assert status.irys_details["hosted_irys_optional"] is True
        assert status.irys_details["active_ai_route"] == "Google Gemini"
        ai_ucs = [
            uc
            for uc in status.irys_details["use_cases"]
            if uc["id"] in ("long_context_understanding", "multi_file_analysis", "repository_qa")
        ]
        assert len(ai_ucs) == 3
        for uc in ai_ucs:
            assert uc["routing_status"] == "active_provider"
            assert uc["routing_label"] == "Active (gemini)"
    finally:
        get_settings.cache_clear()
        reset_irys_swarms_runtime()
