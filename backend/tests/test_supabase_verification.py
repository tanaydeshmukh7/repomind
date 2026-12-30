from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.blackboard.supabase_store import (
    SupabaseStore,
    detect_key_kind,
    validate_supabase_url,
)
from app.config import get_settings


def test_url_and_key_kind_detection():
    assert validate_supabase_url("https://demo.supabase.co") is True
    assert validate_supabase_url("ftp://demo.supabase.co") is False
    assert validate_supabase_url("https://user:pass@demo.supabase.co") is False
    assert validate_supabase_url("") is False

    assert detect_key_kind("") == "missing"
    assert detect_key_kind("sb_secret_abc123") == "secret_key"
    assert detect_key_kind("sb_publishable_abc123") == "publishable_key"
    assert detect_key_kind("eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig") == "jwt"


@pytest.mark.asyncio
async def test_missing_credentials_and_invalid_url(tmp_path: Path):
    s_empty = SupabaseStore(
        supabase_url="", service_role_key="", status_path=tmp_path / "s1.json"
    )
    res = await s_empty.verify_connection()
    assert res["status"] == "not_configured"
    assert res["read_verified"] is False
    assert res["write_verified"] is False

    s_bad_url = SupabaseStore(
        supabase_url="not-a-valid-url",
        service_role_key="sb_secret_testkey1234",
        status_path=tmp_path / "s2.json",
    )
    res2 = await s_bad_url.verify_connection()
    assert res2["status"] == "connection_error"


@pytest.mark.asyncio
async def test_secret_key_header_auth_failure_and_redaction(tmp_path: Path):
    secret = "sb_secret_very_sensitive_value_99999"
    seen_headers = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_headers.append({k.lower(): v for k, v in req.headers.items()})
        return httpx.Response(401, text=f"Invalid API key {secret}")

    store = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key=secret,
        max_retries=0,
        transport=httpx.MockTransport(handler),
        status_path=tmp_path / "s_auth.json",
    )
    res = await store.verify_connection()
    assert res["status"] == "auth_failed"
    assert res["status_label"] == "Authentication failed"
    # New sb_secret_ keys authenticate via apikey header (no Bearer wrapper)
    assert seen_headers[0]["apikey"] == secret
    assert "authorization" not in seen_headers[0]
    assert secret not in json.dumps(res)
    assert secret not in (tmp_path / "s_auth.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_permission_denied_and_schema_missing(tmp_path: Path):
    def rls_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="new row violates row-level security policy")

    s_rls = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key="eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYW5vbiJ9.sig",
        max_retries=0,
        transport=httpx.MockTransport(rls_handler),
        status_path=tmp_path / "s_rls.json",
    )
    r1 = await s_rls.verify_connection()
    assert r1["status"] == "permission_denied"
    assert r1["status_label"] == "Permission denied"

    def missing_tbl_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text='{"code":"PGRST205","message":"Could not find the table"}')

    s_tbl = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key="eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig",
        max_retries=0,
        transport=httpx.MockTransport(missing_tbl_handler),
        status_path=tmp_path / "s_tbl.json",
    )
    r2 = await s_tbl.verify_connection()
    assert r2["status"] == "schema_missing"
    assert r2["status_label"] == "Schema missing"


@pytest.mark.asyncio
async def test_read_write_readback_cleanup_and_restart_persistence(tmp_path: Path):
    db = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and "swarm_blackboards" in str(req.url) and "eq.__repomind_verify__" in str(req.url):
            key = req.url.params.get("repo_key", "").removeprefix("eq.")
            return httpx.Response(200, json=[db[key]] if key in db else [])
        if req.method == "GET":
            return httpx.Response(200, json=[])
        if req.method == "POST" and "swarm_blackboards" in str(req.url):
            body = json.loads(req.content.decode("utf-8"))
            db[body["repo_key"]] = body
            return httpx.Response(201, text="")
        if req.method == "DELETE" and "swarm_blackboards" in str(req.url):
            key = req.url.params.get("repo_key", "").removeprefix("eq.")
            db.pop(key, None)
            return httpx.Response(204, text="")
        return httpx.Response(404, text="unexpected")

    status_file = tmp_path / "sb_status.json"
    store = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key="eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig",
        max_retries=1,
        backoff_seconds=0.01,
        transport=httpx.MockTransport(handler),
        status_path=status_file,
    )
    res = await store.verify_connection()
    assert res["status"] == "connected_read_write_verified"
    assert res["read_verified"] is True
    assert res["write_verified"] is True
    assert res["cleanup_verified"] is True
    assert db == {}  # Verification record cleaned up!

    # Delete refuses non-verification keys
    bad_del = await store.delete_verification_record("pallets/flask")
    assert bad_del.ok is False and bad_del.error_state == "permission_denied"

    # Restart persistence: fresh instance reloads persisted verified status
    store2 = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key="eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig",
        status_path=status_file,
    )
    st = store2.get_status_dict()
    assert st["status"] == "connected_read_write_verified"
    assert st["checked_at"] == res["checked_at"]


@pytest.mark.asyncio
async def test_retry_on_transient_503_and_timeout_fallback(tmp_path: Path):
    attempts = {"n": 0}

    def flaky(req: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] < 2:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json=[])

    s_flaky = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key="sb_secret_abc",
        max_retries=2,
        backoff_seconds=0.01,
        transport=httpx.MockTransport(flaky),
        status_path=tmp_path / "flaky.json",
    )
    r = await s_flaky.fetch_repository("acme/demo")
    assert r.ok is True and attempts["n"] == 2

    def timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    s_to = SupabaseStore(
        supabase_url="https://demo.supabase.co",
        service_role_key="sb_secret_abc",
        max_retries=1,
        backoff_seconds=0.01,
        transport=httpx.MockTransport(timeout_handler),
        status_path=tmp_path / "to.json",
    )
    r2 = await s_to.verify_connection()
    assert r2["status"] == "connection_error"


@pytest.mark.asyncio
async def test_live_supabase_verify_connection_isolated(tmp_path: Path):
    """REAL (non-mocked) read + isolated write/read-back/delete verification when configured."""
    get_settings.cache_clear()
    settings = get_settings()
    if not settings.supabase_configured:
        pytest.skip("Supabase credentials not configured in this environment")
    store = SupabaseStore(status_path=tmp_path / "live_status.json")
    res = await store.verify_connection()
    assert res["status"] == "connected_read_write_verified"
    assert res["read_verified"] is True
    assert res["write_verified"] is True
    assert res["cleanup_verified"] is True
    assert all(v["ok"] is True for v in res["tables"].values())
