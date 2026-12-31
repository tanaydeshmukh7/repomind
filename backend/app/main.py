from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.agents.blackboard import SwarmBlackboard
from app.agents.swarm import (
    BugDetectionAgent,
    CodeAnalysisAgent,
    ContributionRecommendationAgent,
    RepositoryResearchAgent,
    ResponseSynthesisAgent,
)
from app.ai import LocalHeuristicProvider, get_integration_status
from app.analyzer import select_relevant_files
from app.blackboard.base import BlackboardError
from app.blackboard.service import get_blackboard_service
from app.config import get_settings
from app.github import GitHubClient, GitHubError, canonical_repo_key, parse_github_url
from app.irys_adapter import (
    DedicatedIrysAdapter,
    compute_response_quality_score,
    compute_source_accuracy,
)
from app.irys_swarms_runtime import get_irys_swarms_runtime
from app.security import SecurityMiddleware
from app.schemas.models import (
    AnalyzeRepoRequest,
    AnalyzeRepoResponse,
    BugFinding,
    BugScanRequest,
    BugScanResponse,
    ChatRequest,
    ChatResponse,
    CompareRequest,
    CompareResponse,
    ContributionsResponse,
    ExplainRequest,
    ExplainResponse,
    FileContentResponse,
    IntegrationStatus,
    ProviderComparisonEntry,
    TokenUsageSchema,
)

settings = get_settings()
logger = logging.getLogger("repomind.api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    current = get_settings()
    current.validate_startup()
    logger.info(
        "repomind_startup env=%s mode=%s provider=%s supabase=%s mcp_enabled=%s cors_origins=%s",
        current.app_env,
        current.repo_mind_mode,
        current.ai_provider,
        current.supabase_configured,
        current.blackboard_mcp_enabled,
        current.cors_origins,
    )
    try:
        yield
    finally:
        try:
            svc = get_blackboard_service()
            mcp = getattr(svc, "mcp", None)
            if mcp is not None and getattr(mcp, "_transport", None) is not None:
                await mcp.close()
        except Exception as exc:
            logger.warning("Graceful MCP shutdown error: %s", type(exc).__name__)


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="AI-powered GitHub repository intelligence backend with a Stateful Swarm Blackboard architecture.",
    lifespan=lifespan,
)

# Register SecurityMiddleware inside CORSMiddleware so CORS headers apply to 401/429/503 responses.
app.add_middleware(SecurityMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class BlackboardSyncRequest(BaseModel):
    blackboard_id: Optional[str] = None
    retarget_to_active: bool = False


class BlackboardActivityResyncRequest(BaseModel):
    action: str = "mark_synced"
    blackboard_id: Optional[str] = None
    clear_stale_logs: bool = True


class BlackboardInitializeRequest(BaseModel):
    confirm: bool = False
    task: str = "RepoMind — Local Repository Intelligence Blackboard"
    blackboard_id: Optional[str] = None


class IrysSwarmRunRequest(BaseModel):
    repo_url: str
    question: str = "Analyze repository architecture, core flows, risks, and contribution opportunities."
    focus_files: List[str] = []

github = GitHubClient()
research_agent = RepositoryResearchAgent()
analysis_agent = CodeAnalysisAgent()
bug_agent = BugDetectionAgent()
contribution_agent = ContributionRecommendationAgent()
synthesis_agent = ResponseSynthesisAgent()


async def _load_swarm_blackboard(repo_key: str) -> SwarmBlackboard:
    """Load local SwarmBlackboard and hydrate from Supabase if local file is missing after restart."""
    sb = None
    try:
        sb = getattr(get_blackboard_service(), "supabase_store", None)
    except Exception as exc:
        logger.warning("Blackboard service unavailable while loading %s: %s", repo_key, type(exc).__name__)
    bb = SwarmBlackboard(repo_key, supabase_store=sb)
    if not bb._has_local_file and sb is not None and getattr(sb, "configured", False):
        try:
            await bb.hydrate_from_supabase(store=sb)
        except Exception as exc:
            logger.warning("Supabase hydration skipped for %s: %s", repo_key, type(exc).__name__)
    return bb


async def _build_bridge(repo_key: str, *, session_id: Optional[str] = None):
    """Build a unified blackboard bridge while staying compatible with minimal test doubles."""
    svc = get_blackboard_service()
    try:
        return await svc.build_bridge(repo_key, session_id=session_id)
    except TypeError:
        return await svc.build_bridge(repo_key)


@app.exception_handler(GitHubError)
async def github_error_handler(_, exc: GitHubError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(BlackboardError)
async def blackboard_error_handler(_, exc: BlackboardError) -> JSONResponse:
    status_code = 400 if exc.code in ("invalid_id", "invalid_input") else 503 if exc.code == "pending_remote_transport" else 500
    return JSONResponse(status_code=status_code, content={"detail": exc.message})


@app.exception_handler(Exception)
async def unhandled_exception_handler(_, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled server exception: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "An unexpected internal error occurred."})


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    status = get_integration_status()
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "provider": status.active_provider,
        "state_backend": status.state_backend,
    }


@app.get("/api/integrations/status", response_model=IntegrationStatus)
async def integrations_status() -> IntegrationStatus:
    return get_integration_status()


@app.get("/api/github/rate-limit")
async def github_rate_limit() -> Dict[str, Any]:
    """Return live GitHub core API rate-limit status without exposing any token."""
    return await github.fetch_rate_limit()


@app.post("/api/repos/analyze", response_model=AnalyzeRepoResponse)
async def analyze_repository(payload: AnalyzeRepoRequest) -> AnalyzeRepoResponse:
    owner, repo = parse_github_url(payload.url)
    repo_key = canonical_repo_key(owner, repo)
    warnings: List[str] = []

    if payload.force_refresh:
        github.clear_repo_cache(repo_key)

    metadata = await github.fetch_metadata(owner, repo, force_refresh=payload.force_refresh)

    readme_res, tree_res = await asyncio.gather(
        github.fetch_readme(owner, repo, force_refresh=payload.force_refresh),
        github.fetch_tree(owner, repo, metadata.default_branch, force_refresh=payload.force_refresh),
        return_exceptions=True,
    )

    # Degrade gracefully when README retrieval fails
    if isinstance(readme_res, Exception):
        readme = ""
        if isinstance(readme_res, GitHubError):
            warnings.append(f"README unavailable ({readme_res.message}); continued with metadata and repository files.")
        else:
            logger.warning("Unexpected README error for %s: %s", repo_key, type(readme_res).__name__)
            warnings.append("README unavailable; continued with metadata and repository files.")
    else:
        readme = readme_res
        if not readme.strip():
            warnings.append("No README file found in this repository.")

    # Degrade gracefully on empty / inaccessible tree without turning into generic 500
    if isinstance(tree_res, GitHubError):
        if tree_res.status_code in (404, 409):
            tree, truncated = [], False
            warnings.append("Repository appears empty or its default branch tree could not be retrieved.")
        else:
            raise tree_res
    elif isinstance(tree_res, Exception):
        logger.exception("Tree fetch error for %s: %s", repo_key, type(tree_res).__name__)
        raise GitHubError("Could not retrieve the repository file tree from GitHub.", 502)
    else:
        tree, truncated = tree_res

    if not tree:
        warnings.append("No files were returned for this repository (it may be empty).")
    if truncated:
        warnings.append("Repository tree exceeds the configured 2,500-item display limit and was truncated.")
    if not metadata.languages and tree:
        warnings.append("GitHub language breakdown was unavailable; languages were estimated from file extensions.")

    session_id = f"analyze-{uuid.uuid4().hex[:8]}"
    bb = await _load_swarm_blackboard(repo_key)
    bb.next_iteration()
    bridge = None
    try:
        bridge = await _build_bridge(repo_key, session_id=session_id)
    except (BlackboardError, OSError) as exc:
        logger.warning("Unified blackboard bridge unavailable repo=%s session=%s: %s", repo_key, session_id, exc)
        warnings.append("Blackboard persistence is temporarily unavailable; analysis completed without saving shared state.")

    stats, architecture, brief, provider_used, fallback_reason = await research_agent.run(
        bb, metadata, tree, readme, unified_bridge=bridge
    )
    if fallback_reason:
        warnings.append(fallback_reason)

    try:
        bb.save()
    except OSError as exc:
        logger.warning("Local blackboard save failed for %s: %s", repo_key, exc)
        warnings.append("Local blackboard cache could not be written; returning live analysis results.")

    try:
        sb = get_blackboard_service().supabase_store
        if sb.configured:
            repo_res = await sb.upsert_repository(
                repo_key=repo_key,
                owner=metadata.owner,
                name=metadata.name,
                url=metadata.url,
                default_branch=metadata.default_branch,
                metadata=metadata.model_dump(),
                readme=readme,
            )
            if not repo_res.ok:
                warnings.append(f"Supabase repository save failed ({repo_res.error}); local analysis completed.")
        await bb.sync_to_supabase()
    except Exception as exc:
        logger.warning("Supabase sync failed for %s: %s", repo_key, type(exc).__name__)
        warnings.append("Supabase sync failed; local analysis completed normally.")

    return AnalyzeRepoResponse(
        metadata=metadata,
        readme=readme,
        tree=tree,
        tree_truncated=truncated,
        architecture=architecture,
        research_brief=brief,
        stats=stats,
        blackboard_summary=bb.summary(),
        provider=provider_used,
        cached=False,
        fallback_reason=fallback_reason,
        warnings=warnings,
    )


@app.get("/api/repos/file", response_model=FileContentResponse)
async def get_repository_file(
    repo_url: str = Query(..., description="GitHub repo URL or owner/repo"),
    path: str = Query(..., description="File path inside repository"),
    ref: Optional[str] = Query(None, description="Optional branch/commit ref"),
) -> FileContentResponse:
    owner, repo = parse_github_url(repo_url)
    return await github.fetch_file(owner, repo, path, ref=ref)


@app.post("/api/explain", response_model=ExplainResponse)
async def explain_code(payload: ExplainRequest) -> ExplainResponse:
    owner, repo = parse_github_url(payload.repo_url)
    repo_key = canonical_repo_key(owner, repo)
    file_obj = await github.fetch_file(owner, repo, payload.file_path)

    session_id = f"explain-{uuid.uuid4().hex[:8]}"
    bb = await _load_swarm_blackboard(repo_key)
    if payload.force_refresh or not bb.get_cached_explanation(file_obj.path, file_obj.sha, payload.level, payload.symbol):
        bb.next_iteration()

    bridge = None
    try:
        bridge = await _build_bridge(repo_key, session_id=session_id)
    except (BlackboardError, OSError) as exc:
        logger.warning("Unified blackboard bridge unavailable repo=%s session=%s: %s", repo_key, session_id, exc)
    result, provider_used, cached, fallback_reason = await analysis_agent.run(
        bb, file_obj, payload.level, payload.symbol, force_refresh=payload.force_refresh, unified_bridge=bridge
    )
    try:
        bb.save()
        await bb.sync_to_supabase()
    except Exception as exc:
        logger.warning("Blackboard save/sync failed repo=%s session=%s: %s", repo_key, session_id, type(exc).__name__)

    return ExplainResponse(
        repo_key=repo_key,
        file_path=file_obj.path,
        symbol=payload.symbol,
        level=payload.level,
        purpose=result["purpose"],
        summary=result["summary"],
        dependencies=result["dependencies"],
        execution_flow=result["execution_flow"],
        key_symbols=result["key_symbols"],
        tips=result["tips"],
        provider=provider_used,
        verification_status=result["verification_status"],
        cached=cached,
        blackboard_iteration=bb.iteration,
        source_sha=file_obj.sha,
        fallback_reason=fallback_reason,
    )


@app.post("/api/bugs/scan", response_model=BugScanResponse)
async def scan_bugs(payload: BugScanRequest) -> BugScanResponse:
    owner, repo = parse_github_url(payload.repo_url)
    repo_key = canonical_repo_key(owner, repo)

    file_paths = [p.strip() for p in payload.file_paths if p.strip()]
    if not file_paths:
        raise HTTPException(status_code=400, detail="Select at least one source file to scan.")

    session_id = f"bugs-{uuid.uuid4().hex[:8]}"
    bb = await _load_swarm_blackboard(repo_key)
    bb.next_iteration()

    all_findings: List[BugFinding] = []
    scanned: List[str] = []
    skipped_cached: List[str] = []
    last_provider = "local"
    last_fallback: Optional[str] = None

    bridge = None
    try:
        bridge = await _build_bridge(repo_key, session_id=session_id)
    except (BlackboardError, OSError) as exc:
        logger.warning("Unified blackboard bridge unavailable repo=%s session=%s: %s", repo_key, session_id, exc)
    for fp in file_paths[:8]:
        file_obj = await github.fetch_file(owner, repo, fp)
        findings, was_cached, provider_used, fb = await bug_agent.run(
            bb, file_obj, force_refresh=payload.force_refresh, unified_bridge=bridge
        )
        all_findings.extend(findings)
        if was_cached:
            skipped_cached.append(fp)
        else:
            scanned.append(fp)
            last_provider = provider_used
            if fb:
                last_fallback = fb

    try:
        bb.save()
        await bb.sync_to_supabase()
    except Exception as exc:
        logger.warning("Blackboard save/sync failed repo=%s session=%s: %s", repo_key, session_id, type(exc).__name__)

    summary = {"high": 0, "medium": 0, "low": 0, "info": 0, "verified_static": 0, "ai_or_heuristic": 0}
    for f in all_findings:
        summary[f.severity] = summary.get(f.severity, 0) + 1
        if f.verification_status == "verified_static":
            summary["verified_static"] += 1
        else:
            summary["ai_or_heuristic"] += 1

    return BugScanResponse(
        repo_key=repo_key,
        scanned_files=scanned,
        skipped_cached_files=skipped_cached,
        findings=all_findings,
        summary=summary,
        provider=last_provider,
        note="Findings labeled 'verified_static' come from deterministic AST/pattern checks; 'ai_suggestion' and 'heuristic_suggestion' require manual review.",
        blackboard_iteration=bb.iteration,
        fallback_reason=last_fallback,
    )


@app.get("/api/contributions", response_model=ContributionsResponse)
async def get_contributions(
    repo_url: str = Query(..., description="GitHub repo URL or owner/repo"),
    force_refresh: bool = Query(False),
) -> ContributionsResponse:
    owner, repo = parse_github_url(repo_url)
    repo_key = canonical_repo_key(owner, repo)

    metadata = await github.fetch_metadata(owner, repo, force_refresh=force_refresh)
    tree_task = github.fetch_tree(owner, repo, metadata.default_branch, force_refresh=force_refresh)
    issues_task = github.fetch_issues(owner, repo, limit=30, force_refresh=force_refresh)
    (tree, _), issues = await asyncio.gather(tree_task, issues_task)

    session_id = f"contrib-{uuid.uuid4().hex[:8]}"
    bb = await _load_swarm_blackboard(repo_key)
    bb.next_iteration()
    bridge = None
    try:
        bridge = await _build_bridge(repo_key, session_id=session_id)
    except (BlackboardError, OSError) as exc:
        logger.warning("Unified blackboard bridge unavailable repo=%s session=%s: %s", repo_key, session_id, exc)
    ideas, roadmap, provider_used, fallback_reason = await contribution_agent.run(
        bb, metadata, tree, issues, unified_bridge=bridge
    )
    try:
        bb.save()
        await bb.sync_to_supabase()
    except Exception as exc:
        logger.warning("Blackboard save/sync failed repo=%s session=%s: %s", repo_key, session_id, type(exc).__name__)

    beginner_issues = [i for i in issues if i.is_beginner_friendly]
    return ContributionsResponse(
        repo_key=repo_key,
        issues=issues,
        beginner_friendly_issues=beginner_issues,
        recommendations=ideas,
        roadmap=roadmap,
        provider=provider_used,
        blackboard_iteration=bb.iteration,
        fallback_reason=fallback_reason,
    )


@app.post("/api/chat", response_model=ChatResponse)
async def repository_chat(payload: ChatRequest) -> ChatResponse:
    owner, repo = parse_github_url(payload.repo_url)
    repo_key = canonical_repo_key(owner, repo)

    metadata = await github.fetch_metadata(owner, repo)
    tree, _ = await github.fetch_tree(owner, repo, metadata.default_branch)

    target_files = select_relevant_files(payload.message, tree, payload.focus_files, limit=4)
    fetched = []
    for fp in target_files:
        try:
            fetched.append(await github.fetch_file(owner, repo, fp))
        except GitHubError:
            continue

    bb = await _load_swarm_blackboard(repo_key)
    bb.next_iteration()
    bridge = None
    try:
        bridge = await _build_bridge(repo_key, session_id=payload.session_id)
    except (BlackboardError, OSError) as exc:
        logger.warning("Unified blackboard bridge unavailable repo=%s session=%s: %s", repo_key, payload.session_id, exc)
    reply, sources, code_example, provider_used, verification, trace, fallback_reason = await synthesis_agent.run(
        bb, metadata, payload.message, fetched, payload.history, unified_bridge=bridge
    )
    try:
        bb.save()
        sb = get_blackboard_service().supabase_store
        if sb.configured:
            await sb.insert_chat_message(
                repo_key=repo_key,
                session_id=payload.session_id,
                role="user",
                content=payload.message,
                provider="user",
            )
            await sb.insert_chat_message(
                repo_key=repo_key,
                session_id=payload.session_id,
                role="assistant",
                content=reply,
                sources=[s.model_dump() for s in sources],
                provider=provider_used,
            )
        await bb.sync_to_supabase()
    except Exception as exc:
        logger.warning("Blackboard save/sync failed repo=%s session=%s: %s", repo_key, payload.session_id, type(exc).__name__)

    return ChatResponse(
        repo_key=repo_key,
        session_id=payload.session_id,
        reply=reply,
        sources=sources,
        code_example=code_example,
        provider=provider_used,
        verification_status=verification,  # type: ignore[arg-type]
        blackboard_iteration=bb.iteration,
        agent_trace=trace,
        fallback_reason=fallback_reason,
    )


@app.get("/api/swarm/state")
async def get_swarm_state(repo_url: str = Query(..., description="GitHub repo URL or owner/repo")) -> Dict[str, Any]:
    owner, repo = parse_github_url(repo_url)
    repo_key = canonical_repo_key(owner, repo)
    bb = SwarmBlackboard(repo_key)
    return {
        "summary": bb.summary(),
        "synthesis_packet": bb.build_synthesis_packet(),
    }


@app.get("/api/blackboard/status")
async def get_blackboard_status(
    probe_mcp: bool = Query(True, description="Whether to probe local stdio MCP health when enabled"),
) -> Dict[str, Any]:
    """Return real health & metrics for Blackboard MCP, Supabase, and hosted Irys AI separately."""
    return await get_blackboard_service().get_status(probe_mcp=probe_mcp)


@app.get("/api/blackboard/activity")
async def get_blackboard_activity(
    limit: int = Query(50, ge=1, le=200, description="Maximum number of recent records to return"),
) -> Dict[str, Any]:
    """Return real persisted AgentExecution and sync activity records."""
    return get_blackboard_service().get_activity(limit=limit)


@app.post("/api/blackboard/initialize")
async def initialize_blackboard(payload: BlackboardInitializeRequest) -> Dict[str, Any]:
    """Explicit user-confirmed initialization of the target Blackboard MCP board."""
    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation (confirm=true) is required to initialize a Blackboard.",
        )
    return await get_blackboard_service().initialize_blackboard(
        task=payload.task,
        blackboard_id=payload.blackboard_id,
    )


@app.post("/api/blackboard/sync")
async def sync_blackboard(payload: Optional[BlackboardSyncRequest] = None) -> Dict[str, Any]:
    """Invoke SyncManager.flush_pending() and return the real synchronization outcome."""
    bb_id = payload.blackboard_id if payload else None
    retarget = payload.retarget_to_active if payload else False
    return await get_blackboard_service().trigger_sync(
        blackboard_id=bb_id,
        retarget_to_active=retarget,
    )


@app.post("/api/blackboard/activity/resync")
async def resync_blackboard_activity(
    payload: Optional[BlackboardActivityResyncRequest] = None,
) -> Dict[str, Any]:
    """Flush pending sync ops and reconcile or clear historical 'Blackboard not found' activity records."""
    req = payload or BlackboardActivityResyncRequest()
    return await get_blackboard_service().resync_and_cleanup_activity(
        action=req.action,
        blackboard_id=req.blackboard_id,
        clear_stale_logs=req.clear_stale_logs,
    )


@app.get("/api/supabase/status")
async def get_supabase_status() -> Dict[str, Any]:
    """Return honest backend-only Supabase verification status (never exposes credentials)."""
    return get_blackboard_service().supabase_store.get_status_dict()


@app.post("/api/supabase/test")
async def test_supabase_connection() -> Dict[str, Any]:
    """Perform live read + isolated write/read-back/delete verification against Supabase."""
    return await get_blackboard_service().supabase_store.verify_connection()


@app.get("/api/irys/status")
async def get_irys_status() -> Dict[str, Any]:
    return DedicatedIrysAdapter().safe_status_dict()


@app.get("/api/irys-swarms/status")
async def get_irys_swarms_status(
    probe: bool = Query(True, description="Probe Python 3.12/3.13 irys-stateful-swarms runtime imports"),
    verify_gemini: bool = Query(False, description="Perform single-shot Gemini API key validation"),
) -> Dict[str, Any]:
    """Return status for the self-hosted Irys Stateful Swarms runtime (separate from Hosted Irys AI)."""
    return await get_irys_swarms_runtime().get_status(probe=probe, verify_gemini=verify_gemini)


@app.post("/api/irys-swarms/test")
async def test_irys_swarms_runtime() -> Dict[str, Any]:
    """Safe self-test: verifies official runtime imports, task folder ingestion, and Gemini key status."""
    return await get_irys_swarms_runtime().safe_runtime_test()


@app.post("/api/irys-swarms/run")
async def run_irys_swarms_task(payload: IrysSwarmRunRequest) -> Dict[str, Any]:
    """Invoke the actual `dl1683/irys-stateful-swarms` CLI runtime grounded in fetched repo files & blackboard."""
    owner, repo = parse_github_url(payload.repo_url)
    repo_key = canonical_repo_key(owner, repo)

    metadata = await github.fetch_metadata(owner, repo)
    readme = await github.fetch_readme(owner, repo)
    tree, _ = await github.fetch_tree(owner, repo, metadata.default_branch)

    target_files = select_relevant_files(payload.question, tree, payload.focus_files[:5], limit=5)
    fetched: List[FileContentResponse] = []
    for fp in target_files:
        try:
            fetched.append(await github.fetch_file(owner, repo, fp))
        except GitHubError:
            continue

    bridge = await get_blackboard_service().build_bridge(repo_key)
    prior_state = await bridge.read_context()
    prior_findings = (
        [
            {
                "id": e.id,
                "type": e.type,
                "label": e.label,
                "content": e.content,
                "confidence": e.confidence,
                "verification_status": e.verification_status,
                "source_file": e.source.source_file if e.source else None,
            }
            for e in prior_state.entries[:40]
        ]
        if prior_state
        else []
    )

    from app.blackboard.models import utc_now_iso
    started_perf = time.perf_counter()
    started_at = utc_now_iso()
    runtime = get_irys_swarms_runtime()
    result = await runtime.run_task(
        task_id=f"repomind_{repo_key.replace('/', '_')}",
        title=f"RepoMind Analysis: {metadata.full_name}",
        instruction=payload.question,
        repo_metadata=metadata.model_dump(),
        readme=readme,
        source_files=[{"path": f.path, "language": f.language, "content": f.content} for f in fetched],
        prior_findings=prior_findings,
    )
    if result.ok and result.report_markdown:
        from app.blackboard.models import EntryInput, EvidenceReference
        persisted, sync_status, sync_err = await bridge.persist_entries(
            [
                EntryInput(
                    type="analysis",
                    label=f"Irys Swarm: {metadata.name}"[:60],
                    content=result.report_markdown[:1800],
                    source=EvidenceReference(
                        source_file=fetched[0].path if fetched else None,
                        evidence=f"irys-stateful-swarms ({result.synthesis_model})",
                    ),
                    confidence=0.75,
                    tags=["irys_stateful_swarms", "gemini", "ai_suggestion", repo_key],
                    verification_status="ai_suggestion",
                    external_id=f"{repo_key}:irys_swarm:{result.task_id}",
                )
            ],
            worker_id="IrysStatefulSwarms",
        )
        bridge.record_execution(
            agent="IrysStatefulSwarms",
            repo_key=repo_key,
            operation="irys_swarm_run",
            status="completed",
            findings_count=1,
            persisted=persisted,
            sync_status=sync_status,
            provider="irys_stateful_swarms_gemini",
            started_perf=started_perf,
            started_at=started_at or "",
            error=sync_err,
        )

    return {
        "ok": result.ok,
        "status": result.status,
        "repo_key": repo_key,
        "mode": result.mode,
        "report_markdown": result.report_markdown,
        "tokens_used": result.tokens_used,
        "cost_usd": result.cost_usd,
        "wall_clock_seconds": result.wall_clock_seconds,
        "models": {
            "worker": result.worker_model,
            "synthesis": result.synthesis_model,
            "reviewer": result.reviewer_model,
        },
        "source_files": [f.path for f in fetched],
        "prior_findings_count": len(prior_findings),
        "error": result.error,
    }


@app.post("/api/compare", response_model=CompareResponse)
async def compare_providers(payload: CompareRequest) -> CompareResponse:
    """
    Compare RepoMind's local deterministic engine against the dedicated Irys adapter
    using the exact same repository question and fetched GitHub files.
    Never fabricates Irys answers or token counts when Irys is not connected.
    """
    owner, repo = parse_github_url(payload.repo_url)
    repo_key = canonical_repo_key(owner, repo)

    metadata = await github.fetch_metadata(owner, repo)
    tree, _ = await github.fetch_tree(owner, repo, metadata.default_branch)

    target_files = select_relevant_files(payload.question, tree, payload.focus_files, limit=4)
    fetched: List[FileContentResponse] = []
    for fp in target_files:
        try:
            fetched.append(await github.fetch_file(owner, repo, fp))
        except GitHubError:
            continue
    fetched_paths = [f.path for f in fetched]

    bb = SwarmBlackboard(repo_key)
    packet = bb.build_synthesis_packet()

    # 1. Local engine run (real timing, real fetched files)
    local_started = time.perf_counter()
    local_reply, local_sources, local_code, _, local_verif, _, _ = await synthesis_agent.run(
        bb,
        metadata,
        payload.question,
        fetched,
        [],
        provider=LocalHeuristicProvider(),
    )
    local_latency_ms = round((time.perf_counter() - local_started) * 1000, 2)

    local_entry = ProviderComparisonEntry(
        provider="local",
        label="RepoMind Local Engine",
        status="completed",
        latency_ms=local_latency_ms,
        response=local_reply,
        sources=local_sources,
        source_accuracy=compute_source_accuracy([s.file_path for s in local_sources], fetched_paths),
        response_quality_heuristic=compute_response_quality_score(
            reply=local_reply,
            sources=local_sources,
            has_code_example=bool(local_code),
        ),
        token_usage=TokenUsageSchema(exposed_by_provider=False),
        verification_status=local_verif,  # type: ignore[arg-type]
        note="Deterministic local grounded synthesis; token usage is not applicable.",
    )

    # 2. Dedicated Irys adapter run (refuses unverified endpoints honestly)
    irys_adapter = DedicatedIrysAdapter()
    irys_op = await irys_adapter.answer_question(metadata, payload.question, fetched, packet)
    irys_sources = [s for s in local_sources if s.file_path in irys_op.cited_files]
    irys_entry = ProviderComparisonEntry(
        provider="irys",
        label="Irys AI Interface",
        status="completed" if irys_op.status == "connected" else irys_op.status,
        latency_ms=irys_op.latency_ms,
        response=irys_op.output,
        sources=irys_sources,
        source_accuracy=compute_source_accuracy(irys_op.cited_files, fetched_paths),
        response_quality_heuristic=compute_response_quality_score(
            reply=irys_op.output or "",
            sources=irys_sources,
            has_code_example=False,
        ),
        token_usage=TokenUsageSchema(
            prompt_tokens=irys_op.usage.prompt_tokens,
            completion_tokens=irys_op.usage.completion_tokens,
            total_tokens=irys_op.usage.total_tokens,
            exposed_by_provider=irys_op.usage.exposed_by_provider,
        ),
        verification_status="ai_suggestion" if irys_op.output else None,
        note=irys_op.message,
    )

    return CompareResponse(
        repo_key=repo_key,
        question=payload.question,
        fetched_files=fetched_paths,
        local_result=local_entry,
        irys_result=irys_entry,
        irys_connection_state=irys_adapter.connection_state,
        irys_connection_state_label=irys_adapter.connection_state_label,
        metrics_note=(
            "response_quality_heuristic is an automated structure/grounding indicator (0–1), not a human grade. "
            "token_usage is populated only when exposed by a connected provider."
        ),
    )
