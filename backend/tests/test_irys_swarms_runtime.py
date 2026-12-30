from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.blackboard import SwarmBlackboard
from app.agents.swarm import ResponseSynthesisAgent
from app.blackboard.agent_bridge import AgentBlackboardBridge
from app.blackboard.local_adapter import LocalBlackboardAdapter
from app.blackboard.service import get_blackboard_service, reset_blackboard_service
from app.config import get_settings
from app.irys_swarms_runtime import (
    IrysSwarmsRuntime,
    get_irys_swarms_runtime,
    reset_irys_swarms_runtime,
)
from app.main import app
from app.schemas.models import FileContentResponse, RepoMetadata


client = TestClient(app)


def _make_fake_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "cli.py").write_text("# mock cli\n", encoding="utf-8")
    py = tmp_path / "fake_python.exe"
    py.write_text("", encoding="utf-8")
    return repo, py


@pytest.mark.asyncio
async def test_missing_gemini_key_and_secret_redaction(tmp_path: Path):
    repo, py = _make_fake_repo(tmp_path)
    rt = IrysSwarmsRuntime(
        repo_dir=repo,
        python_exe=py,
        gemini_api_key="",
        state_path=tmp_path / "rt_state.json",
    )
    key_st = await rt.verify_gemini_key()
    assert key_st["configured"] is False
    assert key_st["status"] == "missing"
    assert key_st["status_label"] == "Missing"

    run_res = await rt.run_task(task_id="t1", title="T", instruction="Check")
    assert run_res.ok is False
    assert run_res.status == "missing_key"
    assert run_res.mode == "not_executed"

    # Never leak key in errors or status payload
    secret = "AIzaSyFakeSecretValueForTestingOnly99999"
    rt_secret = IrysSwarmsRuntime(
        repo_dir=repo,
        python_exe=py,
        gemini_api_key=secret,
        state_path=tmp_path / "rt_secret.json",
        gemini_transport=httpx.MockTransport(
            lambda req: httpx.Response(403, text=f"bad key {secret}")
        ),
    )
    v = await rt_secret.verify_gemini_key()
    assert v["status"] == "invalid"
    assert v["status_label"] == "Invalid"
    assert secret not in json.dumps(v)
    st_json = json.dumps(await rt_secret.get_status(probe=False, verify_gemini=False))
    assert secret not in st_json
    assert secret not in (tmp_path / "rt_secret.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_valid_key_mock_transport_and_restart_persistence(tmp_path: Path):
    repo, py = _make_fake_repo(tmp_path)
    state_file = tmp_path / "rt_state.json"
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"models": []}))

    rt = IrysSwarmsRuntime(
        repo_dir=repo,
        python_exe=py,
        gemini_api_key="valid-mock-key-1234",
        state_path=state_file,
        gemini_transport=transport,
    )
    v = await rt.verify_gemini_key()
    assert v["status"] == "valid"
    assert v["status_label"] == "Configured"

    # Simulate backend restart: fresh instance reloads persisted Gemini check status
    rt2 = IrysSwarmsRuntime(
        repo_dir=repo,
        python_exe=py,
        gemini_api_key="valid-mock-key-1234",
        state_path=state_file,
    )
    st = await rt2.get_status(probe=False, verify_gemini=False)
    assert st["gemini"]["status"] == "valid"
    # Without live probe, runtime stays disconnected rather than faking connected
    assert st["status"] == "disconnected"


@pytest.mark.asyncio
async def test_unavailable_repo_and_invalid_key_abort_run(tmp_path: Path):
    rt_missing = IrysSwarmsRuntime(
        repo_dir=tmp_path / "does_not_exist",
        python_exe=tmp_path / "missing.exe",
        gemini_api_key="k12345",
        state_path=tmp_path / "missing_state.json",
    )
    res = await rt_missing.run_task(task_id="t_missing", title="T", instruction="Check")
    assert res.ok is False and res.status == "unavailable"

    repo, py = _make_fake_repo(tmp_path)
    rt_bad_key = IrysSwarmsRuntime(
        repo_dir=repo,
        python_exe=py,
        gemini_api_key="bad-key-9999",
        state_path=tmp_path / "bad_state.json",
        gemini_transport=httpx.MockTransport(lambda req: httpx.Response(401, text="Unauthorized")),
    )
    res2 = await rt_bad_key.run_task(task_id="t_bad", title="T", instruction="Check")
    assert res2.ok is False and res2.status == "invalid_key"


@pytest.mark.asyncio
async def test_task_dir_builder_and_run_task_mocked_subprocess(tmp_path: Path, monkeypatch):
    repo, py = _make_fake_repo(tmp_path)
    rt = IrysSwarmsRuntime(
        repo_dir=repo,
        python_exe=py,
        gemini_api_key="mock-valid-key-9999",
        state_path=tmp_path / "state.json",
        gemini_transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"models": []})),
    )

    def fake_run(cmd, *, cwd, env, timeout):
        # Verify key passed via env only, never CLI args
        assert "mock-valid-key-9999" not in " ".join(cmd)
        assert env.get("GEMINI_API_KEY") == "mock-valid-key-9999"
        # Locate task_dir and --output
        task_dir = Path(cmd[cmd.index("run") + 1])
        out_dir = Path(cmd[cmd.index("--output") + 1])
        assert (task_dir / "task.json").is_file()
        assert (task_dir / "docs" / "00_repository_metadata.json").is_file()
        assert (task_dir / "docs" / "01_README.md").is_file()
        assert (task_dir / "docs" / "02_prior_blackboard_findings.json").is_file()
        # Write realistic CLI outputs
        run_out = out_dir / "task" / "acme_demo"
        (run_out / "output").mkdir(parents=True, exist_ok=True)
        (run_out / "output" / "analysis.md").write_text("# Analysis\nGrounded finding from src/app.py", encoding="utf-8")
        (run_out / "status.json").write_text(json.dumps({"status": "completed", "tokens_used": 420}), encoding="utf-8")
        (run_out / "metrics.json").write_text(
            json.dumps({"total_tokens": 420, "input_tokens": 300, "output_tokens": 120, "cost_total_usd": 0.0012, "documents_read": 4}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="OK", stderr="")

    monkeypatch.setattr(rt, "_run_subprocess_sync", fake_run)
    res = await rt.run_task(
        task_id="acme_demo",
        title="Demo",
        instruction="Analyze architecture",
        repo_metadata={"full_name": "acme/demo"},
        readme="# Demo",
        source_files=[{"path": "src/app.py", "language": "python", "content": "def f(): pass"}],
        prior_findings=[{"type": "observation", "content": "Verified prior finding", "confidence": 0.9}],
    )
    assert res.ok is True
    assert res.status == "completed"
    assert res.mode == "real_irys_runtime"
    assert res.tokens_used == 420
    assert "src/app.py" in (res.report_markdown or "")

    # Verify fallback on timeout/failure in ResponseSynthesisAgent
    def fake_timeout(cmd, *, cwd, env, timeout):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

    monkeypatch.setattr(rt, "_run_subprocess_sync", fake_timeout)
    bb = SwarmBlackboard("acme/demo")
    local_adapter = LocalBlackboardAdapter(store_dir=tmp_path / "unified", legacy_dir=tmp_path / "legacy")
    bridge = AgentBlackboardBridge(blackboard_id="repo-acme__demo", adapter=local_adapter)
    meta = RepoMetadata(
        repo_key="acme/demo", owner="acme", name="demo", full_name="acme/demo", url="https://github.com/acme/demo"
    )
    f = FileContentResponse(
        repo_key="acme/demo", path="src/app.py", name="app.py", sha="abc123", size=20, language="python", content="def f(): pass", lines=1
    )
    reply, sources, _, prov, verif, trace, fb = await ResponseSynthesisAgent().run(
        bb, meta, "Explain src/app.py", [f], [], unified_bridge=bridge, irys_runtime=rt
    )
    # Clean recovery to local deterministic fallback
    assert prov == "local"
    assert verif == "heuristic_suggestion"
    assert "timed out" in (fb or "").lower()
    assert any("falling back" in t.lower() for t in trace)
    assert len(sources) == 1


@pytest.mark.asyncio
async def test_real_installed_irys_runtime_probe_and_ingestion():
    """
    REAL (non-mocked) verification of the locally installed official
    `dl1683/irys-stateful-swarms` Python 3.13 runtime if present in `.irys_runtime`.
    """
    rt = get_irys_swarms_runtime()
    ok_files, _ = rt._runtime_files_present()
    if not ok_files:
        pytest.skip("Optional local .irys_runtime not installed in this environment")
    res = await rt.safe_runtime_test()
    assert res["ok"] is True
    assert res["runtime_probe"]["installed"] is True
    assert res["runtime_probe"]["cli_ready"] is True
    assert res["ingestion_test"]["ok"] is True
    assert res["ingestion_test"]["documents_discovered"] >= 3
    # Hosted Irys AI remains strictly separate from Gemini-powered self-hosted runtime
    assert res["real_inference_executed"] is False


def test_four_way_separation_in_status_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "u"))
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "l"))
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("IRYS_API_KEY", "")
    monkeypatch.setenv("IRYS_API_BASE_URL", "")
    get_settings.cache_clear()
    reset_blackboard_service()
    reset_irys_swarms_runtime()
    try:
        st = client.get("/api/blackboard/status?probe_mcp=false")
        assert st.status_code == 200
        body = st.json()
        assert "irys_stateful_swarms" in body
        assert "blackboard_mcp" in body
        assert "supabase" in body
        assert "hosted_irys_ai" in body
        # Hosted Irys AI is never falsely marked connected
        assert body["hosted_irys_ai"]["connection_state"] == "not_configured"
        assert body["irys_stateful_swarms"]["gemini"]["status"] == "missing"

        ir = client.get("/api/irys-swarms/status?probe=false")
        assert ir.status_code == 200
        assert ir.json()["integration"] == "irys_stateful_swarms_runtime"
        assert ir.json()["status"] == "disconnected"
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
        reset_irys_swarms_runtime()
