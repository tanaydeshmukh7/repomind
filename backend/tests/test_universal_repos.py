from __future__ import annotations

import base64
import json
import sys
import asyncio
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from app import main as main_mod
from app.analyzer import build_architecture_summary, compute_repo_stats
from app.blackboard.base import BlackboardError
from app.blackboard.irys_mcp_adapter import StdioMcpTransport
from app.blackboard.service import reset_blackboard_service
from app.config import get_settings
from app.github import GitHubClient, GitHubError, _cache, parse_github_url
from app.schemas.models import RepoMetadata, TreeNode


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _configure_test_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_MCP_ENABLED", "false")
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("REPO_MIND_MODE", "local")
    get_settings.cache_clear()
    reset_blackboard_service()
    _cache._store.clear()


def test_parse_github_url_variations():
    assert parse_github_url("https://github.com/owner/repo") == ("owner", "repo")
    assert parse_github_url("https://github.com/owner/repo.git/") == ("owner", "repo")
    assert parse_github_url("git@github.com:torvalds/linux.git") == ("torvalds", "linux")
    assert parse_github_url("https://www.github.com/spring-projects/spring-boot/tree/main/src") == ("spring-projects", "spring-boot")
    assert parse_github_url("apache/kafka?tab=readme-ov-file") == ("apache", "kafka")


@pytest.mark.parametrize(
    "label,files,expected_fw,expected_pattern",
    [
        (
            "small_python",
            ["pyproject.toml", "src/main.py", "tests/test_main.py"],
            "Python (pyproject)",
            "Standard Source-Layout Library / App",
        ),
        (
            "react_ts",
            ["package.json", "vite.config.ts", "tsconfig.json", "src/App.tsx", "src/main.tsx"],
            "Vite",
            "Standard Source-Layout Library / App",
        ),
        (
            "java_maven",
            ["pom.xml", "src/main/java/com/example/Main.java", "src/test/java/MainTest.java"],
            "Java / Maven",
            "Standard Source-Layout Library / App",
        ),
        (
            "cpp_cmake",
            ["CMakeLists.txt", "src/main.cpp", "include/util.hpp", "Makefile"],
            "C/C++ / CMake",
            "Standard Source-Layout Library / App",
        ),
        (
            "monorepo",
            ["pnpm-workspace.yaml", "apps/web/package.json", "services/api/main.py", "packages/shared/index.ts"],
            "pnpm Monorepo",
            "Monorepo / Multi-Package Architecture",
        ),
        (
            "nested_flat",
            ["main.c"],
            None,
            "Flat Single-Directory Layout",
        ),
        (
            "empty_repo",
            [],
            None,
            "Empty Repository",
        ),
    ],
)
def test_universal_architecture_detection(label: str, files: List[str], expected_fw: str | None, expected_pattern: str):
    nodes = [
        TreeNode(
            path=p,
            name=p.rsplit("/", 1)[-1],
            type="blob",
            size=100,
            extension=("." + p.rsplit(".", 1)[-1].lower()) if "." in p.rsplit("/", 1)[-1] else None,
        )
        for p in files
    ]
    meta = RepoMetadata(
        repo_key=f"acme/{label}",
        owner="acme",
        name=label,
        full_name=f"acme/{label}",
        url=f"https://github.com/acme/{label}",
        languages={},  # Force extension fallback
    )
    arch = build_architecture_summary(nodes, meta)
    stats = compute_repo_stats(nodes, meta)
    assert arch.pattern == expected_pattern
    if expected_fw:
        assert expected_fw in arch.frameworks
    if files:
        assert stats["total_files"] == len(files)
        assert len(stats["language_breakdown"]) >= 1 or label == "nested_flat"


@pytest.mark.asyncio
async def test_github_client_edge_cases_empty_binary_unusual_pagination_and_retries(monkeypatch, tmp_path: Path):
    _configure_test_env(monkeypatch, tmp_path)
    attempts = {"transient": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        # 1. Empty repo: default_branch null + 409 Conflict on tree + 404 README
        if path == "/repos/acme/empty":
            return httpx.Response(200, json={"full_name": "acme/empty", "default_branch": None, "topics": None, "license": None})
        if path == "/repos/acme/empty/languages":
            return httpx.Response(200, json={})
        if path == "/repos/acme/empty/readme":
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "/repos/acme/empty/git/trees/main":
            return httpx.Response(409, json={"message": "Git Repository is empty."})

        # 2. Large truncated tree (>2500 items)
        if path == "/repos/acme/huge/git/trees/main":
            big = [{"path": f"dir/file_{i}.java", "type": "blob", "size": 10} for i in range(2600)]
            return httpx.Response(200, json={"tree": big, "truncated": False})

        # 3. Binary file & unusual filename with spaces + # + unicode
        if path.startswith("/repos/acme/assets/contents/assets/logo.png"):
            return httpx.Response(200, json={"path": "assets/logo.png", "name": "logo.png", "sha": "abc", "size": 500, "encoding": "base64", "content": _b64("\x89PNG\r\n\x00binary")})
        if "/contents/docs/" in path and "my%20file%20%231.md" in str(request.url):
            return httpx.Response(200, json={"path": "docs/my file #1.md", "name": "my file #1.md", "sha": "def", "size": 12, "encoding": "base64", "content": _b64("# Special OK")})

        # 4. Paginated issues + 410 disabled issues
        if path == "/repos/acme/paged/issues":
            if request.url.params.get("page") == "2":
                return httpx.Response(200, json=[{"number": 2, "title": "Issue 2", "state": "open", "html_url": "https://github.com/acme/paged/issues/2", "labels": []}])
            return httpx.Response(
                200,
                headers={"Link": '<https://api.github.com/repos/acme/paged/issues?page=2>; rel="next"'},
                json=[{"number": 1, "title": "Issue 1", "state": "open", "html_url": "https://github.com/acme/paged/issues/1", "labels": [{"name": "good first issue"}]}],
            )
        if path == "/repos/acme/noissues/issues":
            return httpx.Response(410, json={"message": "Issues disabled"})

        # 5. Transient 503 retry -> success
        if path == "/repos/acme/flaky":
            attempts["transient"] += 1
            if attempts["transient"] == 1:
                return httpx.Response(503, text="temporarily unavailable")
            return httpx.Response(200, json={"full_name": "acme/flaky", "default_branch": "master"})
        if path == "/repos/acme/flaky/languages":
            return httpx.Response(500, text="languages boom")

        # 6. 422 invalid branch
        if path == "/repos/acme/bad/git/trees/nope":
            return httpx.Response(422, json={"message": "No commit found"})

        return httpx.Response(404, json={"message": "Not Found"})

    gh = GitHubClient(max_retries=2, backoff_seconds=0.01, transport=httpx.MockTransport(handler))

    # Empty repo
    meta_empty = await gh.fetch_metadata("acme", "empty")
    assert meta_empty.default_branch == "main"
    assert await gh.fetch_readme("acme", "empty") == ""
    tree_empty, trunc_empty = await gh.fetch_tree("acme", "empty", meta_empty.default_branch)
    assert tree_empty == [] and trunc_empty is False

    # Huge tree capped cleanly with truncated=True
    tree_huge, trunc_huge = await gh.fetch_tree("acme", "huge", "main")
    assert len(tree_huge) == 2500 and trunc_huge is True

    # Binary skipped cleanly
    bin_file = await gh.fetch_file("acme", "assets", "assets/logo.png")
    assert "Binary file" in bin_file.content and bin_file.truncated is True

    # Unusual filename URL-encoded properly
    special = await gh.fetch_file("acme", "assets", "docs/my file #1.md")
    assert "# Special OK" in special.content

    # Issues pagination & 410 disabled
    paged_issues = await gh.fetch_issues("acme", "paged", limit=10)
    assert [i.number for i in paged_issues] == [1, 2]
    assert paged_issues[0].is_beginner_friendly is True
    assert await gh.fetch_issues("acme", "noissues") == []

    # Transient retry + graceful languages failure
    flaky_meta = await gh.fetch_metadata("acme", "flaky")
    assert flaky_meta.default_branch == "master"
    assert flaky_meta.languages == {}
    assert attempts["transient"] == 2

    # 422 returns clear GitHubError
    with pytest.raises(GitHubError) as exc:
        await gh.fetch_tree("acme", "bad", "nope")
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_analyze_endpoint_survives_readme_502_and_blackboard_failure(monkeypatch, tmp_path: Path):
    _configure_test_env(monkeypatch, tmp_path)

    async def fake_meta(owner, repo, force_refresh=False):
        return RepoMetadata(
            repo_key=f"{owner}/{repo}".lower(),
            owner=owner,
            name=repo,
            full_name=f"{owner}/{repo}",
            url=f"https://github.com/{owner}/{repo}",
            default_branch="main",
            languages={},
        )

    async def failing_readme(owner, repo, force_refresh=False):
        raise GitHubError("GitHub API returned status 502.", 502)

    async def fake_tree(owner, repo, branch, force_refresh=False):
        return ([TreeNode(path="src/Main.java", name="Main.java", type="blob", size=200, extension=".java")], False)

    class BrokenService:
        async def build_bridge(self, repo_key: str):
            raise BlackboardError("Disk temporarily locked", code="storage_error")

    monkeypatch.setattr(main_mod.github, "fetch_metadata", fake_meta)
    monkeypatch.setattr(main_mod.github, "fetch_readme", failing_readme)
    monkeypatch.setattr(main_mod.github, "fetch_tree", fake_tree)
    monkeypatch.setattr(main_mod, "get_blackboard_service", lambda: BrokenService())

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_mod.app), base_url="http://test") as client:
            resp = await client.post("/api/repos/analyze", json={"url": "https://github.com/acme/java-app"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["metadata"]["full_name"] == "acme/java-app"
            assert data["stats"]["total_files"] == 1
            assert data["stats"]["language_breakdown"][0]["language"] == "Java"
            assert any("README unavailable" in w for w in data["warnings"])
            assert any("language breakdown" in w.lower() for w in data["warnings"])
            assert any("Blackboard persistence" in w for w in data["warnings"])
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()


def test_stdio_mcp_transport_selector_loop_fallback(monkeypatch, tmp_path: Path):
    """
    Regression test for P0 Windows uvicorn --reload failure:
    SelectorEventLoop raises NotImplementedError on asyncio.create_subprocess_exec().
    StdioMcpTransport must transparently fall back to threaded subprocess.Popen.
    """
    server_script = tmp_path / "mini_mcp.py"
    server_script.write_text(
        """
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "mini", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "bb_list"}, {"name": "bb_get_state"}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": json.dumps({"blackboards": []})}]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
""".strip()
        + "\n",
        encoding="utf-8",
    )

    async def boom(*args, **kwargs):
        raise NotImplementedError("SelectorEventLoop has no async subprocess transport")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)

    async def run():
        transport = StdioMcpTransport(
            command=sys.executable,
            args=["-u", str(server_script)],
            cwd=tmp_path,
            timeout_seconds=10.0,
            max_retries=0,
        )
        try:
            tools = await transport.list_tools()
            assert [t["name"] for t in tools] == ["bb_list", "bb_get_state"]
            assert transport._sync_proc is not None
            listed = await transport.call_tool("bb_list", {})
            assert listed == {"blackboards": []}
        finally:
            await transport.close()
        assert transport._sync_proc is None
        assert transport._stderr_thread is None

    if sys.platform == "win32" and hasattr(asyncio, "SelectorEventLoop"):
        loop = asyncio.SelectorEventLoop()
        try:
            loop.run_until_complete(run())
        finally:
            loop.close()
    else:
        asyncio.run(run())


def test_analyze_endpoint_on_selector_loop_with_mcp_enabled(monkeypatch, tmp_path: Path):
    """
    Reproduces the exact live failure path: POST /api/repos/analyze with
    BLACKBOARD_MCP_ENABLED=true running inside a SelectorEventLoop.
    """
    server_script = tmp_path / "mini_bb_mcp.py"
    server_script.write_text(
        """
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "mini-bb", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "bb_list"}]}
    elif method == "tools/call":
        name = msg.get("params", {}).get("name")
        if name == "bb_list":
            payload = {"blackboards": []}
        else:
            payload = {"error": "Blackboard not found"}
        result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
""".strip()
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_MCP_ENABLED", "true")
    monkeypatch.setenv("BLACKBOARD_MCP_COMMAND", sys.executable)
    monkeypatch.setenv("BLACKBOARD_MCP_ARGS", f"-u {server_script}")
    monkeypatch.setenv("BLACKBOARD_MCP_PROJECT_DIR", str(tmp_path / "mcp_proj"))
    monkeypatch.delenv("BLACKBOARD_DEFAULT_ID", raising=False)
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("REPO_MIND_MODE", "local")
    get_settings.cache_clear()
    reset_blackboard_service()
    _cache._store.clear()

    async def fake_meta(owner, repo, force_refresh=False):
        return RepoMetadata(
            repo_key=f"{owner}/{repo}".lower(),
            owner=owner,
            name=repo,
            full_name=f"{owner}/{repo}",
            url=f"https://github.com/{owner}/{repo}",
            default_branch="main",
            languages={"Python": 1000},
        )

    async def fake_readme(owner, repo, force_refresh=False):
        return "# Demo\nSample project"

    async def fake_tree(owner, repo, branch, force_refresh=False):
        return ([TreeNode(path="src/app.py", name="app.py", type="blob", size=120, extension=".py")], False)

    monkeypatch.setattr(main_mod.github, "fetch_metadata", fake_meta)
    monkeypatch.setattr(main_mod.github, "fetch_readme", fake_readme)
    monkeypatch.setattr(main_mod.github, "fetch_tree", fake_tree)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_mod.app), base_url="http://test") as client:
            resp = await client.post("/api/repos/analyze", json={"url": "https://github.com/pallets/flask"})
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["metadata"]["full_name"] == "pallets/flask"
            assert data["stats"]["total_files"] == 1
        # Close transport cleanly inside same loop
        mcp = main_mod.get_blackboard_service().registry.mcp
        if mcp is not None:
            await mcp.close()

    try:
        if sys.platform == "win32" and hasattr(asyncio, "SelectorEventLoop"):
            loop = asyncio.SelectorEventLoop()
            try:
                loop.run_until_complete(run())
            finally:
                loop.close()
        else:
            asyncio.run(run())
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
