from __future__ import annotations

import asyncio
import logging
import random
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from app.config import get_settings
from app.irys_adapter import scrub_sensitive

logger = logging.getLogger(__name__)

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


@dataclass
class SupabaseResult:
    """Explicit result envelope — database failures are never silently swallowed."""

    ok: bool
    status_code: Optional[int] = None
    data: Any = None
    error: Optional[str] = None
    attempts: int = 0


class SupabaseStore:
    """
    Backend-only Supabase PostgREST client covering all three tables in
    `backend/supabase_schema.sql`:
      - public.swarm_blackboards
      - public.repositories
      - public.chat_messages

    Guarantees:
    - SUPABASE_SERVICE_ROLE_KEY is strictly backend-only and scrubbed from every error/log.
    - Enforces request timeouts and bounded exponential backoff retries on transient failures.
    - Never silently swallows errors; callers receive explicit SupabaseResult objects.
    - Deduplicates chat_messages before insertion.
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

    @property
    def configured(self) -> bool:
        return bool(self._url and self._key)

    def _headers(self, *, prefer: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "apikey": self._key,
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer
        return headers

    def _scrub(self, text: str) -> str:
        return scrub_sensitive(text, self._key)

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
            return SupabaseResult(ok=False, error="Supabase is not configured (missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY).", attempts=0)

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
                        return SupabaseResult(ok=False, error=last_err, attempts=attempt)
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
                    err_msg = f"Supabase HTTP {resp.status_code} on {method} {path}" + (f": {body}" if body else "")
                    logger.warning("%s (attempts=%d)", err_msg, attempt)
                    return SupabaseResult(ok=False, status_code=resp.status_code, error=err_msg, attempts=attempt)

                parsed: Any = None
                if resp.text and resp.text.strip():
                    try:
                        parsed = resp.json()
                    except ValueError:
                        parsed = None
                return SupabaseResult(ok=True, status_code=resp.status_code, data=parsed, attempts=attempt)

        return SupabaseResult(ok=False, status_code=last_status, error=last_err or "Supabase request failed.", attempts=total_attempts)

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
