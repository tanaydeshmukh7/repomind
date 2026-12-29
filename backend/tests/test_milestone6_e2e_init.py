from __future__ import annotations

import shutil
from pathlib import Path

import httpx
import pytest

from app import security
from app.agents.blackboard import SwarmBlackboard
from app.agents.swarm import (
    BugDetectionAgent,
    CodeAnalysisAgent,
    ContributionRecommendationAgent,
    RepositoryResearchAgent,
    ResponseSynthesisAgent,
)
from app.blackboard import (
    EntryInput,
    EvidenceReference,
    LocalBlackboardAdapter,
    SyncManager,
)
from app.blackboard.service import get_blackboard_service, reset_blackboard_service
from app.config import get_settings
from app.main import app
from app.schemas.models import FileContentResponse, GitHubIssue, RepoMetadata, TreeNode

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


def _configure_isolated_mcp(monkeypatch, tmp_path: Path):
    for k in (
        "APP_ENV",
        "REPO_MIND_MODE",
        "API_AUTH_TOKEN",
        "BLACKBOARD_DEFAULT_ID",
        "BLACKBOARD_REMOTE_TRANSPORT_URL",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("REPO_MIND_MODE", "local")
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("BLACKBOARD_MCP_ENABLED", "true")
    monkeypatch.setenv("BLACKBOARD_MCP_COMMAND", "node")
    monkeypatch.setenv("BLACKBOARD_MCP_ARGS", str(_CACHED_MCP_BIN))
    monkeypatch.setenv("BLACKBOARD_MCP_PROJECT_DIR", str(tmp_path / "mcp_project"))
    monkeypatch.setenv("BLACKBOARD_TIMEOUT_SECONDS", "15")
    get_settings.cache_clear()
    reset_blackboard_service()
    security.rate_limiter.reset()


@pytest.mark.asyncio
async def test_explicit_init_verified_sync_five_agents_and_restart_persistence(tmp_path: Path, monkeypatch):
    """
    Full real end-to-end Milestone 6 verification against an isolated @iqidis/blackboard-mcp
    Node.js stdio server. NEVER touches blackboard ff5a35c2 or legacy runtime files.
    """
    if not shutil.which("node") or not _CACHED_MCP_BIN.exists():
        pytest.skip("Local Node.js or cached @iqidis/blackboard-mcp binary unavailable.")

    _configure_isolated_mcp(monkeypatch, tmp_path)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Status probe MUST NOT auto-create a board
            st_before = await client.get("/api/blackboard/status?probe_mcp=true")
            assert st_before.status_code == 200
            before_data = st_before.json()
            assert before_data["blackboard_mcp"]["connected"] is True
            assert before_data["blackboard_mcp"]["tool_count"] == 14
            assert before_data["remote_board"]["status"] == "not_initialized"
            assert before_data["active_blackboard_id"] is None

            # 2. Initialize endpoint MUST refuse without confirm=true
            r_refuse = await client.post("/api/blackboard/initialize", json={"confirm": False})
            assert r_refuse.status_code == 400

            # 3. Explicit confirmed initialization creates & verifies via bb_list + bb_get_state
            r_init = await client.post(
                "/api/blackboard/initialize",
                json={"confirm": True, "task": "Milestone 6 Isolated Verification"},
            )
            assert r_init.status_code == 200
            init_data = r_init.json()
            assert init_data["status"] == "created"
            assert init_data["verified"] is True
            assert init_data["existed"] is False
            board_id = init_data["blackboard_id"]
            assert board_id and board_id != "ff5a35c2"

            # Re-initializing reuses existing board without duplicating
            r_again = await client.post(
                "/api/blackboard/initialize",
                json={"confirm": True, "blackboard_id": board_id},
            )
            assert r_again.status_code == 200
            assert r_again.json()["status"] == "already_exists"
            assert r_again.json()["existed"] is True
            assert r_again.json()["blackboard_id"] == board_id

            # 4. Run all 5 agents end-to-end against real stdio MCP
            svc = get_blackboard_service()
            bridge = await svc.build_bridge("acme/m6-demo")
            assert bridge.remote_blackboard_id == board_id
            swarm_bb = SwarmBlackboard("acme/m6-demo")

            meta = RepoMetadata(
                repo_key="acme/m6-demo",
                owner="acme",
                name="m6-demo",
                full_name="acme/m6-demo",
                url="https://github.com/acme/m6-demo",
                language="Python",
            )
            tree = [TreeNode(path="app/main.py", name="main.py", type="blob")]
            file_obj = FileContentResponse(
                repo_key="acme/m6-demo",
                path="app/main.py",
                name="main.py",
                sha="feedface1234",
                size=120,
                language="python",
                content='def calc(x):\n    return eval("x+1")\n',
                html_url="https://github.com/acme/m6-demo/blob/main/app/main.py",
                lines=2,
                functions=["calc"],
            )
            issues = [
                GitHubIssue(
                    number=7,
                    title="Replace eval with safe math",
                    state="open",
                    html_url="https://github.com/acme/m6-demo/issues/7",
                    labels=["good first issue", "security"],
                    is_beginner_friendly=True,
                    difficulty="good-first",
                )
            ]

            await RepositoryResearchAgent().run(swarm_bb, meta, tree, "# M6 Demo\nSample repo.", unified_bridge=bridge)
            await CodeAnalysisAgent().run(swarm_bb, file_obj, "beginner", unified_bridge=bridge)
            await BugDetectionAgent().run(swarm_bb, file_obj, unified_bridge=bridge)
            await ContributionRecommendationAgent().run(swarm_bb, meta, tree, issues, unified_bridge=bridge)
            reply, _, _, _, _, trace, _ = await ResponseSynthesisAgent().run(
                swarm_bb, meta, "Summarize architecture, bugs, and issues", [file_obj], [], unified_bridge=bridge
            )
            assert "Shared Blackboard Context" in reply
            assert any("UnifiedBlackboard:" in t for t in trace)

            # Verify remote MCP state has real docs, entries, and high-priority signal
            assert svc.mcp is not None
            remote_before_restart = await svc.mcp.get_state(board_id, max_entries=200)
            doc_count = len(remote_before_restart.documents)
            entry_count = len(remote_before_restart.entries)
            sig_count = len(remote_before_restart.signals)
            assert doc_count >= 2
            assert entry_count >= 5
            assert sig_count >= 1
            # Confirm sync queue is EMPTY (every single write verified remotely — zero false failures!)
            assert svc.sync_manager.get_status().pending_ops == 0
            assert svc.sync_manager.last_error is None

            # Snapshot & synthesis succeed on real MCP server
            snap = await svc.mcp.snapshot(board_id, label="m6-checkpoint")
            assert Path(snap.path).exists()
            syn = await svc.mcp.synthesis(board_id)
            assert len(syn.must_include_entries) >= 1

            # Duplicate replay test: queueing & flushing same doc + entry yields zero dupes on MCP
            dup_entry = EntryInput(
                type="observation",
                label="Dup check",
                content=remote_before_restart.entries[0].content,
                source=remote_before_restart.entries[0].source,
                confidence=0.9,
            )
            local_only = LocalBlackboardAdapter(store_dir=tmp_path / "dup_local")
            dup_bb = await local_only.create_blackboard("Dup test")
            dup_sync = SyncManager(local_only, svc.mcp, state_dir=tmp_path / "dup_sync")
            await dup_sync.write_document(dup_bb.id, remote_before_restart.documents[0].name, "# Dup", remote_bb_id=board_id)
            dup_res = await dup_sync.write_entries(dup_bb.id, [dup_entry], worker_id="dup_test", remote_bb_id=board_id)
            assert dup_res.skipped_duplicates >= 1

            after_dup = await svc.mcp.get_state(board_id, max_entries=200)
            assert len(after_dup.documents) == doc_count
            assert len(after_dup.entries) == entry_count

            # 5. Simulate FULL backend & MCP restart
            await svc.mcp.close()
            reset_blackboard_service()
            get_settings.cache_clear()
            _configure_isolated_mcp(monkeypatch, tmp_path)

            svc_restarted = get_blackboard_service()
            assert svc_restarted.sync_manager.active_blackboard_id == board_id
            st_after = await client.get("/api/blackboard/status?probe_mcp=true")
            assert st_after.status_code == 200
            after_data = st_after.json()
            assert after_data["active_blackboard_id"] == board_id
            assert after_data["remote_board"]["exists"] is True
            assert after_data["remote_board"]["status"] == "exists"
            assert after_data["metrics"]["documents_count"] == doc_count
            assert after_data["metrics"]["persisted_entries"] == entry_count
            assert after_data["metrics"]["open_signals"] == sig_count

            if svc_restarted.mcp is not None:
                await svc_restarted.mcp.close()
    finally:
        svc_cleanup = get_blackboard_service()
        if svc_cleanup.mcp is not None:
            await svc_cleanup.mcp.close()
        get_settings.cache_clear()
        reset_blackboard_service()
        security.rate_limiter.reset()
