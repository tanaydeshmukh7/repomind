from __future__ import annotations

import inspect
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import security
from app.blackboard.models import AgentExecution
from app.blackboard.service import get_blackboard_service, reset_blackboard_service
from app.config import get_settings
from app.main import app


client = TestClient(app)


def _reset_env(monkeypatch, tmp_path: Path, **overrides):
    keys = (
        "APP_ENV",
        "REPO_MIND_MODE",
        "API_AUTH_TOKEN",
        "API_RATE_LIMIT_PER_MIN",
        "BLACKBOARD_MCP_ENABLED",
        "BLACKBOARD_DEFAULT_ID",
        "BLACKBOARD_REMOTE_TRANSPORT_URL",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "UNIFIED_BLACKBOARD_DIR",
        "BLACKBOARD_DIR",
    )
    for k in keys:
        if k == "API_RATE_LIMIT_PER_MIN":
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, "")
    monkeypatch.setenv("UNIFIED_BLACKBOARD_DIR", str(tmp_path / "unified"))
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path / "legacy"))
    monkeypatch.setenv("BLACKBOARD_MCP_ENABLED", "false")
    for k, v in overrides.items():
        monkeypatch.setenv(k, str(v))
    get_settings.cache_clear()
    reset_blackboard_service()
    security.rate_limiter.reset()


def test_constant_time_and_header_redaction():
    src = inspect.getsource(security.constant_time_token_match)
    assert "hmac.compare_digest" in src
    assert security.constant_time_token_match("abc123", "abc123") is True
    assert security.constant_time_token_match("abc123", "abc124") is False
    assert security.constant_time_token_match("", "abc123") is False

    redacted = security.redact_headers(
        {
            "Authorization": "Bearer super_secret_tok",
            "X-API-Key": "secret_key",
            "Content-Type": "application/json",
        }
    )
    assert redacted["Authorization"] == "[REDACTED]"
    assert redacted["X-API-Key"] == "[REDACTED]"
    assert redacted["Content-Type"] == "application/json"


def test_local_dev_open_and_three_new_endpoints(tmp_path: Path, monkeypatch):
    _reset_env(monkeypatch, tmp_path, APP_ENV="development", REPO_MIND_MODE="local")
    try:
        # Health always works
        h = client.get("/api/health")
        assert h.status_code == 200 and h.json()["status"] == "ok"

        # Seed real ActivityStore record
        svc = get_blackboard_service()
        svc.activity_store.append(
            AgentExecution(
                execution_id="exec-test-1",
                agent="RepositoryResearchAgent",
                repo_key="acme/demo",
                blackboard_id="repo-acme__demo",
                operation="analyze_repository",
                status="completed",
                findings_count=2,
                persisted=True,
                sync_status="local_only",
                provider="local",
                duration_ms=12.5,
            )
        )

        st = client.get("/api/blackboard/status?probe_mcp=false")
        assert st.status_code == 200
        body = st.json()
        assert body["mode"] == "local"
        assert body["security"]["auth_required"] is False
        assert body["security"]["multi_tenant_isolated"] is False
        assert body["supabase"]["status"] == "not_configured"
        assert body["hosted_irys_ai"]["connection_state"] == "not_configured"
        assert body["metrics"]["persisted_entries"] is None  # Never fabricated
        # No local filesystem paths leaked
        raw_text = json.dumps(body)
        assert str(tmp_path) not in raw_text

        act = client.get("/api/blackboard/activity?limit=10")
        assert act.status_code == 200
        act_body = act.json()
        assert act_body["total_executions"] == 1
        assert act_body["executions"][0]["execution_id"] == "exec-test-1"
        assert act_body["executions"][0]["agent"] == "RepositoryResearchAgent"

        sync_res = client.post("/api/blackboard/sync", json={})
        assert sync_res.status_code == 200
        assert sync_res.json()["status"] == "local_only"

        # Invalid blackboard_id rejected cleanly
        bad_sync = client.post("/api/blackboard/sync", json={"blackboard_id": "../escape"})
        assert bad_sync.status_code == 400
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
        security.rate_limiter.reset()


def test_production_fails_closed_without_auth_token(tmp_path: Path, monkeypatch):
    _reset_env(monkeypatch, tmp_path, APP_ENV="production", REPO_MIND_MODE="deployed")
    try:
        with pytest.raises(RuntimeError, match="API_AUTH_TOKEN"):
            get_settings().validate_startup()

        # /api/health stays reachable for platform health checks
        assert client.get("/api/health").status_code == 200

        # All other API endpoints fail closed with 503
        assert client.get("/api/blackboard/status").status_code == 503
        assert client.post("/api/blackboard/sync", json={}).status_code == 503
        assert client.get("/api/integrations/status").status_code == 503
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
        security.rate_limiter.reset()


def test_production_bearer_auth_pending_remote_and_no_secret_leak(tmp_path: Path, monkeypatch):
    auth_secret = "prod_bearer_secret_token_777"
    sb_secret = "sb_service_role_secret_888"
    _reset_env(
        monkeypatch,
        tmp_path,
        APP_ENV="production",
        REPO_MIND_MODE="deployed",
        API_AUTH_TOKEN=auth_secret,
        BLACKBOARD_MCP_ENABLED="true",
        SUPABASE_URL="https://example.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY=sb_secret,
    )
    try:
        get_settings().validate_startup()  # Must succeed when API_AUTH_TOKEN is set

        # Missing/wrong token rejected with 401
        r_unauth = client.post("/api/blackboard/sync", json={})
        assert r_unauth.status_code == 401
        assert r_unauth.headers.get("www-authenticate") == "Bearer"

        r_bad = client.get("/api/blackboard/status", headers={"Authorization": "Bearer wrong-token"})
        assert r_bad.status_code == 401

        # Valid token succeeds and reports pending_remote_transport honestly
        headers = {"Authorization": f"Bearer {auth_secret}"}
        r_ok = client.get("/api/blackboard/status", headers=headers)
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert data["mode"] == "deployed"
        assert data["blackboard_mcp"]["status"] == "pending_remote_transport"
        assert data["blackboard_mcp"]["connected"] is False
        assert data["blackboard_mcp"]["deployment_status"] == "pending_remote_transport"
        assert data["supabase"]["status"] == "configured_unverified"
        assert data["security"]["auth_required"] is True

        # Ensure zero secrets or local paths appear anywhere in responses
        serialized = json.dumps(data)
        assert auth_secret not in serialized
        assert sb_secret not in serialized
        assert str(tmp_path) not in serialized
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
        security.rate_limiter.reset()


def test_rate_limit_enforcement(tmp_path: Path, monkeypatch):
    _reset_env(monkeypatch, tmp_path, API_RATE_LIMIT_PER_MIN="2")
    try:
        assert client.get("/api/blackboard/activity").status_code == 200
        assert client.get("/api/blackboard/activity").status_code == 200
        r3 = client.get("/api/blackboard/activity")
        assert r3.status_code == 429
        assert "retry-after" in {k.lower() for k in r3.headers.keys()}
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
        security.rate_limiter.reset()


def test_parsed_mcp_args_preserves_windows_backslashes(tmp_path: Path, monkeypatch):
    win_path = r"C:\Users\demo\node_modules\@iqidis\blackboard-mcp\dist\index.js"
    _reset_env(monkeypatch, tmp_path, BLACKBOARD_MCP_ARGS=win_path)
    try:
        args = get_settings().parsed_mcp_args
        assert len(args) == 1
        assert "blackboard-mcp" in args[0]
        if os.name == "nt":
            assert "\\" in args[0]
            assert args[0] == win_path
    finally:
        get_settings.cache_clear()
        reset_blackboard_service()
