from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from app.agents.blackboard import SwarmBlackboard
from app.agents.swarm import (
    BugDetectionAgent,
    CodeAnalysisAgent,
    ContributionRecommendationAgent,
    RepositoryResearchAgent,
    ResponseSynthesisAgent,
)
from app.blackboard import (
    ActivityStore,
    AgentBlackboardBridge,
    BlackboardError,
    Entry,
    EntryInput,
    EvidenceReference,
    LocalBlackboardAdapter,
    SupabaseStore,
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
from app.config import get_settings
from app.schemas.models import FileContentResponse, GitHubIssue, RepoMetadata, TreeNode


class NonDedupFakeRemote(BlackboardAdapter):
    """Simulates @iqidis/blackboard-mcp: does NOT deduplicate entries server-side."""

    name = "fake_remote_mcp"
    transport = "fake_stdio"

    def __init__(self, *, offline: bool = False, fail_once: bool = False, fail_signal: bool = False) -> None:
        self.offline = offline
        self.fail_once = fail_once
        self.fail_signal = fail_signal
        self.docs: Dict[str, List[Document]] = {}
        self.entries: Dict[str, List[Entry]] = {}
        self.signals: Dict[str, List[Signal]] = {}
        self.add_entries_calls = 0

    def _check_online(self) -> None:
        if self.offline:
            raise BlackboardError("Remote MCP offline", code="transport_closed", retryable=True)
        if self.fail_once:
            self.fail_once = False
            raise BlackboardError("Transient timeout", code="timeout", retryable=True)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(adapter=self.name, connected=not self.offline, available=not self.offline, status="connected" if not self.offline else "disconnected", transport=self.transport)

    async def list_blackboards(self) -> List[BlackboardListItem]:
        self._check_online()
        return []

    async def create_blackboard(self, task: str, metadata: Dict[str, Any] | None = None) -> Blackboard:
        self._check_online()
        return Blackboard(id="remote-1", task=task, metadata=metadata or {}, adapter=self.name)

    async def get_state(self, blackboard_id: str, *, entry_status: str = "active,disputed", max_entries: int = 100) -> Blackboard:
        self._check_online()
        return Blackboard(
            id=blackboard_id,
            task="Fake remote",
            entries=list(self.entries.get(blackboard_id, []))[:max_entries],
            signals=list(self.signals.get(blackboard_id, [])),
            documents=list(self.docs.get(blackboard_id, [])),
            adapter=self.name,
        )

    async def add_document(self, blackboard_id: str, name: str, text: str, sections: List[str] | None = None) -> Document:
        self._check_online()
        doc = Document(id=f"doc_{len(self.docs.get(blackboard_id, [])) + 1}", name=name, text=text, sections=sections or [])
        self.docs.setdefault(blackboard_id, []).append(doc)
        return doc

    async def add_entries(self, blackboard_id: str, entries: List[EntryInput], *, worker_id: str = "agent") -> AddEntriesResult:
        self._check_online()
        self.add_entries_calls += 1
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
                # Intentionally omit content_hash to mirror @iqidis/blackboard-mcp behavior
                content_hash=None,
                created_at="2026-12-30T00:00:00+00:00",
            )
            bucket.append(e)
            created.append(e)
        return AddEntriesResult(created_entries=created)

    async def add_signal(self, blackboard_id: str, signal_type: SignalType, content: str, *, priority: SignalPriority = "medium", origin_entry: str | None = None) -> AddSignalResult:
        self._check_online()
        if self.fail_signal:
            raise BlackboardError("Signal write rejected", code="tool_error", retryable=False)
        bucket = self.signals.setdefault(blackboard_id, [])
        if any(s.content.lower() == content.lower() for s in bucket):
            return AddSignalResult(deduped=True)
        sig = Signal(id=f"s{len(bucket) + 1}", type=signal_type, content=content, priority=priority, origin_entry=origin_entry or "")
        bucket.append(sig)
        return AddSignalResult(signal=sig, deduped=False)

    async def search(self, blackboard_id: str, query: str, *, max_results: int = 20, context_chars: int = 500) -> SearchResult:
        self._check_online()
        return SearchResult(query=query)

    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        self._check_online()
        return SynthesisPacket(task="Fake remote", must_include_entries=list(self.entries.get(blackboard_id, [])), open_signals=list(self.signals.get(blackboard_id, [])))

    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        self._check_online()
        return ConvergenceReport(converged=True)

    async def snapshot(self, blackboard_id: str, *, label: str | None = None) -> SnapshotInfo:
        self._check_online()
        return SnapshotInfo(path="/tmp/fake.json", blackboard_id=blackboard_id, label=label)

    async def mark_read(self, blackboard_id: str, doc_id: str, sections: List[str] | None = None) -> Document:
        self._check_online()
        return Document(id=doc_id, name="doc", read_status="fully_read")

    async def iterate(self, blackboard_id: str, *, expire_stale: bool = True) -> IterateResult:
        self._check_online()
        return IterateResult(iteration=1)


def _sample_repo():
    meta = RepoMetadata(
        repo_key="acme/repomind-test",
        owner="acme",
        name="repomind-test",
        full_name="acme/repomind-test",
        url="https://github.com/acme/repomind-test",
        language="Python",
    )
    tree = [
        TreeNode(path="backend/app/main.py", name="main.py", type="blob"),
        TreeNode(path="README.md", name="README.md", type="blob"),
    ]
    file_obj = FileContentResponse(
        repo_key="acme/repomind-test",
        path="backend/app/main.py",
        name="main.py",
        sha="deadbeef1234",
        size=180,
        language="python",
        content='import os\ndef run():\n    return eval("1+1")\n',
        html_url="https://github.com/acme/repomind-test/blob/main/backend/app/main.py",
        lines=3,
        functions=["run"],
    )
    issues = [
        GitHubIssue(
            number=42,
            title="Add CI workflow",
            state="open",
            html_url="https://github.com/acme/repomind-test/issues/42",
            labels=["good first issue"],
            is_beginner_friendly=True,
            difficulty="good-first",
        )
    ]
    return meta, tree, file_obj, issues


@pytest.mark.asyncio
async def test_all_five_agents_share_context_and_persist_executions(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    get_settings.cache_clear()
    try:
        local = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
        remote = NonDedupFakeRemote()
        sync = SyncManager(local, remote, state_dir=tmp_path / "sync")
        activity = ActivityStore(tmp_path / "activity.json")
        bb_unified = await local.create_blackboard("Five-Agent Test")
        bridge = AgentBlackboardBridge(
            blackboard_id=bb_unified.id,
            adapter=local,
            sync_manager=sync,
            activity_store=activity,
        )

        swarm_bb = SwarmBlackboard("acme/repomind-test")
        meta, tree, file_obj, issues = _sample_repo()

        # 1. Research agent (empty README triggers missing-doc gap)
        await RepositoryResearchAgent().run(swarm_bb, meta, tree, "", unified_bridge=bridge)
        # 2. CodeAnalysis agent + cached repeat
        await CodeAnalysisAgent().run(swarm_bb, file_obj, "beginner", unified_bridge=bridge)
        _, _, cached_flag, _ = await CodeAnalysisAgent().run(swarm_bb, file_obj, "beginner", unified_bridge=bridge)
        assert cached_flag is True
        # 3. BugDetection agent (static eval() -> high severity -> signal)
        findings, _, _, _ = await BugDetectionAgent().run(swarm_bb, file_obj, unified_bridge=bridge)
        assert any(f.verification_status == "verified_static" and f.severity == "high" for f in findings)
        # 4. ContributionRecommendation agent (real GitHub issue URL preserved)
        await ContributionRecommendationAgent().run(swarm_bb, meta, tree, issues, unified_bridge=bridge)
        # 5. ResponseSynthesis agent reads prior facts/suggestions/signals
        reply, _, _, _, _, trace, _ = await ResponseSynthesisAgent().run(
            swarm_bb, meta, "Summarize architecture and bugs", [file_obj], [], unified_bridge=bridge
        )

        assert "Shared Blackboard Context" in reply
        assert "Confirmed facts" in reply
        assert any("UnifiedBlackboard:" in line for line in trace)

        # Verify persisted entries & signals locally and remotely
        state = await local.get_state(bb_unified.id)
        assert any(e.type == "gap" and "README" in e.content for e in state.entries)
        assert any(e.source and e.source.source_file == "backend/app/main.py" and e.source.source_sha == "deadbeef1234" for e in state.entries)
        assert any("https://github.com/acme/repomind-test/issues/42" in e.content for e in state.entries)
        assert any(s.priority == "high" and "main.py" in s.content for s in state.signals)

        # Verify activity log persisted all executions
        logged = activity.read(limit=20)
        agents_seen = {r.agent for r in logged}
        assert agents_seen == {
            "RepositoryResearchAgent",
            "CodeAnalysisAgent",
            "BugDetectionAgent",
            "ContributionRecommendationAgent",
            "ResponseSynthesisAgent",
        }
        assert any(r.status == "cached" and r.agent == "CodeAnalysisAgent" for r in logged)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_all_five_agents_work_without_blackboard_connection(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    get_settings.cache_clear()
    try:
        swarm_bb = SwarmBlackboard("acme/repomind-test")
        meta, tree, file_obj, issues = _sample_repo()
        # No unified_bridge at all
        stats, arch, brief, _, _ = await RepositoryResearchAgent().run(swarm_bb, meta, tree, "# Demo")
        assert stats["total_files"] == 2 and arch.pattern and brief
        exp, _, _, _ = await CodeAnalysisAgent().run(swarm_bb, file_obj, "advanced")
        assert exp["purpose"]
        findings, _, _, _ = await BugDetectionAgent().run(swarm_bb, file_obj)
        assert len(findings) >= 1
        ideas, roadmap, _, _ = await ContributionRecommendationAgent().run(swarm_bb, meta, tree, issues)
        assert ideas and roadmap
        reply, sources, _, _, _, _, _ = await ResponseSynthesisAgent().run(swarm_bb, meta, "Overview?", [file_obj], [])
        assert reply and sources
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_sync_manager_dedup_conflict_offline_recovery_and_partial_failure(tmp_path: Path):
    local = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
    remote = NonDedupFakeRemote()
    sync = SyncManager(local, remote, state_dir=tmp_path / "sync", max_retries=1, backoff_seconds=0.01)
    bb = await local.create_blackboard("Sync Test")

    # 1. Client-side deduplication prevents duplicate remote writes even though remote doesn't dedup
    entry = EntryInput(
        type="observation",
        label="Backend stack",
        content="Uses FastAPI.",
        source=EvidenceReference(source_file="backend/app/main.py"),
        confidence=0.9,
        external_id="repo:stack",
    )
    out1 = await sync.write_entries(bb.id, [entry], worker_id="test")
    out2 = await sync.write_entries(bb.id, [entry], worker_id="test")
    assert out1.status == "synced" and out1.synced_entries == 1
    assert out2.skipped_duplicates == 1 and out2.synced_entries == 0
    assert len(remote.entries[bb.id]) == 1

    # 2. Stale-vs-new conflict protection (remote timestamp newer -> kept_remote)
    remote.entries[bb.id][0].updated_at = "2099-01-01T00:00:00+00:00"
    stale_local = EntryInput(
        type="observation",
        label="Backend stack",
        content="Uses older framework.",
        source=EvidenceReference(source_file="backend/app/main.py"),
        confidence=0.5,
        external_id="repo:stack",
        metadata={"updated_at": "2020-01-01T00:00:00+00:00"},
    )
    out_conflict = await sync.write_entries(bb.id, [stale_local], worker_id="test")
    assert out_conflict.status == "partial"
    assert len(out_conflict.conflicts) == 1
    assert out_conflict.conflicts[0].resolution == "kept_remote"
    assert len(remote.entries[bb.id]) == 1  # Never overwritten!

    # 3. Offline fallback & persistent pending queue across restart
    remote.offline = True
    offline_entry = EntryInput(
        type="analysis",
        label="Offline analysis",
        content="Recorded while remote MCP was offline.",
        confidence=0.8,
        external_id="repo:offline-1",
    )
    out_off = await sync.write_entries(bb.id, [offline_entry], worker_id="test")
    assert out_off.status == "failed" and out_off.remaining_pending == 1
    out_sig_off = await sync.write_signal(bb.id, "question", "Check offline?", priority="medium")
    assert out_sig_off.status == "failed" and out_sig_off.remaining_pending == 2

    # Local state MUST already contain the offline entry
    local_state = await local.get_state(bb.id)
    assert any(e.external_id == "repo:offline-1" for e in local_state.entries)

    # Simulate restart by creating a brand-new SyncManager pointing at the same state_dir
    remote.offline = False
    remote.fail_signal = True  # Force partial failure on signal while entry succeeds
    restarted = SyncManager(local, remote, state_dir=tmp_path / "sync", max_retries=1, backoff_seconds=0.01)
    flush_partial = await restarted.flush_pending()
    assert flush_partial.status == "partial"
    assert flush_partial.synced_entries == 1
    assert flush_partial.failed_ops == 1
    assert flush_partial.remaining_pending == 1

    # Now resolve signal failure and finish flushing
    remote.fail_signal = False
    flush_done = await restarted.flush_pending()
    assert flush_done.status == "synced"
    assert flush_done.remaining_pending == 0


@pytest.mark.asyncio
async def test_supabase_round_trip_hydration_restart_and_error_handling(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "bb"))
    get_settings.cache_clear()
    try:
        db: Dict[str, Any] = {
            "swarm_blackboards": {},
            "repositories": {},
            "chat_messages": {},
        }
        secret = "sb_service_secret_token_xyz999"
        calls = {"count": 0, "fail_503_once": False, "auth_fail": False}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["auth_fail"]:
                return httpx.Response(401, text=f"Invalid token {secret}")
            if calls["fail_503_once"]:
                calls["fail_503_once"] = False
                return httpx.Response(503, text="temporarily unavailable")

            path = request.url.path
            if path == "/rest/v1/swarm_blackboards":
                if request.method == "POST":
                    body = json.loads(request.content.decode("utf-8"))
                    db["swarm_blackboards"][body["repo_key"]] = body
                    return httpx.Response(201, json=[body])
                if request.method == "GET":
                    rk = request.url.params.get("repo_key", "").removeprefix("eq.")
                    row = db["swarm_blackboards"].get(rk)
                    return httpx.Response(200, json=[row] if row else [])

            if path == "/rest/v1/repositories":
                if request.method == "POST":
                    body = json.loads(request.content.decode("utf-8"))
                    db["repositories"][body["repo_key"]] = body
                    return httpx.Response(201, json=[body])
                if request.method == "GET":
                    rk = request.url.params.get("repo_key", "").removeprefix("eq.")
                    row = db["repositories"].get(rk)
                    return httpx.Response(200, json=[row] if row else [])

            if path == "/rest/v1/chat_messages":
                if request.method == "POST":
                    body = json.loads(request.content.decode("utf-8"))
                    # ignore-duplicates on primary key id
                    if body["id"] not in db["chat_messages"]:
                        db["chat_messages"][body["id"]] = {**body, "created_at": "2026-12-30T00:00:00Z"}
                    return httpx.Response(201, json=[body])
                if request.method == "GET":
                    rk = request.url.params.get("repo_key", "").removeprefix("eq.")
                    sid = request.url.params.get("session_id", "").removeprefix("eq.")
                    rows = [m for m in db["chat_messages"].values() if m["repo_key"] == rk and m["session_id"] == sid]
                    return httpx.Response(200, json=rows)

            return httpx.Response(404, text="not found")

        store = SupabaseStore(
            supabase_url="https://demo.supabase.co",
            service_role_key=secret,
            max_retries=2,
            backoff_seconds=0.01,
            transport=httpx.MockTransport(handler),
        )

        # 1. Write blackboard & save locally, retry succeeds on transient 503
        bb1 = SwarmBlackboard("acme/cloud", supabase_store=store)
        bb1.next_iteration()
        bb1.add_record("observation", "ResearchAgent", "Indexed 42 files", verification_status="verified_static")
        bb1.store_explanation("app.py", "sha1", "beginner", None, {"purpose": "ok"})
        bb1.save()
        calls["fail_503_once"] = True
        synced = await bb1.sync_to_supabase(store=store)
        assert synced is True and bb1.sync_status == "synced"

        # 2. Simulate backend restart with missing local JSON -> hydrate restores exact state
        bb1.file_path.unlink()
        assert not bb1.file_path.exists()
        bb_restarted = SwarmBlackboard("acme/cloud", supabase_store=store)
        assert bb_restarted.iteration == 0
        hydrated, err = await bb_restarted.hydrate_from_supabase(store=store)
        assert hydrated is True and err is None
        assert bb_restarted.iteration == 1
        assert len(bb_restarted.records) == 1
        assert bb_restarted.get_cached_explanation("app.py", "sha1", "beginner", None) is not None
        assert bb_restarted.file_path.exists()

        # 3. Refuse stale local overwrite when remote is newer
        db["swarm_blackboards"]["acme/cloud"]["updated_at"] = "2099-01-01T00:00:00+00:00"
        stale_bb = SwarmBlackboard("acme/cloud", supabase_store=store)
        stale_bb.updated_at = "2020-01-01T00:00:00+00:00"
        assert await stale_bb.sync_to_supabase(store=store) is False
        assert stale_bb.sync_status == "conflict_remote_newer"

        # 4. Auth failure surfaces error cleanly with secret redacted and NO retry loop
        calls["auth_fail"] = True
        before = calls["count"]
        err_bb = SwarmBlackboard("acme/authfail", supabase_store=store)
        ok_auth = await err_bb.sync_to_supabase(store=store, guard_remote_newer=False)
        assert ok_auth is False
        assert err_bb.last_sync_error is not None
        assert secret not in err_bb.last_sync_error
        assert calls["count"] == before + 1
        calls["auth_fail"] = False

        # 5. repositories & chat_messages round-trip with deduplication
        repo_up = await store.upsert_repository(
            repo_key="acme/cloud", owner="acme", name="cloud", url="https://github.com/acme/cloud", readme="# Cloud"
        )
        assert repo_up.ok is True
        repo_get = await store.fetch_repository("acme/cloud")
        assert repo_get.ok is True and repo_get.data["readme"] == "# Cloud"

        m1 = await store.insert_chat_message(repo_key="acme/cloud", session_id="s1", role="user", content="Hello?")
        m2 = await store.insert_chat_message(repo_key="acme/cloud", session_id="s1", role="user", content="Hello?")
        assert m1.ok is True and m2.ok is True
        msgs = await store.fetch_chat_messages("acme/cloud", "s1")
        assert msgs.ok is True and len(msgs.data) == 1
    finally:
        get_settings.cache_clear()
