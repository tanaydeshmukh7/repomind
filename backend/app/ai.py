from __future__ import annotations

import asyncio
import json
import random
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Generic, List, Optional, Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.irys_adapter import DedicatedIrysAdapter, scrub_sensitive
from app.schemas.models import IntegrationStatus


T = TypeVar("T", bound=BaseModel)

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
STRUCTURED_SCHEMAS = [
    "ExplainLLMOutput",
    "BugScanLLMOutput",
    "ChatLLMOutput",
    "ContributionLLMOutput",
]


class AIProviderError(Exception):
    """Typed error raised by AI provider adapters with retry classification."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "upstream_error",
        status_code: Optional[int] = None,
        retryable: bool = False,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.message = scrub_sensitive(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.attempts = attempts


@dataclass
class AIResult(Generic[T]):
    """Structured outcome returned to agents, carrying transparent fallback provenance."""

    data: Optional[T]
    provider_used: str
    is_ai_generated: bool = False
    fallback_reason: Optional[str] = None
    error_code: Optional[str] = None
    attempts: int = 0


def _extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def _retry_after_seconds(resp: httpx.Response, fallback_delay: float) -> float:
    raw = resp.headers.get("retry-after", "").strip()
    if raw:
        try:
            return min(max(float(raw), 0.05), 5.0)
        except ValueError:
            pass
    return min(fallback_delay, 5.0)


def _classify_http_error(status: int, body: str, provider_label: str) -> AIProviderError:
    snippet = (body or "").strip()[:240]
    if status in (401, 403):
        return AIProviderError(
            f"{provider_label} rejected credentials (HTTP {status}).",
            code="auth_failed",
            status_code=status,
            retryable=False,
        )
    if status == 429:
        return AIProviderError(
            f"{provider_label} rate limit exceeded (HTTP 429).",
            code="rate_limited",
            status_code=status,
            retryable=True,
        )
    if status in _RETRYABLE_STATUS_CODES:
        return AIProviderError(
            f"{provider_label} temporarily unavailable (HTTP {status}).",
            code="upstream_error",
            status_code=status,
            retryable=True,
        )
    return AIProviderError(
        f"{provider_label} returned HTTP {status}: {snippet}" if snippet else f"{provider_label} returned HTTP {status}.",
        code="upstream_error",
        status_code=status,
        retryable=False,
    )


async def _post_with_retry(
    *,
    url: str,
    headers: Dict[str, str],
    json_payload: Dict[str, Any],
    provider_label: str,
    params: Optional[Dict[str, Any]] = None,
    timeout_seconds: Optional[float] = None,
    max_retries: Optional[int] = None,
    backoff_seconds: Optional[float] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> tuple[Dict[str, Any], int]:
    """Execute an HTTP POST with timeout, exponential backoff, jitter, and transient retries."""
    settings = get_settings()
    timeout = timeout_seconds if timeout_seconds is not None else settings.ai_timeout_seconds
    retries = max(0, max_retries if max_retries is not None else settings.ai_max_retries)
    base_backoff = max(0.0, backoff_seconds if backoff_seconds is not None else settings.ai_retry_backoff_seconds)

    total_attempts = retries + 1
    last_error: Optional[AIProviderError] = None

    async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
        for attempt in range(1, total_attempts + 1):
            try:
                resp = await client.post(url, headers=headers, params=params, json=json_payload)
            except httpx.TimeoutException as exc:
                last_error = AIProviderError(
                    f"{provider_label} request timed out after {timeout:.1f}s.",
                    code="timeout",
                    retryable=True,
                    attempts=attempt,
                )
                if attempt >= total_attempts:
                    raise last_error from exc
                delay = base_backoff * (2 ** (attempt - 1)) + random.uniform(0, 0.1 * base_backoff)
                await asyncio.sleep(min(delay, 5.0))
                continue
            except httpx.RequestError as exc:
                last_error = AIProviderError(
                    f"Network error contacting {provider_label}: {exc}",
                    code="network_error",
                    retryable=True,
                    attempts=attempt,
                )
                if attempt >= total_attempts:
                    raise last_error from exc
                delay = base_backoff * (2 ** (attempt - 1)) + random.uniform(0, 0.1 * base_backoff)
                await asyncio.sleep(min(delay, 5.0))
                continue

            if resp.status_code >= 400:
                err = _classify_http_error(resp.status_code, resp.text, provider_label)
                err.attempts = attempt
                if err.retryable and attempt < total_attempts:
                    last_error = err
                    fallback_delay = base_backoff * (2 ** (attempt - 1)) + random.uniform(0, 0.1 * base_backoff)
                    await asyncio.sleep(_retry_after_seconds(resp, fallback_delay))
                    continue
                raise err

            try:
                data = resp.json()
            except ValueError as exc:
                raise AIProviderError(
                    f"{provider_label} returned invalid JSON body.",
                    code="malformed_response",
                    status_code=resp.status_code,
                    retryable=False,
                    attempts=attempt,
                ) from exc

            if not isinstance(data, dict):
                raise AIProviderError(
                    f"{provider_label} returned unexpected JSON payload type.",
                    code="malformed_response",
                    status_code=resp.status_code,
                    retryable=False,
                    attempts=attempt,
                )
            return data, attempt

    raise last_error or AIProviderError(f"{provider_label} failed unexpectedly.", attempts=total_attempts)


class BaseAIProvider(ABC):
    """Interchangeable AI provider interface so any backend model can be plugged in."""

    name: str
    label: str
    is_live_llm: bool

    def __init__(self, *, timeout_seconds: Optional[float] = None, max_retries: Optional[int] = None, backoff_seconds: Optional[float] = None, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.transport = transport
        self.last_attempts: int = 0

    @abstractmethod
    async def generate(self, system_prompt: str, user_prompt: str, expect_json: bool = False) -> Optional[str]:
        """Generate a completion or return None when using deterministic local analysis."""


class LocalHeuristicProvider(BaseAIProvider):
    """Zero-key deterministic local provider for static/AST analysis and structured summaries."""

    name = "local"
    label = "Local Static & Heuristic Engine"
    is_live_llm = False

    async def generate(self, system_prompt: str, user_prompt: str, expect_json: bool = False) -> Optional[str]:
        self.last_attempts = 0
        return None


class OpenAICompatibleProvider(BaseAIProvider):
    """Works with OpenAI, Groq, OpenRouter, or self-hosted OpenAI-compatible endpoints."""

    name = "openai_compatible"
    label = "OpenAI-Compatible LLM"
    is_live_llm = True

    def __init__(self, api_key: str, base_url: str, model: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    async def generate(self, system_prompt: str, user_prompt: str, expect_json: bool = False) -> Optional[str]:
        if not self.api_key:
            raise AIProviderError(
                "AI_API_KEY is not configured for openai_compatible provider.",
                code="unconfigured",
                retryable=False,
            )
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
        }
        if expect_json:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data, attempts = await _post_with_retry(
            url=f"{self.base_url}/chat/completions",
            headers=headers,
            json_payload=payload,
            provider_label=self.label,
            timeout_seconds=self.timeout_seconds,
            max_retries=self.max_retries,
            backoff_seconds=self.backoff_seconds,
            transport=self.transport,
        )
        self.last_attempts = attempts
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIProviderError(
                f"{self.label} returned malformed completion payload.",
                code="malformed_response",
                retryable=False,
                attempts=attempts,
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise AIProviderError(
                f"{self.label} returned an empty completion.",
                code="malformed_response",
                retryable=False,
                attempts=attempts,
            )
        return content


class GeminiProvider(BaseAIProvider):
    """Official Google Gemini generateContent REST adapter."""

    name = "gemini"
    label = "Google Gemini"
    is_live_llm = True

    def __init__(self, api_key: str, model: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.api_key = api_key
        self.model = model

    async def generate(self, system_prompt: str, user_prompt: str, expect_json: bool = False) -> Optional[str]:
        if not self.api_key:
            raise AIProviderError(
                "GEMINI_API_KEY is not configured.",
                code="unconfigured",
                retryable=False,
            )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        generation_config: Dict[str, Any] = {"temperature": 0.2}
        if expect_json:
            generation_config["responseMimeType"] = "application/json"
        payload: Dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": generation_config,
        }
        data, attempts = await _post_with_retry(
            url=url,
            headers={"Content-Type": "application/json"},
            params={"key": self.api_key},
            json_payload=payload,
            provider_label=self.label,
            timeout_seconds=self.timeout_seconds,
            max_retries=self.max_retries,
            backoff_seconds=self.backoff_seconds,
            transport=self.transport,
        )
        self.last_attempts = attempts
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        except (KeyError, IndexError, TypeError) as exc:
            raise AIProviderError(
                f"{self.label} returned malformed candidates payload.",
                code="malformed_response",
                retryable=False,
                attempts=attempts,
            ) from exc
        if not text.strip():
            raise AIProviderError(
                f"{self.label} returned an empty completion.",
                code="malformed_response",
                retryable=False,
                attempts=attempts,
            )
        return text


class IrysAdapter(BaseAIProvider):
    """
    Wrapper delegating to DedicatedIrysAdapter so `ai.py` and the swarm share a single
    source of truth for Irys connection state, credential scrubbing, and unverified refusal.
    """

    name = "irys"
    label = "Irys AI Interface (Integration Pending)"
    is_live_llm = False

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        protocol_verified: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.delegate = DedicatedIrysAdapter(
            api_key=api_key,
            base_url=base_url,
            model=model,
            protocol_verified=protocol_verified,
            timeout_seconds=self.timeout_seconds,
            provider_selected=True,
        )
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.protocol_verified = protocol_verified

    @property
    def connection_state(self) -> str:
        return self.delegate.connection_state

    async def generate(self, system_prompt: str, user_prompt: str, expect_json: bool = False) -> Optional[str]:
        self.last_attempts = 0
        res = await self.delegate.sync_research_context(repo_key="pending", blackboard_packet={})
        raise AIProviderError(
            res.message,
            code=res.error_code or "unverified",
            retryable=False,
        )


def get_ai_provider() -> BaseAIProvider:
    settings = get_settings()
    choice = settings.ai_provider.strip().lower()
    if choice == "openai_compatible":
        if not settings.ai_api_key.strip():
            return LocalHeuristicProvider()
        return OpenAICompatibleProvider(
            api_key=settings.ai_api_key.strip(),
            base_url=settings.ai_base_url.strip(),
            model=settings.ai_model.strip(),
            timeout_seconds=settings.ai_timeout_seconds,
            max_retries=settings.ai_max_retries,
            backoff_seconds=settings.ai_retry_backoff_seconds,
        )
    if choice == "gemini":
        if not settings.gemini_api_key.strip():
            return LocalHeuristicProvider()
        return GeminiProvider(
            api_key=settings.gemini_api_key.strip(),
            model=settings.gemini_model.strip(),
            timeout_seconds=settings.ai_timeout_seconds,
            max_retries=settings.ai_max_retries,
            backoff_seconds=settings.ai_retry_backoff_seconds,
        )
    if choice == "irys":
        return IrysAdapter(
            api_key=settings.irys_api_key.strip(),
            base_url=settings.irys_api_base_url.strip(),
            model=settings.irys_model.strip(),
            protocol_verified=settings.irys_protocol_verified,
        )
    return LocalHeuristicProvider()


def _missing_key_reason(choice: str) -> Optional[str]:
    if choice == "openai_compatible":
        return "AI_PROVIDER=openai_compatible selected, but AI_API_KEY is missing; fell back to local deterministic engine."
    if choice == "gemini":
        return "AI_PROVIDER=gemini selected, but GEMINI_API_KEY is missing; fell back to local deterministic engine."
    if choice == "irys":
        return (
            "Irys AI hosted API integration is pending official credentials/endpoint docs; "
            "used local deterministic engine with Stateful Swarm blackboard."
        )
    return None


async def generate_structured(
    schema_cls: Type[T],
    system_prompt: str,
    user_prompt: str,
    *,
    provider: Optional[BaseAIProvider] = None,
) -> AIResult[T]:
    """Run provider expecting JSON and validate strictly against a Pydantic schema."""
    settings = get_settings()
    active = provider if provider is not None else get_ai_provider()
    configured_choice = settings.ai_provider.strip().lower()

    if not active.is_live_llm:
        reason = None
        code = None
        if active.name == "irys":
            try:
                await active.generate(system_prompt, user_prompt, expect_json=True)
            except AIProviderError as exc:
                reason = exc.message
                code = exc.code
        elif provider is None:
            reason = _missing_key_reason(configured_choice)
            code = "unconfigured" if reason else None
        return AIResult(
            data=None,
            provider_used="local",
            is_ai_generated=False,
            fallback_reason=reason,
            error_code=code,
            attempts=0,
        )

    try:
        raw = await active.generate(system_prompt, user_prompt, expect_json=True)
    except AIProviderError as exc:
        return AIResult(
            data=None,
            provider_used="local",
            is_ai_generated=False,
            fallback_reason=exc.message,
            error_code=exc.code,
            attempts=exc.attempts,
        )

    if not raw:
        return AIResult(
            data=None,
            provider_used="local",
            is_ai_generated=False,
            fallback_reason=f"{active.label} returned an empty response.",
            error_code="malformed_response",
            attempts=active.last_attempts,
        )

    parsed_dict = _extract_json_block(raw)
    if not parsed_dict:
        return AIResult(
            data=None,
            provider_used="local",
            is_ai_generated=False,
            fallback_reason=f"{active.label} returned non-JSON output; fell back to local analysis.",
            error_code="malformed_response",
            attempts=active.last_attempts,
        )

    try:
        validated = schema_cls.model_validate(parsed_dict)
    except ValidationError as exc:
        first_err = exc.errors()[0].get("loc", ()) if exc.errors() else ()
        return AIResult(
            data=None,
            provider_used="local",
            is_ai_generated=False,
            fallback_reason=f"{active.label} JSON failed {schema_cls.__name__} schema check ({'.'.join(str(x) for x in first_err)}).",
            error_code="malformed_response",
            attempts=active.last_attempts,
        )

    return AIResult(
        data=validated,
        provider_used=active.name,
        is_ai_generated=True,
        fallback_reason=None,
        error_code=None,
        attempts=active.last_attempts,
    )


async def generate_json_safe(
    system_prompt: str,
    user_prompt: str,
    *,
    provider: Optional[BaseAIProvider] = None,
) -> tuple[Optional[Dict[str, Any]], str, Optional[str]]:
    """Backward-compatible helper returning raw validated dict JSON."""
    settings = get_settings()
    active = provider if provider is not None else get_ai_provider()
    configured_choice = settings.ai_provider.strip().lower()

    if not active.is_live_llm:
        reason = _missing_key_reason(configured_choice) if provider is None or active.name == "irys" else None
        return None, "local", reason
    try:
        raw = await active.generate(system_prompt, user_prompt, expect_json=True)
        if not raw:
            return None, "local", f"{active.label} returned empty response."
        parsed = _extract_json_block(raw)
        if not parsed:
            return None, "local", f"{active.label} response was not valid JSON."
        return parsed, active.name, None
    except AIProviderError as exc:
        return None, "local", exc.message


async def generate_text_safe(
    system_prompt: str,
    user_prompt: str,
    *,
    provider: Optional[BaseAIProvider] = None,
) -> tuple[Optional[str], str, Optional[str]]:
    """Run active AI provider expecting plain markdown text with retries and safe fallback."""
    settings = get_settings()
    active = provider if provider is not None else get_ai_provider()
    configured_choice = settings.ai_provider.strip().lower()

    if not active.is_live_llm:
        reason = _missing_key_reason(configured_choice) if provider is None or active.name == "irys" else None
        return None, "local", reason
    try:
        raw = await active.generate(system_prompt, user_prompt, expect_json=False)
        if not raw:
            return None, "local", f"{active.label} returned empty response."
        return raw.strip(), active.name, None
    except AIProviderError as exc:
        return None, "local", exc.message


def get_integration_status() -> IntegrationStatus:
    settings = get_settings()
    provider = get_ai_provider()
    choice = settings.ai_provider.strip().lower()
    irys_adapter = DedicatedIrysAdapter()
    irys_details = irys_adapter.safe_status_dict()

    # Check whether the self-hosted Gemini-powered Irys Stateful Swarms runtime is configured
    # without spawning a subprocess probe during sync status checks.
    from app.irys_swarms_runtime import get_irys_swarms_runtime
    swarms_rt = get_irys_swarms_runtime()
    swarms_files_ok, _ = swarms_rt._runtime_files_present()
    swarms_gemini_ready = bool(swarms_files_ok and settings.gemini_configured and swarms_rt._last_gemini_status == "valid")
    swarms_configured = bool(swarms_files_ok and settings.gemini_configured)

    # Enrich use-case routing metadata so UI does not falsely show "Pending API" when
    # a live AI_PROVIDER or Gemini-powered Irys Stateful Swarms runtime is already ready.
    active_ai_route: Optional[str] = None
    if provider.is_live_llm:
        active_ai_route = provider.label
    elif swarms_gemini_ready or swarms_configured:
        active_ai_route = "Irys Stateful Swarms (Gemini)"

    enriched_use_cases = []
    for uc in irys_details.get("use_cases", []):
        item = dict(uc)
        if item.get("status") == "active_local_blackboard":
            item["routing_status"] = "active_local_blackboard"
            item["routed_via"] = "Blackboard MCP / Local Blackboard"
            item["routing_label"] = "Active (local blackboard)"
        elif provider.is_live_llm:
            item["routing_status"] = "active_provider"
            item["routed_via"] = provider.label
            item["routing_label"] = f"Active ({provider.name})"
        elif swarms_gemini_ready:
            item["routing_status"] = "active_swarms_gemini"
            item["routed_via"] = "Irys Stateful Swarms (Gemini)"
            item["routing_label"] = "Active (Irys Swarms · Gemini)"
        elif swarms_configured:
            item["routing_status"] = "active_swarms_gemini"
            item["routed_via"] = "Irys Stateful Swarms (Gemini)"
            item["routing_label"] = "Routed to Gemini (verify key)"
        elif choice == "irys":
            item["routing_status"] = "pending_api"
            item["routed_via"] = None
            item["routing_label"] = "Interface ready · Pending API"
        else:
            item["routing_status"] = "optional_pending_api"
            item["routed_via"] = "Local Static & Heuristic Engine"
            item["routing_label"] = "Local engine · Hosted API optional"
        enriched_use_cases.append(item)

    irys_details["use_cases"] = enriched_use_cases
    irys_details["hosted_irys_optional"] = choice != "irys"
    irys_details["active_ai_route"] = active_ai_route
    irys_details["irys_swarms_configured"] = swarms_configured
    irys_details["irys_swarms_gemini_ready"] = swarms_gemini_ready

    if provider.is_live_llm:
        mode = "live_llm"
    elif choice == "irys":
        mode = "awaiting_credentials"
    else:
        mode = "local_heuristic"

    if irys_adapter.is_configured:
        irys_status = "credentials_provided_unverified"
    else:
        irys_status = "integration_pending"

    irys_note = (
        "Local Stateful Swarms blackboard architecture (modeled after github.com/dl1683/irys-stateful-swarms) "
        "is active for shared persistent agent state and SHA-based file caching. "
        + (
            f"AI analysis use cases are actively routed via {active_ai_route}. "
            if active_ai_route
            else ""
        )
        + "Hosted Irys AI API is optional and non-blocking — RepoMind intentionally does NOT invent endpoints "
        "until official credentials and verified endpoint specs from https://www.irys.ai/irys-api are configured."
    )

    available_providers: List[Dict[str, Any]] = [
        {
            "id": "local",
            "label": "Local Static & Heuristic Engine",
            "configured": True,
            "status": "ready",
            "description": "Zero-key deterministic AST, pattern, and repo-grounded fallback analysis.",
        },
        {
            "id": "openai_compatible",
            "label": "OpenAI-Compatible API",
            "configured": bool(settings.ai_api_key.strip()),
            "status": "ready" if settings.ai_api_key.strip() else "missing_key",
            "model": settings.ai_model,
            "description": "Supports OpenAI, Groq, OpenRouter, Ollama, or vLLM via AI_BASE_URL.",
        },
        {
            "id": "gemini",
            "label": "Google Gemini API",
            "configured": bool(settings.gemini_api_key.strip()),
            "status": "ready" if settings.gemini_api_key.strip() else "missing_key",
            "model": settings.gemini_model,
            "description": "Direct Gemini generateContent integration via GEMINI_API_KEY.",
        },
        {
            "id": "irys",
            "label": "Irys AI Interface",
            "configured": irys_adapter.is_configured,
            "status": irys_adapter.connection_state,
            "description": "Official hosted API requires approved credentials from irys.ai/irys-api. No endpoints invented.",
        },
    ]

    return IntegrationStatus(
        active_provider=provider.name,
        provider_label=provider.label,
        provider_mode=mode,  # type: ignore[arg-type]
        github_token_configured=bool(settings.github_token.strip()),
        github_rate_limit_hint="5,000 req/hr (authenticated)" if settings.github_token.strip() else "60 req/hr (unauthenticated public API)",
        supabase_configured=settings.supabase_configured,
        irys_api_configured=irys_adapter.is_configured,
        irys_api_status=irys_status,  # type: ignore[arg-type]
        irys_connection_state=irys_adapter.connection_state,
        irys_connection_state_label=irys_adapter.connection_state_label,
        irys_details=irys_details,
        irys_note=irys_note,
        state_backend="supabase" if settings.supabase_configured else "local_blackboard",
        structured_outputs_enabled=True,
        structured_schemas=list(STRUCTURED_SCHEMAS),
        ai_timeout_seconds=settings.ai_timeout_seconds,
        ai_max_retries=settings.ai_max_retries,
        available_providers=available_providers,
    )
