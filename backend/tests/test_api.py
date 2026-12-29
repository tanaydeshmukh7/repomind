from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agents.blackboard import SwarmBlackboard
from app.analyzer import (
    extract_dependencies,
    extract_symbols,
    run_static_bug_checks,
)
from app.github import GitHubError, parse_github_url
from app.main import app


client = TestClient(app)


def test_health_and_integrations():
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"

    s = client.get("/api/integrations/status")
    assert s.status_code == 200
    status = s.json()
    assert status["active_provider"] == "local"
    assert status["irys_api_status"] in (
        "integration_pending",
        "unverified_not_configured",
        "credentials_provided_unverified",
    )
    assert any(p["id"] == "irys" for p in status["available_providers"])


def test_parse_github_url_validation():
    assert parse_github_url("https://github.com/fastapi/fastapi") == ("fastapi", "fastapi")
    assert parse_github_url("https://github.com/pallets/flask.git") == ("pallets", "flask")
    assert parse_github_url("expressjs/express") == ("expressjs", "express")
    assert parse_github_url("https://github.com/owner/repo/tree/main/src") == ("owner", "repo")

    for bad in (
        "",
        "https://gitlab.com/a/b",
        "https://github.com/onlyowner",
        "https://github.com/../etc",
        "https://github.com/owner/..",
        "https://github.com/owner/.",
        "owner/..",
        "./repo",
        "not a url",
    ):
        with pytest.raises(GitHubError):
            parse_github_url(bad)


def test_analyzer_symbols_deps_and_static_bugs():
    code = '''
import os
from typing import List

def risky(items=[]):
    try:
        return eval("1+1")
    except:
        return None
'''
    symbols = extract_symbols("sample.py", code)
    assert any(s["name"] == "risky" for s in symbols)

    deps = extract_dependencies("sample.py", code)
    assert "os" in deps
    assert "typing" in deps

    findings = run_static_bug_checks("sample.py", code)
    titles = " ".join(f.title.lower() for f in findings)
    assert "mutable default" in titles
    assert "eval" in titles
    assert "bare `except:`" in titles
    assert all(f.verification_status == "verified_static" for f in findings)


def test_blackboard_sha_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        bb = SwarmBlackboard("octocat/hello-world")
        bb.next_iteration()
        bb.store_explanation("app.py", "sha123", "beginner", None, {"purpose": "ok", "provider": "local"})
        bb.save()

        bb2 = SwarmBlackboard("octocat/hello-world")
        assert bb2.iteration == 1
        assert bb2.get_cached_explanation("app.py", "sha123", "beginner", None) is not None
        # Different SHA must invalidate cache
        assert bb2.get_cached_explanation("app.py", "sha999", "beginner", None) is None
    finally:
        get_settings.cache_clear()


def test_analyze_invalid_url_returns_400():
    resp = client.post("/api/repos/analyze", json={"url": "https://example.com/foo/bar"})
    assert resp.status_code == 400
    assert "github.com" in resp.json()["detail"].lower()


def test_bugs_scan_requires_files():
    resp = client.post("/api/bugs/scan", json={"repo_url": "fastapi/fastapi", "file_paths": []})
    assert resp.status_code == 400
