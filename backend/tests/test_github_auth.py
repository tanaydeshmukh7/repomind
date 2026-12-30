from __future__ import annotations

import base64
import json
import time
from typing import Dict, List

import httpx
import pytest

from app import main as main_mod
from app.blackboard.service import reset_blackboard_service
from app.config import get_settings
from app.github import GitHubClient, GitHubError, _cache

FAKE_TOKEN = "ghp_test_token_value_1234567890_do_not_expose"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _reset_env(monkeypatch, tmp_path=None):
    if tmp_path is not None:
        monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
        monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_MCP_ENABLED", "false")
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("REPO_MIND_MODE", "local")
    get_settings.cache_clear()
    reset_blackboard_service()
    _cache._store.clear()


def test_backend_loads_github_token_and_never_exposes_in_integrations_status(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    _reset_env(monkeypatch, tmp_path)

    settings = get_settings()
    assert settings.github_token == FAKE_TOKEN

    import asyncio

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_mod.app), base_url="http://test") as client:
            resp = await client.get("/api/integrations/status")
            assert resp.status_code == 200
            raw = resp.text
            assert FAKE_TOKEN not in raw
            data = resp.json()
            assert data["github_token_configured"] is True
            assert "5,000" in data["github_rate_limit_hint"]

    try:
        asyncio.run(run())
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()


@pytest.mark.asyncio
async def test_all_github_requests_send_auth_and_required_headers(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    get_settings.cache_clear()
    _cache._store.clear()

    seen: List[Dict[str, str]] = []
    seen_urls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen.append({k.lower(): v for k, v in request.headers.items()})
        path = request.url.path
        host = request.url.host
        if host == "evil.example.com":
            return httpx.Response(200, json=[])
        if path == "/rate_limit":
            return httpx.Response(
                200,
                headers={
                    "x-ratelimit-limit": "5000",
                    "x-ratelimit-remaining": "4991",
                    "x-ratelimit-used": "9",
                    "x-ratelimit-reset": "1893456000",
                    "x-github-api-version": "2022-11-28",
                },
                json={
                    "resources": {
                        "core": {"limit": 5000, "remaining": 4991, "used": 9, "reset": 1893456000}
                    }
                },
            )
        if path == "/repos/acme/demo":
            return httpx.Response(200, json={"name": "demo", "full_name": "acme/demo", "default_branch": "main", "owner": {"login": "acme"}})
        if path == "/repos/acme/demo/languages":
            return httpx.Response(200, json={"Python": 1200})
        if path == "/repos/acme/demo/readme":
            return httpx.Response(200, json={"encoding": "base64", "content": _b64("# Demo")})
        if path == "/repos/acme/demo/git/trees/main":
            return httpx.Response(200, json={"tree": [{"path": "app.py", "type": "blob", "size": 10}], "truncated": False})
        if path == "/repos/acme/demo/contents/app.py":
            return httpx.Response(200, json={"path": "app.py", "name": "app.py", "sha": "abc", "size": 10, "encoding": "base64", "content": _b64("x = 1\n")})
        if path == "/repos/acme/demo/issues":
            if "page=2" in str(request.url):
                return httpx.Response(200, json=[{"number": 2, "title": "Page 2 issue", "state": "open", "html_url": "https://github.com/acme/demo/issues/2", "labels": []}])
            return httpx.Response(
                200,
                headers={"Link": '<https://api.github.com/repos/acme/demo/issues?page=2>; rel="next"'},
                json=[{"number": 1, "title": "Page 1 issue", "state": "open", "html_url": "https://github.com/acme/demo/issues/1", "labels": []}],
            )
        return httpx.Response(404, json={"message": "Not Found"})

    gh = GitHubClient(transport=httpx.MockTransport(handler))
    try:
        rl = await gh.fetch_rate_limit()
        assert rl["token_configured"] is True
        assert rl["authenticated"] is True
        assert rl["limit"] == 5000
        assert rl["remaining"] == 4991
        assert rl["used"] == 9
        assert rl["reset_timestamp"] == 1893456000
        assert rl["reset_at"].startswith("2030-")

        await gh.fetch_metadata("acme", "demo")
        await gh.fetch_readme("acme", "demo")
        await gh.fetch_tree("acme", "demo", "main")
        await gh.fetch_file("acme", "demo", "app.py")
        issues = await gh.fetch_issues("acme", "demo", limit=10)
        assert [i.number for i in issues] == [1, 2]

        # Every single GitHub API request (including paginated page=2) carries Bearer + required headers
        assert len(seen) >= 7
        for hdr in seen:
            assert hdr["authorization"] == f"Bearer {FAKE_TOKEN}"
            assert hdr["accept"] == "application/vnd.github+json"
            assert hdr["x-github-api-version"] == "2022-11-28"

        # Untrusted external host in pagination Link header must NOT receive Authorization
        seen.clear()
        await gh._request_with_headers("https://evil.example.com/leak-test")
        assert "authorization" not in seen[0]
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_unauthenticated_fallback_and_rate_limit_values(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "")
    get_settings.cache_clear()
    _cache._store.clear()

    seen_headers: List[Dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(
            200,
            headers={"x-ratelimit-limit": "60", "x-ratelimit-remaining": "42", "x-ratelimit-reset": "1893456000"},
            json={"resources": {"core": {"limit": 60, "remaining": 42, "used": 18, "reset": 1893456000}}},
        )

    gh = GitHubClient(transport=httpx.MockTransport(handler))
    try:
        rl = await gh.fetch_rate_limit()
        assert rl["token_configured"] is False
        assert rl["authenticated"] is False
        assert rl["limit"] == 60
        assert rl["remaining"] == 42
        assert "authorization" not in seen_headers[0]
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_auth_error_handling_401_403_429_timeout_never_leaks_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    get_settings.cache_clear()
    _cache._store.clear()

    future_reset = str(int(time.time()) + 600)

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/repos/acme/invalid":
            return httpx.Response(401, json={"message": f"Bad credentials {FAKE_TOKEN}"})
        if p == "/repos/acme/forbidden":
            return httpx.Response(403, headers={"x-ratelimit-remaining": "4000"}, json={"message": "Resource not accessible"})
        if p == "/repos/acme/ratelimit429":
            return httpx.Response(429, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": future_reset}, json={"message": "rate limit"})
        if p == "/repos/acme/timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(404, json={"message": "not found"})

    gh = GitHubClient(max_retries=0, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(GitHubError) as e401:
            await gh.fetch_metadata("acme", "invalid")
        assert e401.value.status_code == 401
        assert "invalid or expired" in e401.value.message.lower()
        assert FAKE_TOKEN not in e401.value.message

        with pytest.raises(GitHubError) as e403:
            await gh.fetch_metadata("acme", "forbidden")
        assert e403.value.status_code == 403
        assert "denied" in e403.value.message.lower()

        with pytest.raises(GitHubError) as e429:
            await gh.fetch_metadata("acme", "ratelimit429")
        assert e429.value.status_code == 429
        assert "authenticated" in e429.value.message.lower()
        assert "add github_token" not in e429.value.message.lower()

        with pytest.raises(GitHubError) as eto:
            await gh.fetch_metadata("acme", "timeout")
        assert eto.value.status_code == 504
        assert "timed out" in eto.value.message.lower()
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_api_rate_limit_and_authenticated_analyze_endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    _reset_env(monkeypatch, tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == f"Bearer {FAKE_TOKEN}"
        p = request.url.path
        if p == "/rate_limit":
            return httpx.Response(
                200,
                headers={"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4988", "x-ratelimit-reset": "1893456000"},
                json={"resources": {"core": {"limit": 5000, "remaining": 4988, "used": 12, "reset": 1893456000}}},
            )
        if p == "/repos/acme/auth-repo":
            return httpx.Response(200, json={"name": "auth-repo", "full_name": "acme/auth-repo", "default_branch": "main", "owner": {"login": "acme"}})
        if p == "/repos/acme/auth-repo/languages":
            return httpx.Response(200, json={"TypeScript": 500})
        if p == "/repos/acme/auth-repo/readme":
            return httpx.Response(200, json={"encoding": "base64", "content": _b64("# Auth Repo")})
        if p == "/repos/acme/auth-repo/git/trees/main":
            return httpx.Response(200, json={"tree": [{"path": "src/index.ts", "type": "blob", "size": 50}], "truncated": False})
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(main_mod, "github", GitHubClient(transport=httpx.MockTransport(handler)))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_mod.app), base_url="http://test") as client:
            r_rl = await client.get("/api/github/rate-limit")
            assert r_rl.status_code == 200
            assert FAKE_TOKEN not in r_rl.text
            rl = r_rl.json()
            assert rl["authenticated"] is True
            assert rl["limit"] == 5000
            assert rl["remaining"] == 4988

            r_an = await client.post("/api/repos/analyze", json={"url": "https://github.com/acme/auth-repo"})
            assert r_an.status_code == 200
            assert FAKE_TOKEN not in r_an.text
            assert r_an.json()["metadata"]["full_name"] == "acme/auth-repo"
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
