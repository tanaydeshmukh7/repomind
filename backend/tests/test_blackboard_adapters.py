from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.blackboard import (
    BlackboardError,
    BlackboardRegistry,
    EntryInput,
    EvidenceReference,
    IrysMcpAdapter,
    LocalBlackboardAdapter,
)

_CACHED_MCP_BIN = (
    Path.home()
    / "AppData"
    / "Local"
    / "npm-cache"
    / "_npx"
    / "2c86995b37fb7f9a"
    / "node_modules"
    / "@iqidis"
    / "blackboard-mcp"
    / "dist"
    / "index.js"
)


class MockMcpTransport:
    """In-memory mock MCP transport validating exact tool names and argument shapes."""

    transport_name = "mock_mcp"

    def __init__(self) -> None:
        self.calls: List[tuple[str, Dict[str, Any]]] = []
        self.closed = False

    async def start(self) -> None:
        return None

    async def list_tools(self) -> List[Dict[str, Any]]:
        names = [
            "bb_list", "bb_create", "bb_get_state", "bb_add_document",
            "bb_add_entries", "bb_add_signal", "bb_mark_read", "bb_search",
            "bb_convergence", "bb_synthesis", "bb_iterate", "bb_snapshot",
            "bb_diagram", "bb_export",
        ]
        return [{"name": n} for n in names]

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        self.calls.append((name, arguments))
        if name == "bb_list":
            return {"blackboards": [{"blackboard_id": "mock1234", "task": "Test task", "entries": 1, "open_signals": 0, "documents": ["README.md"], "entry_types": {"observation": 1}, "iteration": 0, "updated_at": "2026-01-01T00:00:00Z"}]}
        if name == "bb_create":
            return {"blackboard_id": "mock1234", "task": arguments["task"], "summary": {"iteration": 0, "entries_total": 0}}
        if name == "bb_add_document":
            return {"doc_id": "doc_1", "name": arguments["name"], "text_length": len(arguments["text"]), "sections": arguments.get("sections") or ["Intro"], "summary": {}}
        if name == "bb_mark_read":
            return {"doc_id": arguments["doc_id"], "read_status": "fully_read", "sections_read": ["Intro"], "summary": {}}
        if name == "bb_add_entries":
            first = arguments["entries"][0]
            return {
                "created_entries": [{
                    "id": "e1",
                    "type": first["type"],
                    "label": first.get("label"),
                    "content": first["content"],
                    "source": first.get("source"),
                    "confidence": first.get("confidence", 0.7),
                    "status": "active",
                    "worker_id": arguments.get("worker_id", "agent"),
                    "tags": first.get("tags", []),
                    "supports_entries": first.get("supports_entries", []),
                    "contradicts_entries": first.get("contradicts_entries", []),
                    "opens_questions": first.get("opens_questions", []),
                    "iteration_created": 0,
                }],
                "new_signals": [{"id": "s1", "type": "question", "content": "Open Q?", "priority": "medium", "status": "open", "origin_entry": "e1", "iteration_created": 0}],
                "summary": {"entries_total": 1},
            }
        if name == "bb_add_signal":
            return {
                "signal": {"id": "s2", "type": arguments["signal_type"], "content": arguments["content"], "priority": arguments.get("priority", "medium"), "status": "open", "origin_entry": arguments.get("origin_entry", ""), "iteration_created": 0},
                "deduped": False,
                "summary": {"signals_open": 2},
            }
        if name == "bb_get_state":
            return {
                "blackboard_id": arguments["blackboard_id"],
                "task": "Mock task",
                "summary": {"iteration": 1, "entries_total": 1},
                "entries": [{"id": "e1", "type": "observation", "content": "Fact", "confidence": 0.9, "status": "active"}],
                "signals": [{"id": "s1", "type": "question", "content": "Open Q?", "priority": "medium", "status": "open"}],
                "documents": [{"id": "doc_1", "name": "README.md", "sections": ["Intro"], "sections_read": ["Intro"], "read_status": "fully_read"}],
            }
        if name == "bb_search":
            return {"query": arguments["query"], "document_results": [{"doc_id": "doc_1", "name": "README.md", "start": 0, "end": 5, "snippet": "hello"}], "entry_results": [{"entry_id": "e1", "type": "observation", "content": "hello", "confidence": 0.9, "status": "active"}], "total_documents": 1, "total_entries": 1}
        if name == "bb_convergence":
            return {"converged": False, "blockers": ["1 disputed entry/entries"], "critical_signals": [], "high_signals": [], "disputed_entries": [{"id": "e1", "type": "observation", "content": "Disputed", "confidence": 0.5, "status": "disputed"}], "unread_documents": [], "partially_read_documents": [], "summary": {}}
        if name == "bb_synthesis":
            return {"task": "Mock task", "must_include_entries": [{"id": "e1", "type": "observation", "content": "Fact", "confidence": 0.9, "status": "active"}], "disputed_entries": [], "open_signals": [], "documents": [{"name": "README.md", "read_status": "fully_read"}], "summary": {}}
        if name == "bb_snapshot":
            return {"path": "/tmp/snap.json", "summary": {}}
        if name == "bb_iterate":
            return {"iteration": 1, "expired_signals": [], "summary": {"iteration": 1}}
        raise BlackboardError(f"Unexpected tool: {name}")

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_local_adapter_full_workflow_and_semantics(tmp_path: Path):
    adapter = LocalBlackboardAdapter(store_dir=tmp_path / "unified")
    health = await adapter.health()
    assert health.connected is True
    assert health.deployment_status == "ready_local"

    bb = await adapter.create_blackboard("RepoMind Local Test", {"project": "RepoMind"})
    assert bb.id and bb.iteration == 0

    doc = await adapter.add_document(bb.id, "README.md", "# Overview\nFastAPI backend\n\n## Details\nReact frontend")
    assert doc.id == "doc_1"
    assert doc.sections == ["Overview", "Details"]
    assert doc.read_status == "unread"

    # Unread doc blocks convergence
    conv_before = await adapter.convergence(bb.id)
    assert conv_before.converged is False
    assert any("unread" in b for b in conv_before.blockers)

    # Partial then full read tracking
    doc_part = await adapter.mark_read(bb.id, doc.id, ["Overview"])
    assert doc_part.read_status == "partially_read"
    doc_full = await adapter.mark_read(bb.id, doc.id)
    assert doc_full.read_status == "fully_read"

    # Add entry + duplicate detection
    e_in = EntryInput(
        type="observation",
        label="FastAPI backend verified",
        content="Backend uses FastAPI.",
        source=EvidenceReference(document="doc_1", section="Overview", evidence="FastAPI backend", source_file="backend/app/main.py"),
        confidence=0.9,
        tags=["backend"],
        opens_questions=["Is auth enabled?"],
        external_id="repo:backend-framework",
    )
    res1 = await adapter.add_entries(bb.id, [e_in], worker_id="ResearchAgent")
    assert len(res1.created_entries) == 1
    assert len(res1.new_signals) == 1

    res_dup = await adapter.add_entries(bb.id, [e_in], worker_id="ResearchAgent")
    assert len(res_dup.created_entries) == 0
    assert len(res_dup.skipped_duplicates) == 1

    # Contradiction marks both entries disputed & opens resolution signal
    e_contra = EntryInput(
        type="analysis",
        label="Conflicting backend claim",
        content="Backend uses Flask instead.",
        confidence=0.4,
        contradicts_entries=["e1"],
    )
    res_c = await adapter.add_entries(bb.id, [e_contra], worker_id="Reviewer")
    assert res_c.created_entries[0].status == "disputed"
    assert any(s.type == "contradiction_resolution" for s in res_c.new_signals)

    conv_disputed = await adapter.convergence(bb.id)
    assert conv_disputed.converged is False
    assert len(conv_disputed.disputed_entries) == 2

    # Signal deduplication
    s1 = await adapter.add_signal(bb.id, "source_gap", "Missing CI workflow", priority="low")
    s2 = await adapter.add_signal(bb.id, "source_gap", "missing ci workflow", priority="low")
    assert s1.deduped is False and s1.signal is not None
    assert s2.deduped is True and s2.signal is None

    # Search, synthesis, snapshot, iterate (expires stale low/medium signals after 4 iterations)
    sr = await adapter.search(bb.id, "FastAPI")
    assert sr.total_documents >= 1
    assert sr.total_entries >= 1

    syn = await adapter.synthesis(bb.id)
    assert len(syn.disputed_entries) == 2
    assert len(syn.open_signals) >= 2

    snap = await adapter.snapshot(bb.id, label="checkpoint")
    assert Path(snap.path).exists()

    for _ in range(4):
        it = await adapter.iterate(bb.id, expire_stale=True)
    assert it.iteration == 4
    assert any(s.id == s1.signal.id for s in it.expired_signals)

    # Invalid ID rejected
    with pytest.raises(BlackboardError) as exc:
        await adapter.get_state("../escape")
    assert exc.value.code == "invalid_id"


@pytest.mark.asyncio
async def test_local_adapter_reads_legacy_blackboard_without_modifying(tmp_path: Path):
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    sample = {
        "repo_key": "acme/demo",
        "iteration": 2,
        "updated_at": "2026-12-30T00:00:00+00:00",
        "analyzed_files": {"app.py": {"sha": "abc"}},
        "records": [
            {
                "id": "rec-1",
                "kind": "observation",
                "agent": "RepositoryResearchAgent",
                "summary": "Indexed 10 files.",
                "source_file": "app.py",
                "source_sha": "abc1234",
                "verification_status": "verified_static",
                "timestamp": "2026-12-30T00:00:00+00:00",
            }
        ],
        "open_questions": [{"question": "Missing tests?"}],
    }
    legacy_file = legacy_dir / "acme__demo.json"
    original_bytes = json.dumps(sample, indent=2)
    legacy_file.write_text(original_bytes, encoding="utf-8")

    adapter = LocalBlackboardAdapter(store_dir=tmp_path / "unified", legacy_dir=legacy_dir)
    listed = await adapter.list_blackboards()
    assert len(listed) == 1 and listed[0].is_legacy is True and listed[0].blackboard_id == "acme__demo"

    bb = await adapter.get_state("acme__demo")
    assert bb.adapter == "local_legacy_readonly"
    assert len(bb.entries) == 1 and bb.entries[0].source is not None
    assert bb.entries[0].source.source_file == "app.py"
    assert len(bb.signals) == 1
    # Verify legacy file remained byte-for-byte untouched
    assert legacy_file.read_text(encoding="utf-8") == original_bytes


@pytest.mark.asyncio
async def test_mcp_adapter_mock_and_deployed_honesty(tmp_path: Path):
    mock = MockMcpTransport()
    adapter = IrysMcpAdapter(mode="local", transport=mock, project_dir=tmp_path)

    h = await adapter.health()
    assert h.connected is True and h.tool_count == 14 and h.deployment_status == "ready_local"

    items = await adapter.list_blackboards()
    assert len(items) == 1 and items[0].blackboard_id == "mock1234"

    bb = await adapter.create_blackboard("Mock Task", {"env": "test"})
    assert bb.id == "mock1234"
    doc = await adapter.add_document(bb.id, "README.md", "# Intro\nHello")
    assert doc.id == "doc_1"
    marked = await adapter.mark_read(bb.id, doc.id)
    assert marked.read_status == "fully_read"

    added = await adapter.add_entries(
        bb.id,
        [
            EntryInput(
                type="observation",
                label="Grounded fact",
                content="Hello world",
                source=EvidenceReference(document="doc_1", section="Intro", evidence="Hello"),
                confidence=0.92,
                tags=["test"],
                opens_questions=["Open Q?"],
            )
        ],
        worker_id="CodeAnalysisAgent",
    )
    assert added.created_entries[0].confidence == 0.92
    assert added.created_entries[0].source is not None and added.created_entries[0].source.document == "doc_1"
    assert len(added.new_signals) == 1

    sig = await adapter.add_signal(bb.id, "question", "Check edge case?", priority="high", origin_entry="e1")
    assert sig.signal is not None and sig.signal.priority == "high"

    state = await adapter.get_state(bb.id)
    assert len(state.entries) == 1 and len(state.documents) == 1
    assert (await adapter.search(bb.id, "hello")).total_entries == 1
    assert (await adapter.convergence(bb.id)).converged is False
    assert len((await adapter.synthesis(bb.id)).must_include_entries) == 1
    assert (await adapter.snapshot(bb.id, label="s1")).path == "/tmp/snap.json"
    assert (await adapter.iterate(bb.id)).iteration == 1
    await adapter.close()
    assert mock.closed is True

    # Mode B deployed without verified remote transport MUST be honest
    deployed = IrysMcpAdapter(mode="deployed", remote_transport_url="")
    dh = await deployed.health()
    assert dh.connected is False
    assert dh.status == "pending_remote_transport"
    assert dh.deployment_status == "pending_remote_transport"
    with pytest.raises(BlackboardError) as exc:
        await deployed.list_blackboards()
    assert exc.value.code == "pending_remote_transport"

    # Registry separation check
    registry = BlackboardRegistry(
        mode="deployed",
        store_dir=tmp_path / "unified",
        mcp_adapter=deployed,
        active_blackboard_id="ff5a35c2",
    )
    st = await registry.status()
    assert st["primary_adapter"] == "local"
    assert st["integrations_separated"]["blackboard_mcp"] == "pending_remote_transport"
    assert st["integrations_separated"]["hosted_irys_ai"] == "separate_pending_official_api"
    assert st["integrations_separated"]["supabase_persistence"] == "separate_optional_cloud_store"


@pytest.mark.asyncio
async def test_real_stdio_mcp_integration_isolated_temp_dir(tmp_path: Path):
    """
    Real end-to-end newline-delimited JSON-RPC 2.0 test against @iqidis/blackboard-mcp
    inside an isolated tmp_path. Never accesses or modifies blackboard ff5a35c2.
    """
    node_exe = shutil.which("node")
    if not node_exe or not _CACHED_MCP_BIN.exists():
        pytest.skip("Local Node.js or cached @iqidis/blackboard-mcp binary unavailable.")

    adapter = IrysMcpAdapter(
        mode="local",
        command="node",
        args=[str(_CACHED_MCP_BIN)],
        project_dir=tmp_path,
        timeout_seconds=15.0,
        max_retries=1,
    )
    try:
        health = await adapter.health()
        assert health.connected is True
        assert health.transport == "stdio_jsonrpc"
        assert health.tool_count == 14

        bb = await adapter.create_blackboard(
            "Isolated Phase B-C Integration Test",
            {"purpose": "automated-stdio-test", "isolated": True},
        )
        assert bb.id and bb.id != "ff5a35c2"

        doc = await adapter.add_document(
            bb.id,
            "sample.md",
            "# Architecture\nFastAPI + React\n\n## Reliability\nRetry with backoff.",
        )
        assert doc.id == "doc_1" and "Architecture" in doc.sections
        marked = await adapter.mark_read(bb.id, doc.id)
        assert marked.read_status == "fully_read"

        added = await adapter.add_entries(
            bb.id,
            [
                EntryInput(
                    type="observation",
                    label="Verified FastAPI React stack",
                    content="RepoMind uses FastAPI and React 19.",
                    source=EvidenceReference(document="doc_1", section="Architecture", evidence="FastAPI + React"),
                    confidence=0.95,
                    tags=["stack", "test"],
                    opens_questions=["Is remote transport configured?"],
                )
            ],
            worker_id="integration_test",
        )
        assert len(added.created_entries) == 1
        assert added.created_entries[0].id == "e1"
        assert len(added.new_signals) == 1

        # Deduplication via bb_add_signal
        sig1 = await adapter.add_signal(bb.id, "source_gap", "Need live API spec", priority="high", origin_entry="e1")
        sig2 = await adapter.add_signal(bb.id, "source_gap", "need live api spec", priority="high")
        assert sig1.deduped is False and sig1.signal is not None
        assert sig2.deduped is True

        state = await adapter.get_state(bb.id)
        assert state.id == bb.id
        assert len(state.entries) == 1
        assert len(state.documents) == 1
        assert len(state.signals) == 2

        sr = await adapter.search(bb.id, "FastAPI")
        assert sr.total_documents >= 1 and sr.total_entries >= 1

        conv = await adapter.convergence(bb.id)
        assert conv.converged is True
        assert len(conv.high_signals) == 1

        syn = await adapter.synthesis(bb.id)
        assert len(syn.must_include_entries) == 1
        assert len(syn.open_signals) == 2

        snap = await adapter.snapshot(bb.id, label="phase-bc")
        assert Path(snap.path).exists()

        it = await adapter.iterate(bb.id, expire_stale=False)
        assert it.iteration == 1

        listed = await adapter.list_blackboards()
        assert any(item.blackboard_id == bb.id for item in listed)
    finally:
        await adapter.close()
