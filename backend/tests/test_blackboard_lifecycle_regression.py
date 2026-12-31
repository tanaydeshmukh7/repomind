from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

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
from app.blackboard.service import BlackboardService, get_blackboard_service, reset_blackboard_service
from app.config import get_settings
from app.schemas.models import FileContentResponse, GitHubIssue, RepoMetadata, TreeNode

TARGET_REPOS = [
    ("pallets", "flask", "Python", "src/flask/app.py"),
    ("octocat", "hello-world", "Text", "README"),
    ("fmtlib", "fmt", "C++", "include/fmt/core.h"),
    ("google", "gson", "Java", "gson/src/main/java/com/google/gson/Gson.java"),
    ("tanaydeshmukh7", "breathwise", "TypeScript", "src/App.tsx"),
]


class StrictMcpSimulator(BlackboardAdapter):
    """
    Simulates @iqidis/blackboard-mcp strictly:
    - Rejects slug IDs with `Blackboard not found` (only random server-created IDs exist).
    - Supports toggling offline mode and simulating accidental board deletion.
    - Does NOT deduplicate server-side.
    """

    name = "strict_mcp_sim"
    transport = "fake_stdio"

    def __init__(self) -> None:
        self.offline = False
        self.boards: Dict[str, Dict[str, Any]] = {}
        self._seq = 0

    def _guard(self) -> None:
        if self.offline:
            raise BlackboardError("Remote MCP offline", code="transport_closed", retryable=True)

    def _require(self, bb_id: str) -> Dict[str, Any]:
        self._guard()
        if bb_id not in self.boards:
            raise BlackboardError("Blackboard not found", code="not_found", retryable=False)
        return self.boards[bb_id]

    async def health(self) -> AdapterHealth:
        return AdapterHealth(
            adapter=self.name,
            connected=not self.offline,
            available=not self.offline,
            status="connected" if not self.offline else "disconnected",
            transport=self.transport,
            tool_count=14,
        )

    async def list_blackboards(self) -> List[BlackboardListItem]:
        self._guard()
        return [
            BlackboardListItem(
                blackboard_id=bid,
                task=b["task"],
                entries=len(b["entries"]),
                open_signals=len(b["signals"]),
                documents=[d.name for d in b["docs"]],
                adapter=self.name,
            )
            for bid, b in self.boards.items()
        ]

    async def create_blackboard(self, task: str, metadata: Dict[str, Any] | None = None) -> Blackboard:
        self._guard()
        self._seq += 1
        bid = f"bb{self._seq:06d}"
        self.boards[bid] = {"task": task, "metadata": metadata or {}, "docs": [], "entries": [], "signals": []}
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
                tags=item.tags,
                verification_status=item.verification_status,
                external_id=item.external_id,
                metadata=dict(item.metadata),
            )
            b["entries"].append(e)
            created.append(e)
        return AddEntriesResult(created_entries=created)

    async def add_signal(self, blackboard_id: str, signal_type: SignalType, content: str, *, priority: SignalPriority = "medium", origin_entry: str | None = None) -> AddSignalResult:
        b = self._require(blackboard_id)
        sig = Signal(id=f"s{len(b['signals']) + 1}", type=signal_type, content=content, priority=priority, origin_entry=origin_entry or "")
        b["signals"].append(sig)
        return AddSignalResult(signal=sig, deduped=False)

    async def search(self, blackboard_id: str, query: str, *, max_results: int = 20, context_chars: int = 500) -> SearchResult:
        return SearchResult(query=query)

    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        return SynthesisPacket(task="strict-sim")

    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        return ConvergenceReport(converged=True)

    async def snapshot(self, blackboard_id: str, *, label: str | None = None) -> SnapshotInfo:
        return SnapshotInfo(path="/tmp/sim.json", blackboard_id=blackboard_id, label=label)

    async def mark_read(self, blackboard_id: str, doc_id: str, sections: List[str] | None = None) -> Document:
        return Document(id=doc_id, name="doc", read_status="fully_read")

    async def iterate(self, blackboard_id: str, *, expire_stale: bool = True) -> IterateResult:
        return IterateResult(iteration=1)


def _make_service(tmp_path: Path, remote: StrictMcpSimulator) -> BlackboardService:
    svc = BlackboardService()
    svc.local = LocalBlackboardAdapter(store_dir=tmp_path / "unified", legacy_dir=tmp_path / "legacy")
    svc.mcp = remote  # type: ignore[assignment]
    svc.registry.local = svc.local
    svc.registry.mcp = remote  # type: ignore[assignment]
    svc.sync_manager = SyncManager(
        local=svc.local,
        remote=remote,
        state_dir=tmp_path / "unified" / "_sync",
        mode="local",
        max_retries=1,
        backoff_seconds=0.01,
    )
    svc.activity_store = ActivityStore(tmp_path / "unified" / "_sync" / "activity_log.json")
    return svc


def _repo_fixture(owner: str, repo: str, lang: str, primary_file: str):
    key = f"{owner}/{repo}".lower()
    meta = RepoMetadata(
        repo_key=key,
        owner=owner,
        name=repo,
        full_name=f"{owner}/{repo}",
        url=f"https://github.com/{owner}/{repo}",
        language=lang,
    )
    tree = [
        TreeNode(path=primary_file, name=Path(primary_file).name, type="blob"),
        TreeNode(path="README.md", name="README.md", type="blob"),
    ]
    file_obj = FileContentResponse(
        repo_key=key,
        path=primary_file,
        name=Path(primary_file).name,
        sha=f"sha{abs(hash(key)) % 100000:05d}",
        size=100,
        language=lang.lower(),
        content=f"// {owner}/{repo} entry point\ndef run(): return eval('1+1')\n",
        html_url=f"https://github.com/{owner}/{repo}/blob/main/{primary_file}",
        lines=2,
        functions=["run"],
    )
    issues = [
        GitHubIssue(
            number=1,
            title=f"Improve docs for {repo}",
            state="open",
            html_url=f"https://github.com/{owner}/{repo}/issues/1",
            labels=["good first issue"],
            is_beginner_friendly=True,
            difficulty="good-first",
        )
    ]
    return meta, tree, file_obj, issues


@pytest.mark.asyncio
async def test_no_false_synced_when_local_dedup_hits_while_remote_missing(tmp_path: Path):
    """
    Regression for the exact `11:30:14.188 failed -> 11:30:14.255 synced` bug:
    when run 1 fails remote sync, run 2 MUST NOT falsely return `synced` just because
    the entries already exist in the local JSON cache.
    """
    local = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
    remote = StrictMcpSimulator()
    remote.offline = True
    sync = SyncManager(local, remote, state_dir=tmp_path / "sync", max_retries=0, backoff_seconds=0.01)

    entry = EntryInput(
        type="strategy",
        label="Contrib: Add tests",
        content="Add unit tests for breathwise.",
        confidence=0.7,
        external_id="tanaydeshmukh7/breathwise:contrib:add-tests",
        metadata={"repo_key": "tanaydeshmukh7/breathwise"},
    )

    out1 = await sync.write_entries("repo-tanaydeshmukh7__breathwise", [entry], worker_id="ContributionRecommendationAgent")
    assert out1.status == "failed"

    # Re-run while STILL offline -> must remain failed, NEVER fake synced!
    out2 = await sync.write_entries("repo-tanaydeshmukh7__breathwise", [entry], worker_id="ContributionRecommendationAgent")
    assert out2.status == "failed"

    # Bring remote back online (even without calling flush_pending) -> auto-creates board, pushes, verifies!
    remote.offline = False
    out3 = await sync.write_entries("repo-tanaydeshmukh7__breathwise", [entry], worker_id="ContributionRecommendationAgent")
    assert out3.status == "synced"
    assert out3.synced_entries == 1
    assert sync.active_blackboard_id in remote.boards
    assert len(remote.boards[sync.active_blackboard_id]["entries"]) == 1


@pytest.mark.asyncio
async def test_all_five_repos_concurrent_and_sequential_session_lifecycle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.delenv("BLACKBOARD_DEFAULT_ID", raising=False)
    get_settings.cache_clear()
    reset_blackboard_service()

    try:
        remote = StrictMcpSimulator()
        svc = _make_service(tmp_path, remote)

        # 1. Analyze all 5 repositories CONCURRENTLY
        async def analyze_one(owner: str, repo: str, lang: str, primary: str):
            meta, tree, file_obj, _ = _repo_fixture(owner, repo, lang, primary)
            sid = f"session-{owner}-{repo}"
            bridge = await svc.build_bridge(meta.repo_key, session_id=sid)
            bb = SwarmBlackboard(meta.repo_key)
            await RepositoryResearchAgent().run(
                bb, meta, tree, f"# {meta.full_name}\nOverview.", unified_bridge=bridge
            )
            bb.save()
            return meta.repo_key, bridge, file_obj

        results = await asyncio.gather(*(analyze_one(*r) for r in TARGET_REPOS))
        assert len(results) == 5
        # Only one remote workspace board created (no duplicate race!)
        assert len(remote.boards) == 1

        # Verify every single repo has its own isolated local unified blackboard with ONLY its own entries
        for repo_key, bridge, _ in results:
            local_state = await svc.local.get_state(bridge.blackboard_id or "", max_entries=100)
            assert local_state.entries, f"Expected persisted entries for {repo_key}"
            for e in local_state.entries:
                assert e.metadata.get("repo_key") == repo_key

        # 2. Sequential multi-agent session on pallets/flask and tanaydeshmukh7/breathwise
        for owner, repo, lang, primary in (TARGET_REPOS[0], TARGET_REPOS[4]):
            meta, tree, file_obj, issues = _repo_fixture(owner, repo, lang, primary)
            sid = f"seq-{owner}-{repo}"
            bridge = await svc.build_bridge(meta.repo_key, session_id=sid)
            bb = SwarmBlackboard(meta.repo_key)

            await CodeAnalysisAgent().run(bb, file_obj, "beginner", unified_bridge=bridge)
            await BugDetectionAgent().run(bb, file_obj, unified_bridge=bridge)
            await ContributionRecommendationAgent().run(bb, meta, tree, issues, unified_bridge=bridge)
            reply, _, _, _, _, trace, _ = await ResponseSynthesisAgent().run(
                bb, meta, f"How does {repo} work?", [file_obj], [], unified_bridge=bridge
            )
            bb.save()
            assert "Shared Blackboard Context" in reply
            assert any("UnifiedBlackboard:" in line for line in trace)

            # Verify session_id recorded on all sequential executions
            execs = [ex for ex in svc.activity_store.read(limit=200) if ex.session_id == sid]
            assert {ex.agent for ex in execs} == {
                "CodeAnalysisAgent",
                "BugDetectionAgent",
                "ContributionRecommendationAgent",
                "ResponseSynthesisAgent",
            }
            assert all(ex.sync_status == "synced" and ex.error is None for ex in execs)

        # 3. Verify zero failed executions across all 5 repos
        all_execs = svc.activity_store.read(limit=200)
        assert len(all_execs) == 5 + 8
        assert all(ex.status == "completed" and ex.sync_status == "synced" for ex in all_execs)
        assert all(ex.error is None for ex in all_execs)

        # 4. Simulate remote board accidental deletion -> next run recovers cleanly!
        remote.boards.clear()
        meta, tree, file_obj, issues = _repo_fixture(*TARGET_REPOS[2])  # fmtlib/fmt
        bridge_recovered = await svc.build_bridge(meta.repo_key, session_id="recover-fmt")
        assert bridge_recovered.remote_blackboard_id in remote.boards
        bb_fmt = SwarmBlackboard(meta.repo_key)
        await ContributionRecommendationAgent().run(bb_fmt, meta, tree, issues, unified_bridge=bridge_recovered)
        rec_execs = [ex for ex in svc.activity_store.read(limit=200) if ex.session_id == "recover-fmt"]
        assert len(rec_execs) == 1
        assert rec_execs[0].sync_status == "synced"
        assert rec_execs[0].error is None

        # 5. Simulate backend restart: fresh service reloads sync metadata, repo map, and audit trail
        active_after_recovery = bridge_recovered.remote_blackboard_id
        restarted = _make_service(tmp_path, remote)
        assert restarted.sync_manager.active_blackboard_id == active_after_recovery
        assert restarted.sync_manager.repo_blackboard_map.get("fmtlib/fmt") == active_after_recovery
        assert len(restarted.activity_store.read(limit=200)) == len(all_execs) + 1
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()


@pytest.mark.asyncio
async def test_bridge_filters_foreign_repo_entries_from_shared_context(tmp_path: Path):
    """Cross-repository isolation guard inside AgentBlackboardBridge."""
    local = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
    remote = StrictMcpSimulator()
    sync = SyncManager(local, remote, state_dir=tmp_path / "sync")
    bb_id = "shared-test"
    await sync._ensure_local_blackboard(bb_id)
    await local.add_entries(
        bb_id,
        [
            EntryInput(
                type="observation",
                label="Flask entry",
                content="Python web microframework",
                external_id="pallets/flask:research:arch:10",
                metadata={"repo_key": "pallets/flask"},
            ),
            EntryInput(
                type="observation",
                label="Gson entry",
                content="Java JSON serializer",
                external_id="google/gson:research:arch:20",
                metadata={"repo_key": "google/gson"},
            ),
        ],
    )
    from app.blackboard.agent_bridge import AgentBlackboardBridge
    flask_bridge = AgentBlackboardBridge(blackboard_id=bb_id, adapter=local, repo_key="pallets/flask")
    ctx = await flask_bridge.read_context()
    assert ctx is not None
    assert len(ctx.entries) == 1
    assert ctx.entries[0].metadata["repo_key"] == "pallets/flask"

    syn = await flask_bridge.read_synthesis()
    assert syn is not None
    assert len(syn.must_include_entries) == 1
    assert syn.must_include_entries[0].metadata["repo_key"] == "pallets/flask"
