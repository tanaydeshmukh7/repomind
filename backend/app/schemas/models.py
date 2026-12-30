from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


ExplanationLevel = Literal["beginner", "advanced"]
SeverityLevel = Literal["high", "medium", "low", "info"]
VerificationStatus = Literal[
    "verified_static",
    "ai_suggestion",
    "heuristic_suggestion",
]
IrysConnectionState = Literal[
    "not_configured",
    "awaiting_access",
    "configured",
    "connected",
    "connection_failed",
]


class AnalyzeRepoRequest(BaseModel):
    url: str = Field(..., min_length=1, description="Public GitHub repository URL or owner/repo")
    force_refresh: bool = False


class RepoMetadata(BaseModel):
    repo_key: str
    owner: str
    name: str
    full_name: str
    url: str
    description: Optional[str] = None
    stars: int = 0
    forks: int = 0
    open_issues_count: int = 0
    watchers: int = 0
    language: Optional[str] = None
    languages: Dict[str, int] = Field(default_factory=dict)
    default_branch: str = "main"
    license: Optional[str] = None
    topics: List[str] = Field(default_factory=list)
    updated_at: Optional[str] = None
    pushed_at: Optional[str] = None
    created_at: Optional[str] = None
    size_kb: int = 0
    avatar_url: Optional[str] = None
    homepage: Optional[str] = None
    is_fork: bool = False


class TreeNode(BaseModel):
    path: str
    name: str
    type: Literal["blob", "tree"]
    size: Optional[int] = None
    sha: Optional[str] = None
    extension: Optional[str] = None


class ArchitectureNode(BaseModel):
    id: str
    label: str
    layer: Literal["entry", "frontend", "backend", "agents", "data", "config", "tests", "docs", "other"]
    description: str
    file_count: int = 0
    sample_files: List[str] = Field(default_factory=list)


class ArchitectureEdge(BaseModel):
    source: str
    target: str
    label: str


class ArchitectureSummary(BaseModel):
    pattern: str
    summary: str
    entry_points: List[str] = Field(default_factory=list)
    key_directories: List[str] = Field(default_factory=list)
    frameworks: List[str] = Field(default_factory=list)
    nodes: List[ArchitectureNode] = Field(default_factory=list)
    edges: List[ArchitectureEdge] = Field(default_factory=list)


class FileContentResponse(BaseModel):
    repo_key: str
    path: str
    name: str
    sha: str
    size: int
    language: str
    content: str
    html_url: Optional[str] = None
    lines: int = 0
    functions: List[str] = Field(default_factory=list)
    truncated: bool = False


class ExplainRequest(BaseModel):
    repo_url: str
    file_path: str
    symbol: Optional[str] = None
    level: ExplanationLevel = "beginner"
    force_refresh: bool = False


class ExplainResponse(BaseModel):
    repo_key: str
    file_path: str
    symbol: Optional[str] = None
    level: ExplanationLevel
    purpose: str
    summary: str
    dependencies: List[str] = Field(default_factory=list)
    execution_flow: List[str] = Field(default_factory=list)
    key_symbols: List[Dict[str, str]] = Field(default_factory=list)
    tips: List[str] = Field(default_factory=list)
    provider: str
    verification_status: VerificationStatus
    cached: bool = False
    blackboard_iteration: int = 0
    source_sha: Optional[str] = None
    fallback_reason: Optional[str] = None


class BugScanRequest(BaseModel):
    repo_url: str
    file_paths: List[str] = Field(default_factory=list, max_length=8)
    force_refresh: bool = False


class BugFinding(BaseModel):
    id: str
    severity: SeverityLevel
    category: str
    title: str
    file_path: str
    line_start: int
    line_end: Optional[int] = None
    snippet: Optional[str] = None
    explanation: str
    suggestion: str
    verification_status: VerificationStatus
    agent: str


class BugScanResponse(BaseModel):
    repo_key: str
    scanned_files: List[str]
    skipped_cached_files: List[str]
    findings: List[BugFinding]
    summary: Dict[str, int]
    provider: str
    note: str
    blackboard_iteration: int = 0
    fallback_reason: Optional[str] = None


class GitHubIssue(BaseModel):
    number: int
    title: str
    state: str
    html_url: str
    labels: List[str] = Field(default_factory=list)
    comments: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    author: Optional[str] = None
    body_preview: str = ""
    is_beginner_friendly: bool = False
    difficulty: Literal["good-first", "moderate", "advanced"] = "moderate"


class ContributionIdea(BaseModel):
    title: str
    category: str
    difficulty: Literal["beginner", "intermediate", "advanced"]
    impact: Literal["high", "medium", "low"]
    rationale: str
    target_files: List[str] = Field(default_factory=list)
    verification_status: VerificationStatus = "heuristic_suggestion"


class RoadmapStep(BaseModel):
    step: int
    title: str
    description: str
    estimated_effort: str
    action_items: List[str] = Field(default_factory=list)


class ContributionsResponse(BaseModel):
    repo_key: str
    issues: List[GitHubIssue]
    beginner_friendly_issues: List[GitHubIssue]
    recommendations: List[ContributionIdea]
    roadmap: List[RoadmapStep]
    provider: str
    blackboard_iteration: int = 0
    fallback_reason: Optional[str] = None


class ChatMessageInput(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    repo_url: str
    message: str = Field(..., min_length=1, max_length=4000)
    session_id: str = "default"
    history: List[ChatMessageInput] = Field(default_factory=list)
    focus_files: List[str] = Field(default_factory=list, max_length=5)


class SourceReference(BaseModel):
    file_path: str
    reason: str
    html_url: Optional[str] = None
    line_hint: Optional[int] = None


class ChatResponse(BaseModel):
    repo_key: str
    session_id: str
    reply: str
    sources: List[SourceReference]
    code_example: Optional[str] = None
    provider: str
    verification_status: VerificationStatus
    blackboard_iteration: int = 0
    agent_trace: List[str] = Field(default_factory=list)
    fallback_reason: Optional[str] = None


class AnalyzeRepoResponse(BaseModel):
    metadata: RepoMetadata
    readme: str
    tree: List[TreeNode]
    tree_truncated: bool = False
    architecture: ArchitectureSummary
    research_brief: str
    stats: Dict[str, Any]
    blackboard_summary: Dict[str, Any]
    provider: str
    cached: bool = False
    fallback_reason: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


class BlackboardRecord(BaseModel):
    id: str
    kind: Literal["observation", "analysis", "finding", "recommendation", "open_question", "synthesis"]
    agent: str
    summary: str
    source_file: Optional[str] = None
    source_sha: Optional[str] = None
    line_range: Optional[str] = None
    verification_status: VerificationStatus = "heuristic_suggestion"
    payload: Dict[str, Any] = Field(default_factory=dict)
    timestamp: str


class IntegrationStatus(BaseModel):
    active_provider: str
    provider_label: str
    provider_mode: Literal["live_llm", "local_heuristic", "awaiting_credentials"]
    github_token_configured: bool
    github_rate_limit_hint: str
    supabase_configured: bool
    irys_api_configured: bool
    irys_api_status: Literal[
        "integration_pending",
        "unverified_not_configured",
        "credentials_provided_unverified",
    ]
    irys_connection_state: IrysConnectionState = "not_configured"
    irys_connection_state_label: str = "Not configured"
    irys_details: Dict[str, Any] = Field(default_factory=dict)
    irys_note: str
    state_backend: Literal["local_blackboard", "supabase"]
    structured_outputs_enabled: bool = True
    structured_schemas: List[str] = Field(default_factory=list)
    ai_timeout_seconds: float = 30.0
    ai_max_retries: int = 2
    available_providers: List[Dict[str, Any]]


class CompareRequest(BaseModel):
    repo_url: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1, max_length=2000)
    focus_files: List[str] = Field(default_factory=list, max_length=5)


class TokenUsageSchema(BaseModel):
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    exposed_by_provider: bool = False


class ProviderComparisonEntry(BaseModel):
    provider: str
    label: str
    status: Literal["completed", "pending", "failed"]
    latency_ms: float = 0.0
    response: Optional[str] = None
    sources: List[SourceReference] = Field(default_factory=list)
    source_accuracy: Optional[float] = None
    response_quality_heuristic: Optional[float] = None
    token_usage: TokenUsageSchema = Field(default_factory=TokenUsageSchema)
    verification_status: Optional[VerificationStatus] = None
    note: Optional[str] = None


class CompareResponse(BaseModel):
    repo_key: str
    question: str
    fetched_files: List[str]
    local_result: ProviderComparisonEntry
    irys_result: ProviderComparisonEntry
    irys_connection_state: IrysConnectionState
    irys_connection_state_label: str
    metrics_note: str


# ---------------------------------------------------------------------------
# Strict structured LLM output schemas (validated via Pydantic on every call)
# ---------------------------------------------------------------------------


class ExplainLLMOutput(BaseModel):
    purpose: str = Field(..., min_length=1, max_length=1500)
    summary: str = Field(..., min_length=1, max_length=4000)
    execution_flow: List[str] = Field(default_factory=list, max_length=10)
    tips: List[str] = Field(default_factory=list, max_length=8)
    referenced_symbols: List[str] = Field(default_factory=list, max_length=12)


class BugFindingLLMItem(BaseModel):
    severity: SeverityLevel = "low"
    category: str = Field(default="AI Review", min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=200)
    line_start: int = Field(default=1, ge=1)
    line_end: Optional[int] = Field(default=None, ge=1)
    explanation: str = Field(..., min_length=1, max_length=1500)
    suggestion: str = Field(..., min_length=1, max_length=1500)


class BugScanLLMOutput(BaseModel):
    findings: List[BugFindingLLMItem] = Field(default_factory=list, max_length=5)


class ChatSourceLLMItem(BaseModel):
    file_path: str = Field(..., min_length=1, max_length=400)
    reason: str = Field(default="Referenced in answer", max_length=300)
    line_hint: Optional[int] = Field(default=None, ge=1)


class ChatLLMOutput(BaseModel):
    reply: str = Field(..., min_length=1, max_length=6000)
    cited_files: List[ChatSourceLLMItem] = Field(default_factory=list, max_length=6)
    code_example: Optional[str] = Field(default=None, max_length=2500)


class ContributionIdeaLLMItem(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(default="Code Quality", min_length=1, max_length=60)
    difficulty: Literal["beginner", "intermediate", "advanced"] = "beginner"
    impact: Literal["high", "medium", "low"] = "medium"
    rationale: str = Field(..., min_length=1, max_length=1000)
    target_files: List[str] = Field(default_factory=list, max_length=6)


class RoadmapStepLLMItem(BaseModel):
    step: int = Field(..., ge=1, le=5)
    title: str = Field(..., min_length=1, max_length=160)
    description: str = Field(..., min_length=1, max_length=800)
    estimated_effort: str = Field(default="1–2 hours", max_length=60)
    action_items: List[str] = Field(default_factory=list, max_length=6)


class ContributionLLMOutput(BaseModel):
    recommendations: List[ContributionIdeaLLMItem] = Field(default_factory=list, max_length=6)
    roadmap: List[RoadmapStepLLMItem] = Field(default_factory=list, max_length=4)
