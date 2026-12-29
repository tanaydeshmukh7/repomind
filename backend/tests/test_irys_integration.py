from __future__ import annotations

import json
import pytest
from fastapi.testclient import TestClient

from app.irys_adapter import (
    DedicatedIrysAdapter,
    compute_irys_connection_state,
    compute_response_quality_score,
    compute_source_accuracy,
    scrub_sensitive,
    validate_base_url,
)
from app.main import app, github
from app.schemas.models import FileContentResponse, RepoMetadata, SourceReference, TreeNode


client = TestClient(app)


def test_all_five_connection_states():
    assert (
        compute_irys_connection_state(
            api_key="", base_url="", model="", protocol_verified=False, provider_selected=False
        )
        == "not_configured"
    )
    assert (
        compute_irys_connection_state(
            api_key="", base_url="", model="", protocol_verified=False, provider_selected=True
        )
        == "awaiting_access"
    )
    assert (
        compute_irys_connection_state(
            api_key="only-key", base_url="", model="", protocol_verified=False, provider_selected=False
        )
        == "awaiting_access"
    )
    assert (
        compute_irys_connection_state(
            api_key="k", base_url="https://api.example.invalid", model="", protocol_verified=False, provider_selected=True
        )
        == "configured"
    )
    assert (
        compute_irys_connection_state(
            api_key="k",
            base_url="https://api.example.invalid",
            model="",
            protocol_verified=True,
            provider_selected=True,
            last_check_status="connected",
        )
        == "connected"
    )
    assert (
        compute_irys_connection_state(
            api_key="k",
            base_url="https://api.example.invalid",
            model="",
            protocol_verified=True,
            provider_selected=True,
            last_check_status="failed",
        )
        == "connection_failed"
    )
    # Invalid base URL marks connection_failed
    assert (
        compute_irys_connection_state(
            api_key="k", base_url="ftp://user:pass@bad.host", model="", protocol_verified=False, provider_selected=False
        )
        == "connection_failed"
    )


def test_validate_base_url_and_secret_scrubbing():
    assert validate_base_url("https://api.example.invalid") is True
    assert validate_base_url("http://localhost:9000") is True
    assert validate_base_url("ftp://example.invalid") is False
    assert validate_base_url("https://user:pass@example.invalid") is False
    assert validate_base_url("not-a-url") is False

    secret = "irys_super_secret_token_987654"
    scrubbed = scrub_sensitive(f"Authorization: Bearer {secret} failed with api_key=abc123", secret)
    assert secret not in scrubbed
    assert "abc123" not in scrubbed
    assert "[REDACTED]" in scrubbed


@pytest.mark.asyncio
async def test_all_five_use_cases_refuse_unverified_requests():
    secret = "irys_secret_do_not_leak_9999"
    adapter = DedicatedIrysAdapter(
        api_key=secret,
        base_url="https://api.example.invalid",
        model="unverified-model",
        protocol_verified=False,
        timeout_seconds=15.0,
    )
    assert adapter.connection_state == "configured"

    meta = RepoMetadata(
        repo_key="acme/demo", owner="acme", name="demo", full_name="acme/demo", url="https://github.com/acme/demo"
    )
    sample_file = FileContentResponse(
        repo_key="acme/demo", path="src/main.py", name="main.py", sha="abc", size=50, language="python", content="x = 1", lines=1
    )

    results = [
        await adapter.understand_repository(meta, "# demo", ["src/main.py"]),
        await adapter.analyze_files([sample_file]),
        await adapter.answer_question(meta, "How does it work?", [sample_file], {}),
        await adapter.sync_research_context("acme/demo", {}),
        await adapter.collaborate_swarm("acme/demo", "ResearchAgent", []),
    ]
    for r in results:
        assert r.status == "pending"
        assert r.output is None
        assert r.error_code == "unverified"
        assert r.usage.exposed_by_provider is False
        assert r.usage.total_tokens is None
        assert secret not in r.message

    status_json = json.dumps(adapter.safe_status_dict())
    assert secret not in status_json
    assert adapter.safe_status_dict()["api_key_set"] is True
    assert len(adapter.safe_status_dict()["use_cases"]) == 5


def test_metrics_helpers():
    assert compute_source_accuracy(["a.py", "b.py"], ["a.py", "b.py", "c.py"]) == 1.0
    assert compute_source_accuracy(["a.py", "fake.py"], ["a.py"]) == 0.5
    assert compute_source_accuracy([], ["a.py"]) is None

    assert compute_response_quality_score(reply="", sources=[], has_code_example=False) is None
    score = compute_response_quality_score(
        reply="**Overview:** " + "x" * 130,
        sources=[SourceReference(file_path="a.py", reason="match")],
        has_code_example=True,
    )
    assert score == 1.0


def test_irys_status_and_compare_endpoints(monkeypatch):
    r = client.get("/api/irys/status")
    assert r.status_code == 200
    data = r.json()
    assert data["connection_state"] in ("not_configured", "awaiting_access", "configured", "connected", "connection_failed")
    assert "api_key" not in data  # Only boolean api_key_set
    assert "api_key_set" in data
    assert len(data["use_cases"]) == 5

    # Patch GitHub fetches so comparison test is fast & offline-safe
    async def fake_meta(owner, repo, force_refresh=False):
        return RepoMetadata(
            repo_key=f"{owner}/{repo}".lower(),
            owner=owner,
            name=repo,
            full_name=f"{owner}/{repo}",
            url=f"https://github.com/{owner}/{repo}",
            language="Python",
        )

    async def fake_tree(owner, repo, branch, force_refresh=False):
        return ([TreeNode(path="README.md", name="README.md", type="blob")], False)

    async def fake_file(owner, repo, path, ref=None):
        return FileContentResponse(
            repo_key=f"{owner}/{repo}".lower(),
            path=path,
            name=path,
            sha="deadbeef",
            size=40,
            language="markdown",
            content="# Demo\nSample repository content.",
            html_url=f"https://github.com/{owner}/{repo}/blob/main/{path}",
            lines=2,
            functions=[],
        )

    monkeypatch.setattr(github, "fetch_metadata", fake_meta)
    monkeypatch.setattr(github, "fetch_tree", fake_tree)
    monkeypatch.setattr(github, "fetch_file", fake_file)

    comp = client.post(
        "/api/compare",
        json={"repo_url": "acme/demo", "question": "Where should I start reading?"},
    )
    assert comp.status_code == 200
    payload = comp.json()
    assert payload["local_result"]["status"] == "completed"
    assert payload["local_result"]["latency_ms"] >= 0
    assert payload["local_result"]["source_accuracy"] == 1.0
    assert payload["local_result"]["token_usage"]["exposed_by_provider"] is False
    assert payload["irys_result"]["status"] == "pending"
    assert payload["irys_result"]["response"] is None
    assert payload["irys_result"]["token_usage"]["total_tokens"] is None
