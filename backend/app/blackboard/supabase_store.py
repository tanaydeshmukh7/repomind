from __future__ import annotations

import asyncio
import json
import logging
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.irys_adapter import scrub_sensitive

logger = logging.getLogger(__name__)

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_VERIFY_PREFIX = "__repomind_verify__/"

SupabaseStatusState = Literal[
    "not_configured",
    "configured_unverified",
    "connected_read_verified",
    "connected_read_write_verified",
    "auth_failed",
    "permission_denied",
    "schema_missing",
    "connection_error",
]

SUPABASE_STATE_LABELS: Dict[SupabaseStatusState, str] = {
    "not_configured": "Not configured",
    "configured_unverified": "Configured — not verified",
    "connected_read_verified": "Connected — read verified",
    "connected_read_write_verified": "Connected — read/write verified",
    "auth_failed": "Authentication failed",
    "permission_denied": "Permission denied",
    "schema_missing": "Schema missing",
    "connection_error": "Connection error",
}

_REQUIRED_TABLES: Dict[str, str] = {
    "swarm_blackboards": "repo_key,state_json,iteration,updated_at",
    "repositories": "repo_key,owner,name,url,default_branch,metadata,readme,updated_at",
    "chat_messages": "id,repo_key,session_id,role,content,sources,provider,created_at",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_supabase_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.scheme not in {"https", "http"}:
        return False
    if not parsed.hostname or parsed.username or parsed.password:
        return False
    return True


def detect_key_kind(key: str) -> str:
    clean = (key or "").strip()
    if not clean:
        return "missing"
    if clean.startswith("sb_secret_"):
        return "secret_key"
    if clean.startswith("sb_publishable_"):
        return "publishable_key"
    if clean.startswith("eyJ") and clean.count(".") == 2:
        return "jwt"
    return "custom"


def _classify_supabase_failure(status_code: Optional[int], body: str) -> SupabaseStatusState:
    lower = (body or "").lower()
    if status_code is None:
        return "connection_error"
    if status_code == 401:
        return "auth_failed"
    if status_code == 403 or "row-level security" in lower or "permission denied" in lower or "42501" in lower:
        return "permission_denied"
    if (
        status_code == 404
        or "pgrst205" in lower
        or "pgrst204" in lower
        or "could not find the table" in lower
        or "does not exist" in lower
        or "schema cache" in lower
    ):
        return "schema_missing"
    return "connection_error"


@dataclass
class SupabaseResult:
    """Explicit result envelope — database failures are never silently swallowed."""

    ok: bool
    status_code: Optional[int] = None
    data: Any = None
    error: Optional[str] = None
    attempts: int = 0
    error_state: Optional[SupabaseStatusState] = None


class SupabaseStore:
    """
    Backend-only Supabase PostgREST client covering all three tables in
    `backend/supabase_schema.sql`:
      - public.swarm_blackboards
      - public.repositories
      - public.chat_messages

    Supports both legacy JWT (`service_role`) keys and new Supabase `sb_secret_...`
    keys safely on the backend only. Never exposes or logs credentials.
    """

    def __init__(
        self,
        *,
        supabase_url: Optional[str] = None,
        service_role_key: Optional[str] = None,
        timeout_seconds: float = 8.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.25,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        status_path: Optional[Path] = None,
    ) -> None:
        settings = get_settings()
        self._url = (settings.supabase_url if supabase_url is None else supabase_url).strip().rstrip("/")
        self._key = (
            settings.supabase_service_role_key if service_role_key is None else service_role_key
        ).strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = max(0.01, backoff_seconds)
        self._transport = transport
        self.status_path = (
            Path(status_path)
            if status_path is not None
            else (settings.unified_blackboard_path / "_sync" / "supabase_status.json")
        )
        self._cached_verification: Optional[Dict[str, Any]] = None
        self._load_verification_cache()

    @property
    def configured(self) -> bool:
        return bool(self._url and self._key)

    @property
    def key_kind(self) -> str:
        return detect_key_kind(self._key)

    def _headers(self, *, prefer: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "apikey": self._key,
            "Content-Type": "application/json",
        }
        # Legacy JWT keys use Authorization: Bearer; new sb_secret_/sb_publishable_ keys authenticate via apikey.
        if self.key_kind == "jwt" or self.key_kind == "custom":
            headers["Authorization"] = f"Bearer {self._key}"
        if prefer:
            headers["Prefer"] = prefer
        return headers

    def _scrub(self, text: str) -> str:
        return scrub_sensitive(text, self._key)

    def _load_verification_cache(self) -> None:
        if not self.status_path.exists():
            return
        try:
            raw = json.loads(self.status_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._cached_verification = raw
        except (OSError, json.JSONDecodeError):
            self._cached_verification = None

    def _save_verification_cache(self, payload: Dict[str, Any]) -> None:
        self._cached_verification = payload
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.status_path)
        except OSError as exc:
            logger.warning("Failed to persist Supabase verification metadata: %s", exc)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        prefer: Optional[str] = None,
    ) -> SupabaseResult:
        if not self.configured:
            return SupabaseResult(
                ok=False,
                error="Supabase is not configured (missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY).",
                error_state="not_configured",
                attempts=0,
            )
        if not validate_supabase_url(self._url):
            return SupabaseResult(
                ok=False,
                error="SUPABASE_URL is invalid. Expected a valid https:// URL without embedded credentials.",
                error_state="connection_error",
                attempts=0,
            )

        url = f"{self._url}{path}"
        headers = self._headers(prefer=prefer)
        total_attempts = self.max_retries + 1
        last_err: Optional[str] = None
        last_status: Optional[int] = None

        async with httpx.AsyncClient(timeout=self.timeout_seconds, transport=self._transport) as client:
            for attempt in range(1, total_attempts + 1):
                try:
                    resp = await client.request(method, url, headers=headers, params=params, json=json_body)
                except (httpx.TimeoutException, httpx.RequestError) as exc:
                    last_err = self._scrub(f"Supabase {method} {path} failed: {exc}")
                    last_status = None
                    if attempt >= total_attempts:
                        logger.warning("%s (attempts=%d)", last_err, attempt)
                        return SupabaseResult(
                            ok=False,
                            error=last_err,
                            error_state="connection_error",
                            attempts=attempt,
                        )
                    delay = self.backoff_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.05)
                    await asyncio.sleep(min(delay, 3.0))
                    continue

                last_status = resp.status_code
                if resp.status_code in _RETRYABLE_STATUSES and attempt < total_attempts:
                    last_err = self._scrub(f"Supabase HTTP {resp.status_code} on {method} {path}")
                    delay = self.backoff_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.05)
                    await asyncio.sleep(min(delay, 3.0))
                    continue

                if resp.status_code >= 400:
                    body = self._scrub((resp.text or "")[:240])
                    err_state = _classify_supabase_failure(resp.status_code, body)
                    err_msg = f"Supabase HTTP {resp.status_code} on {method} {path}" + (f": {body}" if body else "")
                    logger.warning("%s (attempts=%d)", err_msg, attempt)
                    return SupabaseResult(
                        ok=False,
                        status_code=resp.status_code,
                        error=err_msg,
                        error_state=err_state,
                        attempts=attempt,
                    )

                parsed: Any = None
                if resp.text and resp.text.strip():
                    try:
                        parsed = resp.json()
                    except ValueError:
                        parsed = None
                return SupabaseResult(ok=True, status_code=resp.status_code, data=parsed, attempts=attempt)

        return SupabaseResult(
            ok=False,
            status_code=last_status,
            error=last_err or "Supabase request failed.",
            error_state=_classify_supabase_failure(last_status, last_err or ""),
            attempts=total_attempts,
        )

    # ------------------------------------------------------------------
    # public.swarm_blackboards
    # ------------------------------------------------------------------

    async def upsert_blackboard(
        self,
        repo_key: str,
        state_json: Dict[str, Any],
        iteration: int,
        updated_at: str,
    ) -> SupabaseResult:
        body = {
            "repo_key": repo_key.lower(),
            "state_json": state_json,
            "iteration": int(iteration),
            "updated_at": updated_at,
        }
        return await self._request(
            "POST",
            "/rest/v1/swarm_blackboards",
            json_body=body,
            prefer="resolution=merge-duplicates",
        )

    async def fetch_blackboard(self, repo_key: str) -> SupabaseResult:
        res = await self._request(
            "GET",
            "/rest/v1/swarm_blackboards",
            params={
                "repo_key": f"eq.{repo_key.lower()}",
                "select": "repo_key,state_json,iteration,updated_at",
                "limit": "1",
            },
        )
        if not res.ok:
            return res
        rows = res.data if isinstance(res.data, list) else []
        return SupabaseResult(ok=True, status_code=res.status_code, data=rows[0] if rows else None, attempts=res.attempts)

    async def delete_verification_record(self, repo_key: str) -> SupabaseResult:
        """Delete strictly isolated verification records created by verify_connection()."""
        if not repo_key.startswith(_VERIFY_PREFIX):
            return SupabaseResult(
                ok=False,
                error="Refusing to delete non-verification Supabase record.",
                error_state="permission_denied",
            )
        return await self._request(
            "DELETE",
            "/rest/v1/swarm_blackboards",
            params={"repo_key": f"eq.{repo_key.lower()}"},
        )

    # ------------------------------------------------------------------
    # public.repositories
    # ------------------------------------------------------------------

    async def upsert_repository(
        self,
        *,
        repo_key: str,
        owner: str,
        name: str,
        url: str,
        default_branch: str = "main",
        metadata: Optional[Dict[str, Any]] = None,
        readme: str = "",
        updated_at: Optional[str] = None,
    ) -> SupabaseResult:
        body: Dict[str, Any] = {
            "repo_key": repo_key.lower(),
            "owner": owner,
            "name": name,
            "url": url,
            "default_branch": default_branch,
            "metadata": dict(metadata or {}),
            "readme": readme,
        }
        if updated_at:
            body["updated_at"] = updated_at
        return await self._request(
            "POST",
            "/rest/v1/repositories",
            json_body=body,
            prefer="resolution=merge-duplicates",
        )

    async def fetch_repository(self, repo_key: str) -> SupabaseResult:
        res = await self._request(
            "GET",
            "/rest/v1/repositories",
            params={
                "repo_key": f"eq.{repo_key.lower()}",
                "select": "repo_key,owner,name,url,default_branch,metadata,readme,updated_at",
                "limit": "1",
            },
        )
        if not res.ok:
            return res
        rows = res.data if isinstance(res.data, list) else []
        return SupabaseResult(ok=True, status_code=res.status_code, data=rows[0] if rows else None, attempts=res.attempts)

    # ------------------------------------------------------------------
    # public.chat_messages (with deterministic ID deduplication)
    # ------------------------------------------------------------------

    @staticmethod
    def deterministic_message_id(repo_key: str, session_id: str, role: str, content: str, turn_key: Optional[str] = None) -> str:
        basis = f"{repo_key.lower()}|{session_id}|{role}|{content.strip()}|{turn_key or ''}"
        return str(uuid.uuid5(uuid.NAMESPACE_URL, basis))

    async def insert_chat_message(
        self,
        *,
        repo_key: str,
        session_id: str,
        role: str,
        content: str,
        sources: Optional[List[Dict[str, Any]]] = None,
        provider: str = "local",
        message_id: Optional[str] = None,
    ) -> SupabaseResult:
        if role not in ("user", "assistant", "system"):
            return SupabaseResult(ok=False, error=f"Invalid chat role: '{role}'.")
        msg_id = message_id or self.deterministic_message_id(repo_key, session_id, role, content)
        body = {
            "id": msg_id,
            "repo_key": repo_key.lower(),
            "session_id": session_id,
            "role": role,
            "content": content,
            "sources": list(sources or []),
            "provider": provider,
        }
        return await self._request(
            "POST",
            "/rest/v1/chat_messages",
            json_body=body,
            prefer="resolution=ignore-duplicates",
        )

    async def fetch_chat_messages(
        self,
        repo_key: str,
        session_id: str,
        *,
        limit: int = 50,
    ) -> SupabaseResult:
        res = await self._request(
            "GET",
            "/rest/v1/chat_messages",
            params={
                "repo_key": f"eq.{repo_key.lower()}",
                "session_id": f"eq.{session_id}",
                "select": "id,repo_key,session_id,role,content,sources,provider,created_at",
                "order": "created_at.asc",
                "limit": str(min(max(limit, 1), 200)),
            },
        )
        if not res.ok:
            return res
        rows = res.data if isinstance(res.data, list) else []
        return SupabaseResult(ok=True, status_code=res.status_code, data=rows, attempts=res.attempts)

    # ------------------------------------------------------------------
    # Live Verification & Honest Status
    # ------------------------------------------------------------------

    async def verify_connection(self) -> Dict[str, Any]:
        """
        Genuine end-to-end Supabase verification:
        1. Validates URL & key presence.
        2. Reads all three required tables (`swarm_blackboards`, `repositories`, `chat_messages`).
        3. Runs an isolated write → read-back → delete roundtrip on `swarm_blackboards`
           under `__repomind_verify__/<uuid>` (never touches user data).
        4. Persists result + timestamp for UI status across restarts.
        """
        checked_at = _utc_now()
        if not self.configured:
            payload = {
                "configured": False,
                "status": "not_configured",
                "status_label": SUPABASE_STATE_LABELS["not_configured"],
                "key_kind": "missing",
                "read_verified": False,
                "write_verified": False,
                "cleanup_verified": False,
                "tables": {},
                "checked_at": checked_at,
                "error": "SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY is missing in backend/.env.",
                "note": "Not configured. Local JSON blackboard fallback is active.",
            }
            self._save_verification_cache(payload)
            return payload

        if not validate_supabase_url(self._url):
            payload = {
                "configured": True,
                "status": "connection_error",
                "status_label": SUPABASE_STATE_LABELS["connection_error"],
                "key_kind": self.key_kind,
                "read_verified": False,
                "write_verified": False,
                "cleanup_verified": False,
                "tables": {},
                "checked_at": checked_at,
                "error": "SUPABASE_URL is invalid. Expected https://<project>.supabase.co without embedded credentials.",
                "note": "Connection error — check SUPABASE_URL in backend/.env.",
            }
            self._save_verification_cache(payload)
            return payload

        tables_report: Dict[str, Dict[str, Any]] = {}
        first_error_state: Optional[SupabaseStatusState] = None
        first_error_msg: Optional[str] = None
        all_reads_ok = True

        for tbl, cols in _REQUIRED_TABLES.items():
            res = await self._request(
                "GET",
                f"/rest/v1/{tbl}",
                params={"select": cols, "limit": "1"},
            )
            if res.ok:
                tables_report[tbl] = {"ok": True, "status_code": res.status_code, "error": None}
            else:
                all_reads_ok = False
                st = res.error_state or _classify_supabase_failure(res.status_code, res.error or "")
                tables_report[tbl] = {"ok": False, "status_code": res.status_code, "error": self._scrub(res.error or ""), "state": st}
                if first_error_state is None:
                    first_error_state = st
                    first_error_msg = self._scrub(res.error or "")

        if not all_reads_ok:
            final_state = first_error_state or "connection_error"
            payload = {
                "configured": True,
                "status": final_state,
                "status_label": SUPABASE_STATE_LABELS[final_state],
                "key_kind": self.key_kind,
                "read_verified": False,
                "write_verified": False,
                "cleanup_verified": False,
                "tables": tables_report,
                "checked_at": checked_at,
                "error": first_error_msg,
                "note": (
                    "Apply backend/supabase_schema.sql in your Supabase SQL Editor."
                    if final_state == "schema_missing"
                    else f"{SUPABASE_STATE_LABELS[final_state]} — see error details below."
                ),
            }
            self._save_verification_cache(payload)
            return payload

        # Isolated write -> read-back -> delete roundtrip
        verify_key = f"{_VERIFY_PREFIX}{uuid.uuid4().hex[:12]}"
        marker = uuid.uuid4().hex
        up_res = await self.upsert_blackboard(
            verify_key,
            {"verification": True, "marker": marker, "source": "repomind_verify"},
            iteration=0,
            updated_at=checked_at,
        )
        if not up_res.ok:
            err_state = up_res.error_state or "permission_denied"
            payload = {
                "configured": True,
                "status": "connected_read_verified",
                "status_label": SUPABASE_STATE_LABELS["connected_read_verified"],
                "key_kind": self.key_kind,
                "read_verified": True,
                "write_verified": False,
                "cleanup_verified": False,
                "tables": tables_report,
                "checked_at": checked_at,
                "error": self._scrub(f"Write check failed ({SUPABASE_STATE_LABELS[err_state]}): {up_res.error}"),
                "note": "Read succeeded on all 3 tables, but isolated write verification failed.",
            }
            self._save_verification_cache(payload)
            return payload

        rd_res = await self.fetch_blackboard(verify_key)
        read_back_ok = bool(
            rd_res.ok
            and isinstance(rd_res.data, dict)
            and isinstance(rd_res.data.get("state_json"), dict)
            and rd_res.data["state_json"].get("marker") == marker
        )
        del_res = await self.delete_verification_record(verify_key)
        cleanup_ok = del_res.ok

        if read_back_ok and cleanup_ok:
            payload = {
                "configured": True,
                "status": "connected_read_write_verified",
                "status_label": SUPABASE_STATE_LABELS["connected_read_write_verified"],
                "key_kind": self.key_kind,
                "read_verified": True,
                "write_verified": True,
                "cleanup_verified": True,
                "tables": tables_report,
                "checked_at": checked_at,
                "error": None,
                "note": "All 3 tables verified; isolated write, read-back, and cleanup succeeded.",
            }
        else:
            payload = {
                "configured": True,
                "status": "connected_read_verified",
                "status_label": SUPABASE_STATE_LABELS["connected_read_verified"],
                "key_kind": self.key_kind,
                "read_verified": True,
                "write_verified": read_back_ok,
                "cleanup_verified": cleanup_ok,
                "tables": tables_report,
                "checked_at": checked_at,
                "error": self._scrub(
                    (rd_res.error or del_res.error or "Read-back marker mismatch during verification.")
                ),
                "note": "Reads succeeded; write/cleanup verification was incomplete.",
            }
        self._save_verification_cache(payload)
        return payload

    def get_status_dict(self) -> Dict[str, Any]:
        """Return honest status without claiming connected merely because env vars exist."""
        if not self.configured:
            return {
                "configured": False,
                "status": "not_configured",
                "status_label": SUPABASE_STATE_LABELS["not_configured"],
                "key_kind": "missing",
                "read_verified": False,
                "write_verified": False,
                "cleanup_verified": False,
                "tables": list(_REQUIRED_TABLES.keys()),
                "table_checks": {},
                "checked_at": None,
                "error": None,
                "note": "Not configured. Local JSON blackboard fallback is active.",
            }
        cached = self._cached_verification
        if cached and cached.get("configured") is True:
            state = cached.get("status", "configured_unverified")
            if state not in SUPABASE_STATE_LABELS:
                state = "configured_unverified"
            return {
                "configured": True,
                "status": state,
                "status_label": SUPABASE_STATE_LABELS[state],  # type: ignore[index]
                "key_kind": self.key_kind,
                "read_verified": bool(cached.get("read_verified", False)),
                "write_verified": bool(cached.get("write_verified", False)),
                "cleanup_verified": bool(cached.get("cleanup_verified", False)),
                "tables": list(_REQUIRED_TABLES.keys()),
                "table_checks": cached.get("tables") or {},
                "checked_at": cached.get("checked_at"),
                "error": self._scrub(cached.get("error") or "") or None,
                "note": cached.get("note") or "Verification result loaded from backend status cache.",
            }
        return {
            "configured": True,
            "status": "configured_unverified",
            "status_label": SUPABASE_STATE_LABELS["configured_unverified"],
            "key_kind": self.key_kind,
            "read_verified": False,
            "write_verified": False,
            "cleanup_verified": False,
            "tables": list(_REQUIRED_TABLES.keys()),
            "table_checks": {},
            "checked_at": None,
            "error": None,
            "note": "Credentials are configured in backend/.env. Click 'Test Supabase Connection' to verify live read/write access.",
        }
