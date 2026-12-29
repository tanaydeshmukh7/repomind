from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from app.config import get_settings
from app.schemas.models import (
    FileContentResponse,
    IrysConnectionState,
    RepoMetadata,
    SourceReference,
)

logger = logging.getLogger(__name__)

# Never log raw secrets; scrub bearer tokens or key query params from error messages.
_SECRET_SCRUB_RE = re.compile(
    r"(bearer\s+[A-Za-z0-9._\-]+|api[_-]?key=[A-Za-z0-9._\-]+|key=[A-Za-z0-9._\-]+)",
    re.IGNORECASE,
)


def scrub_sensitive(text: str, *secrets: str) -> str:
    """Remove credentials and bearer tokens from any error string or log message."""
    cleaned = text or ""
    for secret in secrets:
        s = (secret or "").strip()
        if s and len(s) >= 4:
            cleaned = cleaned.replace(s, "[REDACTED]")
    return _SECRET_SCRUB_RE.sub("[REDACTED]", cleaned)


def validate_base_url(url: str) -> bool:
    """Ensure configured base URL is a valid https/http origin without embedded credentials."""
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.scheme not in {"https", "http"}:
        return False
    if not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    return True


@dataclass
class IrysUsageMetrics:
    """Token/usage metadata exposed ONLY when returned by an official verified provider."""

    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    exposed_by_provider: bool = False


@dataclass
class IrysOperationResult:
    """Outcome of any Irys use-case interface call."""

    use_case: str
    status: Literal["connected", "pending", "failed"]
    output: Optional[str] = None
    structured_payload: Optional[Dict[str, Any]] = None
    latency_ms: float = 0.0
    usage: IrysUsageMetrics = field(default_factory=IrysUsageMetrics)
    error_code: Optional[str] = None
    message: str = ""
    cited_files: List[str] = field(default_factory=list)


@dataclass
class IrysUseCaseSpec:
    id: str
    title: str
    description: str
    status: Literal["interface_ready_pending_api", "active_local_blackboard"]


IRYS_USE_CASES: List[IrysUseCaseSpec] = [
    IrysUseCaseSpec(
        id="long_context_understanding",
        title="Long-Context Repository Understanding",
        description="Whole-repository ingestion and architecture comprehension across README, manifests, and trees.",
        status="interface_ready_pending_api",
    ),
    IrysUseCaseSpec(
        id="multi_file_analysis",
        title="Multi-File Code Analysis",
        description="Cross-file dependency tracing, symbol explanation, and coordinated bug review.",
        status="interface_ready_pending_api",
    ),
    IrysUseCaseSpec(
        id="repository_qa",
        title="Repository Question Answering",
        description="Grounded Q&A citing exact repository file paths, line numbers, and excerpts.",
        status="interface_ready_pending_api",
    ),
    IrysUseCaseSpec(
        id="persistent_research_context",
        title="Persistent Research Context",
        description="Read-once, SHA-keyed shared blackboard memory so unchanged files are never re-analyzed.",
        status="active_local_blackboard",
    ),
    IrysUseCaseSpec(
        id="multi_agent_collaboration",
        title="Multi-Agent Collaboration",
        description="Structured handoffs across the 5 RepoMind agents using typed blackboard records.",
        status="active_local_blackboard",
    ),
]


STATE_LABELS: Dict[IrysConnectionState, str] = {
    "not_configured": "Not configured",
    "awaiting_access": "Awaiting access",
    "configured": "Configured",
    "connected": "Connected",
    "connection_failed": "Connection failed",
}


def compute_irys_connection_state(
    *,
    api_key: str,
    base_url: str,
    model: str,
    protocol_verified: bool,
    provider_selected: bool,
    last_check_status: Optional[Literal["connected", "failed"]] = None,
) -> IrysConnectionState:
    """
    Determine the exact honest connection state without fabricating connectivity.

    States:
    - not_configured: no IRYS_API_KEY and no IRYS_API_BASE_URL set.
    - awaiting_access: user selected AI_PROVIDER=irys (or provided partial config) without complete credentials.
    - configured: credentials & valid base URL are set, awaiting official API contract verification.
    - connected: ONLY reachable once official protocol is verified AND a live check succeeded.
    - connection_failed: protocol is verified and a live check failed (or base URL is malformed).
    """
    has_key = bool(api_key.strip())
    has_url = bool(base_url.strip())

    if not has_key and not has_url:
        return "awaiting_access" if provider_selected else "not_configured"

    if has_url and not validate_base_url(base_url):
        return "connection_failed"

    if not (has_key and has_url):
        return "awaiting_access"

    if not protocol_verified:
        return "configured"

    if last_check_status == "connected":
        return "connected"
    if last_check_status == "failed":
        return "connection_failed"
    return "configured"


class DedicatedIrysAdapter:
    """
    Dedicated, backend-only adapter prepared for the official Irys AI interface.

    STRICT GUARANTEES:
    - Reads IRYS_API_KEY, IRYS_API_BASE_URL, IRYS_MODEL strictly from backend Settings.
    - Never invents REST endpoints, auth headers, SDK methods, or model names.
    - Never logs or returns raw API keys.
    - Enforces request timeout configuration (`AI_TIMEOUT_SECONDS`).
    - Refuses to dispatch HTTP requests until official documentation is verified
      and the verified request handler is wired here.
    """

    name = "irys"
    label = "Irys AI Interface (Integration Pending)"
    is_live_llm = False

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        protocol_verified: Optional[bool] = None,
        timeout_seconds: Optional[float] = None,
        provider_selected: Optional[bool] = None,
    ) -> None:
        settings = get_settings()
        self._api_key = (settings.irys_api_key if api_key is None else api_key).strip()
        self._base_url = (settings.irys_api_base_url if base_url is None else base_url).strip().rstrip("/")
        self._model = (settings.irys_model if model is None else model).strip()
        self._protocol_verified = (
            settings.irys_protocol_verified if protocol_verified is None else protocol_verified
        )
        self.timeout_seconds = (
            settings.ai_timeout_seconds if timeout_seconds is None else timeout_seconds
        )
        self._provider_selected = (
            settings.ai_provider.strip().lower() == "irys"
            if provider_selected is None
            else provider_selected
        )
        self._last_check_status: Optional[Literal["connected", "failed"]] = None
        self._last_error: Optional[str] = None

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key and self._base_url and validate_base_url(self._base_url))

    @property
    def connection_state(self) -> IrysConnectionState:
        return compute_irys_connection_state(
            api_key=self._api_key,
            base_url=self._base_url,
            model=self._model,
            protocol_verified=self._protocol_verified,
            provider_selected=self._provider_selected,
            last_check_status=self._last_check_status,
        )

    @property
    def connection_state_label(self) -> str:
        return STATE_LABELS[self.connection_state]

    def _refuse_unverified(self, use_case: str, started: float) -> IrysOperationResult:
        state = self.connection_state
        if state == "connection_failed":
            msg = "IRYS_API_BASE_URL is invalid. Expected a valid http(s) origin without embedded credentials."
            code = "invalid_config"
        elif not self._api_key or not self._base_url:
            msg = (
                "Irys AI integration is pending: set official IRYS_API_KEY and IRYS_API_BASE_URL "
                "in backend/.env (no endpoints are fabricated). Keeping local engine active."
            )
            code = "unconfigured"
        elif not self._protocol_verified:
            msg = (
                "Irys credentials are present in backend/.env, but the official endpoint, authentication "
                "method, and request schema have not yet been verified. Refusing to send requests."
            )
            code = "unverified"
        else:
            msg = (
                "IRYS_PROTOCOL_VERIFIED is true, but the verified official HTTP transport has not been "
                "implemented yet in DedicatedIrysAdapter. Refusing to send requests to an invented endpoint."
            )
            code = "unverified"

        safe_msg = scrub_sensitive(msg, self._api_key)
        logger.info("Irys adapter refused call (use_case=%s, state=%s, code=%s)", use_case, state, code)
        return IrysOperationResult(
            use_case=use_case,
            status="pending" if state != "connection_failed" else "failed",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            error_code=code,
            message=safe_msg,
        )

    def safe_status_dict(self) -> Dict[str, Any]:
        """Return safe status metadata with zero credentials exposed."""
        state = self.connection_state
        return {
            "connection_state": state,
            "connection_state_label": STATE_LABELS[state],
            "api_key_set": bool(self._api_key),
            "base_url_set": bool(self._base_url),
            "base_url_valid": validate_base_url(self._base_url) if self._base_url else False,
            "model_configured": bool(self._model),
            "model_name": self._model if self._model else None,
            "protocol_verified": self._protocol_verified,
            "timeout_seconds": self.timeout_seconds,
            "portal_url": "https://www.irys.ai/irys-api",
            "reference_repo": "https://github.com/dl1683/irys-stateful-swarms",
            "pending_requirements": [
                "Approved developer credentials (IRYS_API_KEY) from Irys API portal",
                "Verified official API base URL (IRYS_API_BASE_URL) & endpoint paths",
                "Verified authentication header scheme & model identifier (IRYS_MODEL)",
                "Verified request/response JSON schema & token usage fields",
            ],
            "use_cases": [
                {
                    "id": uc.id,
                    "title": uc.title,
                    "description": uc.description,
                    "status": uc.status,
                }
                for uc in IRYS_USE_CASES
            ],
            "last_error": scrub_sensitive(self._last_error, self._api_key) if self._last_error else None,
        }

    # -----------------------------------------------------------------------
    # Explicit RepoMind Irys Use-Case Interfaces (no HTTP sent until verified)
    # -----------------------------------------------------------------------

    async def understand_repository(
        self,
        metadata: RepoMetadata,
        readme: str,
        file_paths: List[str],
    ) -> IrysOperationResult:
        """Use case 1: Long-context repository understanding."""
        started = time.perf_counter()
        return self._refuse_unverified("long_context_understanding", started)

    async def analyze_files(
        self,
        files: List[FileContentResponse],
        objective: str = "Explain architecture, dependencies, and potential defects",
    ) -> IrysOperationResult:
        """Use case 2: Multi-file code analysis."""
        started = time.perf_counter()
        return self._refuse_unverified("multi_file_analysis", started)

    async def answer_question(
        self,
        metadata: RepoMetadata,
        question: str,
        files: List[FileContentResponse],
        blackboard_packet: Dict[str, Any],
    ) -> IrysOperationResult:
        """Use case 3: Repository question answering."""
        started = time.perf_counter()
        return self._refuse_unverified("repository_qa", started)

    async def sync_research_context(
        self,
        repo_key: str,
        blackboard_packet: Dict[str, Any],
    ) -> IrysOperationResult:
        """Use case 4: Persistent research context synchronization."""
        started = time.perf_counter()
        return self._refuse_unverified("persistent_research_context", started)

    async def collaborate_swarm(
        self,
        repo_key: str,
        agent_role: str,
        shared_records: List[Dict[str, Any]],
    ) -> IrysOperationResult:
        """Use case 5: Multi-agent collaboration."""
        started = time.perf_counter()
        return self._refuse_unverified("multi_agent_collaboration", started)


def compute_response_quality_score(
    *,
    reply: str,
    sources: List[SourceReference],
    has_code_example: bool,
) -> Optional[float]:
    """
    Deterministic heuristic quality score (0.0–1.0) based on structure & grounding.
    Returns None when no response exists. Never pretends to be a human evaluation.
    """
    text = (reply or "").strip()
    if not text:
        return None
    score = 0.0
    if len(text) >= 120:
        score += 0.35
    elif len(text) >= 40:
        score += 0.2
    if sources:
        score += 0.35
    if has_code_example:
        score += 0.15
    if any(ch in text for ch in ("**", "`", "\n- ")):
        score += 0.15
    return round(min(score, 1.0), 2)


def compute_source_accuracy(
    cited_paths: List[str],
    fetched_paths: List[str],
) -> Optional[float]:
    """Fraction of cited file paths that actually exist in the fetched repository context."""
    if not cited_paths:
        return None
    allowed = {p.strip() for p in fetched_paths if p.strip()}
    if not allowed:
        return 0.0
    valid = sum(1 for p in cited_paths if p.strip() in allowed)
    return round(valid / len(cited_paths), 2)
