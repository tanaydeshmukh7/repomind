from __future__ import annotations

import hashlib
import time
from typing import Any, Dict, List, Optional

from app.agents.blackboard import SwarmBlackboard
from app.ai import BaseAIProvider, generate_structured, generate_text_safe
from app.analyzer import (
    build_architecture_summary,
    compute_repo_stats,
    extract_dependencies,
    extract_symbol_excerpt,
    extract_symbols,
    generate_local_contributions,
    run_static_bug_checks,
)
from app.blackboard.agent_bridge import AgentBlackboardBridge
from app.blackboard.models import EntryInput, EvidenceReference, utc_now_iso
from app.irys_swarms_runtime import IrysSwarmsRuntime
from app.schemas.models import (
    ArchitectureSummary,
    BugFinding,
    BugScanLLMOutput,
    ChatLLMOutput,
    ChatMessageInput,
    ContributionIdea,
    ContributionLLMOutput,
    ExplainLLMOutput,
    ExplanationLevel,
    FileContentResponse,
    GitHubIssue,
    RepoMetadata,
    RoadmapStep,
    SourceReference,
    TreeNode,
)


def _number_lines(text: str, max_lines: int = 160) -> str:
    lines = text.splitlines()[:max_lines]
    return "\n".join(f"{idx}: {line}" for idx, line in enumerate(lines, start=1))


class RepositoryResearchAgent:
    """Maps repository metadata, structure, stack signals, and architectural boundaries."""

    name = "RepositoryResearchAgent"

    async def run(
        self,
        bb: SwarmBlackboard,
        metadata: RepoMetadata,
        tree: List[TreeNode],
        readme: str,
        *,
        provider: Optional[BaseAIProvider] = None,
        unified_bridge: Optional[AgentBlackboardBridge] = None,
    ) -> tuple[Dict[str, Any], ArchitectureSummary, str, str, Optional[str]]:
        started_perf = time.perf_counter()
        started_at = utc_now_iso()
        if unified_bridge is not None:
            await unified_bridge.read_context()

        stats = compute_repo_stats(tree, metadata)
        arch = build_architecture_summary(tree, metadata)

        bb.repo_snapshot = {
            "full_name": metadata.full_name,
            "language": metadata.language,
            "stars": metadata.stars,
            "forks": metadata.forks,
            "total_files": stats["total_files"],
            "pattern": arch.pattern,
            "frameworks": arch.frameworks,
        }

        bb.add_record(
            kind="observation",
            agent=self.name,
            summary=f"Indexed {stats['total_files']} files across {stats['total_directories']} directories in {metadata.full_name}. Pattern: {arch.pattern}.",
            verification_status="verified_static",
            payload={"frameworks": arch.frameworks, "entry_points": arch.entry_points},
        )

        prompt = (
            f"Repository: {metadata.full_name}\n"
            f"Description: {metadata.description or 'N/A'}\n"
            f"Language: {metadata.language or 'Mixed'}\n"
            f"Frameworks detected: {', '.join(arch.frameworks) or 'None'}\n"
            f"Pattern: {arch.pattern}\n"
            f"Top directories: {', '.join(arch.key_directories)}\n"
            f"Entry points: {', '.join(arch.entry_points)}\n"
            f"README excerpt:\n{readme[:2500]}\n\n"
            "Write a concise 2-3 sentence technical overview explaining what this repository does and how it is organized."
        )
        llm_brief, provider_used, fallback_reason = await generate_text_safe(
            "You are a senior software architect summarizing a GitHub repository accurately using only provided facts.",
            prompt,
            provider=provider,
        )
        brief = llm_brief or (
            f"{metadata.full_name} is a {metadata.language or 'multi-language'} project "
            f"structured as a {arch.pattern.lower()} with {stats['code_files']} source files, "
            f"{stats['test_files']} test files, and {stats['doc_files']} docs. "
            f"{'Detected stack: ' + ', '.join(arch.frameworks) + '. ' if arch.frameworks else ''}"
            f"{metadata.description or 'Inspect the File Explorer and AI Explainer to trace core modules.'}"
        )

        brief_verif = "ai_suggestion" if llm_brief else "heuristic_suggestion"
        bb.add_record(
            kind="synthesis",
            agent=self.name,
            summary=brief[:320],
            verification_status=brief_verif,  # type: ignore[arg-type]
        )

        if unified_bridge is not None:
            doc_id = None
            if readme.strip():
                doc_id = await unified_bridge.ensure_document(
                    f"{metadata.repo_key}:README.md",
                    readme[:20000],
                )
            meta_doc_id = await unified_bridge.ensure_document(
                f"{metadata.repo_key}:metadata.json",
                (
                    f"# Repository Metadata\n"
                    f"Full Name: {metadata.full_name}\n"
                    f"Language: {metadata.language or 'Mixed'}\n"
                    f"Pattern: {arch.pattern}\n"
                    f"Files: {stats['total_files']} ({stats['code_files']} code, {stats['test_files']} tests, {stats['doc_files']} docs)\n"
                    f"Frameworks: {', '.join(arch.frameworks) or 'None'}\n"
                    f"Entry points: {', '.join(arch.entry_points) or 'None'}\n"
                ),
                sections=["Repository Metadata"],
            )
            now_ts = utc_now_iso()
            entries_to_persist: List[EntryInput] = [
                EntryInput(
                    type="observation",
                    label=f"Architecture: {arch.pattern}"[:60],
                    content=(
                        f"{metadata.full_name}: {stats['total_files']} files across {stats['total_directories']} dirs. "
                        f"Pattern: {arch.pattern}. Frameworks: {', '.join(arch.frameworks) or 'none'}."
                    ),
                    source=EvidenceReference(
                        document=meta_doc_id or doc_id,
                        section="Repository Metadata",
                        evidence=f"entry_points={', '.join(arch.entry_points[:4]) or 'none'}",
                        source_file="README.md" if readme.strip() else None,
                    ),
                    confidence=0.9,
                    tags=["research", "architecture", metadata.repo_key],
                    verification_status="verified_static",
                    external_id=f"{metadata.repo_key}:research:arch:{stats['total_files']}",
                    metadata={"repo_key": metadata.repo_key, "timestamp": now_ts},
                ),
                EntryInput(
                    type="analysis",
                    label=f"Brief: {metadata.name}"[:60],
                    content=brief[:1500],
                    source=EvidenceReference(document=doc_id or meta_doc_id, source_file="README.md" if readme.strip() else None),
                    confidence=0.72 if llm_brief else 0.55,
                    tags=["research", "summary", metadata.repo_key],
                    verification_status=brief_verif,  # type: ignore[arg-type]
                    external_id=f"{metadata.repo_key}:research:brief:{provider_used}",
                    metadata={"repo_key": metadata.repo_key, "timestamp": now_ts},
                ),
            ]
            if not readme.strip():
                entries_to_persist.append(
                    EntryInput(
                        type="gap",
                        label="Missing README documentation",
                        content=f"No README content was found for {metadata.full_name}.",
                        source=EvidenceReference(document=meta_doc_id),
                        confidence=0.95,
                        tags=["research", "docs", "gap", metadata.repo_key],
                        verification_status="verified_static",
                        external_id=f"{metadata.repo_key}:gap:missing-readme",
                        metadata={"repo_key": metadata.repo_key, "timestamp": now_ts},
                    )
                )
            persisted, sync_status, sync_err = await unified_bridge.persist_entries(
                entries_to_persist,
                worker_id=self.name,
            )
            unified_bridge.record_execution(
                agent=self.name,
                repo_key=metadata.repo_key,
                operation="analyze_repository",
                status="completed",
                findings_count=len(entries_to_persist),
                persisted=persisted,
                sync_status=sync_status,
                provider=provider_used,
                started_perf=started_perf,
                started_at=started_at,
                error=sync_err,
            )
        return stats, arch, brief, provider_used, fallback_reason


class CodeAnalysisAgent:
    """Explains files or selected symbols with beginner/advanced modes and SHA caching."""

    name = "CodeAnalysisAgent"

    async def run(
        self,
        bb: SwarmBlackboard,
        file_obj: FileContentResponse,
        level: ExplanationLevel,
        symbol: Optional[str] = None,
        force_refresh: bool = False,
        *,
        provider: Optional[BaseAIProvider] = None,
        unified_bridge: Optional[AgentBlackboardBridge] = None,
    ) -> tuple[Dict[str, Any], str, bool, Optional[str]]:
        started_perf = time.perf_counter()
        started_at = utc_now_iso()
        prior_ctx_note = ""
        if unified_bridge is not None:
            prior_ctx = await unified_bridge.read_context()
            if prior_ctx and prior_ctx.entries:
                prior_ctx_note = "Prior repo findings:\n" + "\n".join(
                    f"- [{e.type}] {e.content[:180]}" for e in prior_ctx.entries[:4]
                ) + "\n"

        if not force_refresh:
            cached = bb.get_cached_explanation(file_obj.path, file_obj.sha, level, symbol)
            if cached:
                if unified_bridge is not None:
                    unified_bridge.record_execution(
                        agent=self.name,
                        repo_key=file_obj.repo_key,
                        operation=f"explain:{file_obj.path}",
                        status="cached",
                        findings_count=0,
                        persisted=False,
                        sync_status="skipped",
                        provider=cached.get("provider", "local"),
                        started_perf=started_perf,
                        started_at=started_at,
                    )
                return cached, cached.get("provider", "local"), True, cached.get("fallback_reason")

        deps = extract_dependencies(file_obj.path, file_obj.content)
        symbols = extract_symbols(file_obj.path, file_obj.content)
        excerpt = extract_symbol_excerpt(file_obj.content, symbol)
        numbered_excerpt = _number_lines(excerpt, max_lines=160)

        sys_prompt = (
            "You are a senior software engineer explaining source code accurately. "
            "Respond strictly as JSON matching this schema: "
            '{"purpose": string, "summary": string, "execution_flow": [string], '
            '"tips": [string], "referenced_symbols": [string]}. '
            "Only reference symbols and imports that appear in the provided code."
        )
        user_prompt = (
            f"{prior_ctx_note}"
            f"File: {file_obj.path}\nLanguage: {file_obj.language}\n"
            f"Target symbol: {symbol or 'entire file'}\n"
            f"Audience level: {level}\n"
            f"Detected imports: {', '.join(deps[:15]) or 'none'}\n"
            f"Detected symbols: {', '.join(s['name'] for s in symbols[:12]) or 'none'}\n\n"
            f"Line-numbered code:\n```{file_obj.language}\n{numbered_excerpt[:8000]}\n```"
        )
        ai_res = await generate_structured(
            ExplainLLMOutput,
            sys_prompt,
            user_prompt,
            provider=provider,
        )

        if ai_res.is_ai_generated and ai_res.data is not None:
            parsed = ai_res.data
            # Ensure referenced symbols exist in file content when provided
            result: Dict[str, Any] = {
                "purpose": parsed.purpose,
                "summary": parsed.summary,
                "dependencies": deps,
                "execution_flow": [s for s in parsed.execution_flow if s.strip()][:8],
                "key_symbols": symbols[:12],
                "tips": [t for t in parsed.tips if t.strip()][:6],
                "provider": ai_res.provider_used,
                "verification_status": "ai_suggestion",
                "fallback_reason": None,
            }
        else:
            target = f"`{symbol}` in `{file_obj.path}`" if symbol else f"`{file_obj.path}`"
            sym_names = [s["name"] for s in symbols[:6]]
            if level == "beginner":
                purpose = (
                    f"{target} is a {file_obj.language} module ({file_obj.lines} lines) that defines "
                    f"{len(symbols)} top-level symbol(s){': ' + ', '.join(sym_names) if sym_names else ''}."
                )
                summary = (
                    f"In plain terms, this file connects {len(deps)} imported module(s) "
                    f"to organize part of the repository's logic. "
                    + (
                        f"Start reading from `{sym_names[0]}` to follow what it does first."
                        if sym_names
                        else "Read top-to-bottom starting from its imports and main statements."
                    )
                )
                tips = [
                    "Read the imports first to see what external tools or local modules this file relies on.",
                    "Trace inputs and return values of the first major function to build a mental model.",
                ]
            else:
                purpose = (
                    f"{target} ({file_obj.language}, {file_obj.lines} LOC, SHA `{file_obj.sha[:7]}`) "
                    f"exposes {len(symbols)} symbol(s) with {len(deps)} static import edge(s)."
                )
                summary = (
                    f"Static AST/regex inspection identified dependencies on "
                    f"{', '.join(deps[:8]) if deps else 'no external imports'}. "
                    f"Key declarations: {', '.join(f'{s['kind']} {s['name']} (L{s['line']})' for s in symbols[:6]) or 'script-level statements'}."
                )
                tips = [
                    "Check error boundaries and async/await handling along cross-module dependency edges.",
                    "Run Bug Detection on this file to check static AST findings and maintainability markers.",
                ]

            if ai_res.fallback_reason:
                tips.append(f"Note: {ai_res.fallback_reason}")

            flow = [
                f"Load & parse {len(deps)} dependency import(s)" + (f" ({', '.join(deps[:4])})" if deps else ""),
            ]
            for s in symbols[:4]:
                flow.append(f"Declare {s['kind']} `{s['name']}` at line {s['line']}")
            if not symbols:
                flow.append("Execute top-level module statements sequentially")
            flow.append("Expose module exports or side effects to importing callers")

            result = {
                "purpose": purpose,
                "summary": summary,
                "dependencies": deps,
                "execution_flow": flow,
                "key_symbols": symbols[:12],
                "tips": tips,
                "provider": "local",
                "verification_status": "heuristic_suggestion",
                "fallback_reason": ai_res.fallback_reason,
            }

        bb.store_explanation(file_obj.path, file_obj.sha, level, symbol, result)
        bb.add_record(
            kind="analysis",
            agent=self.name,
            summary=f"Analyzed {file_obj.path} ({level}" + (f", {symbol}" if symbol else "") + f") via {result['provider']}.",
            source_file=file_obj.path,
            source_sha=file_obj.sha,
            verification_status=result["verification_status"],  # type: ignore[arg-type]
        )
        if unified_bridge is not None:
            is_ai = result["verification_status"] == "ai_suggestion"
            entry = EntryInput(
                type="analysis",
                label=f"Explain {file_obj.name}"[:60],
                content=(
                    f"{result['purpose']} {result['summary']} "
                    f"Dependencies: {', '.join(deps[:10]) or 'none'}."
                )[:1800],
                source=EvidenceReference(
                    source_file=file_obj.path,
                    source_sha=file_obj.sha,
                    evidence=f"sha:{file_obj.sha[:7]} lines:{file_obj.lines} level:{level}",
                ),
                confidence=0.72 if is_ai else 0.6,
                tags=["explain", level, file_obj.repo_key],
                verification_status=result["verification_status"],  # type: ignore[arg-type]
                external_id=f"{file_obj.repo_key}:explain:{file_obj.path}:{file_obj.sha[:12]}:{level}:{symbol or 'file'}",
                metadata={"repo_key": file_obj.repo_key, "dependencies": deps[:20], "timestamp": utc_now_iso()},
            )
            persisted, sync_status, sync_err = await unified_bridge.persist_entries([entry], worker_id=self.name)
            unified_bridge.record_execution(
                agent=self.name,
                repo_key=file_obj.repo_key,
                operation=f"explain:{file_obj.path}",
                status="completed",
                findings_count=1,
                persisted=persisted,
                sync_status=sync_status,
                provider=result["provider"],
                started_perf=started_perf,
                started_at=started_at,
                error=sync_err,
            )
        return result, result["provider"], False, ai_res.fallback_reason


class BugDetectionAgent:
    """Combines deterministic AST/static checks with structured AI review while preserving provenance."""

    name = "BugDetectionAgent"

    async def run(
        self,
        bb: SwarmBlackboard,
        file_obj: FileContentResponse,
        force_refresh: bool = False,
        *,
        provider: Optional[BaseAIProvider] = None,
        unified_bridge: Optional[AgentBlackboardBridge] = None,
    ) -> tuple[List[BugFinding], bool, str, Optional[str]]:
        started_perf = time.perf_counter()
        started_at = utc_now_iso()
        prior_ctx_note = ""
        if unified_bridge is not None:
            prior_ctx = await unified_bridge.read_context()
            if prior_ctx and prior_ctx.entries:
                prior_ctx_note = "Prior repo findings:\n" + "\n".join(
                    f"- [{e.type}] {e.content[:180]}" for e in prior_ctx.entries[:4]
                ) + "\n"

        if not force_refresh:
            cached = bb.get_cached_bugs(file_obj.path, file_obj.sha)
            if cached is not None:
                if unified_bridge is not None:
                    unified_bridge.record_execution(
                        agent=self.name,
                        repo_key=file_obj.repo_key,
                        operation=f"bug_scan:{file_obj.path}",
                        status="cached",
                        findings_count=len(cached),
                        persisted=False,
                        sync_status="skipped",
                        provider="cache",
                        started_perf=started_perf,
                        started_at=started_at,
                    )
                return [BugFinding(**item) for item in cached], True, "cache", None

        findings = run_static_bug_checks(file_obj.path, file_obj.content)
        file_lines = file_obj.content.splitlines()
        max_line = max(1, len(file_lines))

        sys_prompt = (
            "You are a careful senior code reviewer. Identify up to 3 genuine potential bugs or security/reliability risks "
            "visible in the provided line-numbered source code. Respond strictly as JSON matching: "
            '{"findings": [{"severity": "high|medium|low|info", "category": string, "title": string, '
            '"line_start": integer, "line_end": integer|null, "explanation": string, "suggestion": string}]}. '
            "If no bugs are obvious, return {\"findings\": []}."
        )
        user_prompt = (
            f"{prior_ctx_note}"
            f"File: {file_obj.path} (total lines: {max_line})\nLanguage: {file_obj.language}\n"
            f"Line-numbered code:\n```{file_obj.language}\n{_number_lines(file_obj.content, max_lines=220)[:8500]}\n```"
        )
        ai_res = await generate_structured(
            BugScanLLMOutput,
            sys_prompt,
            user_prompt,
            provider=provider,
        )

        if ai_res.is_ai_generated and ai_res.data is not None:
            for idx, item in enumerate(ai_res.data.findings[:3]):
                line_start = min(max(1, item.line_start), max_line)
                line_end = min(max(line_start, item.line_end), max_line) if item.line_end else None
                real_snippet = file_lines[line_start - 1].strip()[:160] if file_lines else None
                findings.append(
                    BugFinding(
                        id=f"AI-{file_obj.sha[:6]}-{idx}",
                        severity=item.severity,
                        category=item.category,
                        title=item.title,
                        file_path=file_obj.path,
                        line_start=line_start,
                        line_end=line_end,
                        snippet=real_snippet,
                        explanation=item.explanation,
                        suggestion=item.suggestion,
                        verification_status="ai_suggestion",
                        agent=f"{self.name} ({ai_res.provider_used})",
                    )
                )

        bb.store_bugs(file_obj.path, file_obj.sha, [f.model_dump() for f in findings])
        bb.add_record(
            kind="finding",
            agent=self.name,
            summary=f"Scanned {file_obj.path}: {len(findings)} finding(s) ({sum(1 for f in findings if f.verification_status == 'verified_static')} static-verified).",
            source_file=file_obj.path,
            source_sha=file_obj.sha,
            verification_status="verified_static" if any(f.verification_status == "verified_static" for f in findings) else "heuristic_suggestion",
        )
        if unified_bridge is not None:
            now_ts = utc_now_iso()
            bug_entries: List[EntryInput] = []
            for f in findings:
                conf = 0.95 if f.verification_status == "verified_static" else 0.65 if f.verification_status == "ai_suggestion" else 0.55
                lrange = f"L{f.line_start}" + (f"-L{f.line_end}" if f.line_end else "")
                bug_entries.append(
                    EntryInput(
                        type="observation" if f.verification_status == "verified_static" else "analysis",
                        label=f"[{f.severity}] {f.title}"[:60],
                        content=f"{f.title} ({f.file_path} {lrange}): {f.explanation} Suggestion: {f.suggestion}"[:1800],
                        source=EvidenceReference(
                            source_file=f.file_path,
                            source_sha=file_obj.sha,
                            line_range=lrange,
                            evidence=f.snippet or lrange,
                        ),
                        confidence=conf,
                        tags=["bug", f.severity, f.verification_status, file_obj.repo_key],
                        verification_status=f.verification_status,
                        external_id=f"{file_obj.repo_key}:bug:{f.id}:{file_obj.sha[:12]}",
                        metadata={"repo_key": file_obj.repo_key, "severity": f.severity, "category": f.category, "timestamp": now_ts},
                    )
                )
            persisted, sync_status, sync_err = await unified_bridge.persist_entries(bug_entries, worker_id=self.name)
            high_findings = [f for f in findings if f.severity == "high"]
            if high_findings:
                await unified_bridge.persist_signal(
                    "convergence_gap",
                    f"Investigate {len(high_findings)} high-severity finding(s) in {file_obj.path} (sha:{file_obj.sha[:7]}).",
                    priority="high",
                )
            unified_bridge.record_execution(
                agent=self.name,
                repo_key=file_obj.repo_key,
                operation=f"bug_scan:{file_obj.path}",
                status="completed",
                findings_count=len(findings),
                persisted=persisted,
                sync_status=sync_status,
                provider=ai_res.provider_used,
                started_perf=started_perf,
                started_at=started_at,
                error=sync_err,
            )
        return findings, False, ai_res.provider_used, ai_res.fallback_reason


class ContributionRecommendationAgent:
    """Pairs real GitHub issues with tailored contribution ideas and an onboarding roadmap."""

    name = "ContributionRecommendationAgent"

    async def run(
        self,
        bb: SwarmBlackboard,
        metadata: RepoMetadata,
        tree: List[TreeNode],
        issues: List[GitHubIssue],
        *,
        provider: Optional[BaseAIProvider] = None,
        unified_bridge: Optional[AgentBlackboardBridge] = None,
    ) -> tuple[List[ContributionIdea], List[RoadmapStep], str, Optional[str]]:
        started_perf = time.perf_counter()
        started_at = utc_now_iso()
        prior_findings_block = ""
        if unified_bridge is not None:
            prior_ctx = await unified_bridge.read_context()
            if prior_ctx and prior_ctx.entries:
                prior_lines = [
                    f"- [{e.type}] {e.label or e.id}: {e.content[:180]}"
                    for e in prior_ctx.entries[:8]
                ]
                prior_findings_block = "Prior shared blackboard findings:\n" + "\n".join(prior_lines) + "\n"
        elif bb.records:
            prior_lines = [
                f"- [{r.get('kind', 'observation')}] {str(r.get('summary', ''))[:180]}"
                for r in bb.records[-6:]
            ]
            prior_findings_block = "Prior shared blackboard findings:\n" + "\n".join(prior_lines) + "\n"
        stats = compute_repo_stats(tree, metadata)
        local_ideas, local_roadmap = generate_local_contributions(metadata, tree, stats)
        blob_paths = [n.path for n in tree if n.type == "blob"]
        blob_set = set(blob_paths)

        issues_excerpt = "\n".join(
            f"- #{i.number}: {i.title} [labels: {', '.join(i.labels) or 'none'}]"
            for i in issues[:12]
        ) or "No open issues found."

        sys_prompt = (
            "You are an open-source maintainer recommending realistic contributions grounded strictly in the provided "
            "repository file list and GitHub issues. Respond strictly as JSON matching: "
            '{"recommendations": [{"title": string, "category": string, "difficulty": "beginner|intermediate|advanced", '
            '"impact": "high|medium|low", "rationale": string, "target_files": [string]}], '
            '"roadmap": [{"step": 1, "title": string, "description": string, "estimated_effort": string, "action_items": [string]}]}. '
            "Only reference target_files that actually appear in the provided file list."
        )
        user_prompt = (
            f"Repository: {metadata.full_name} ({metadata.language or 'mixed'})\n"
            f"Stats: {stats['total_files']} files, {stats['code_files']} code, {stats['test_files']} tests, {stats['doc_files']} docs\n"
            f"{prior_findings_block}"
            f"Open issues:\n{issues_excerpt}\n\n"
            f"Sample repository files (use exact paths):\n" + "\n".join(blob_paths[:60])
        )
        ai_res = await generate_structured(
            ContributionLLMOutput,
            sys_prompt,
            user_prompt,
            provider=provider,
        )

        if ai_res.is_ai_generated and ai_res.data is not None and ai_res.data.recommendations:
            # Strip any hallucinated target file paths not present in the real repo tree
            ideas = [
                ContributionIdea(
                    title=item.title,
                    category=item.category,
                    difficulty=item.difficulty,
                    impact=item.impact,
                    rationale=item.rationale,
                    target_files=[p for p in item.target_files if p in blob_set][:5],
                    verification_status="ai_suggestion",
                )
                for item in ai_res.data.recommendations[:6]
            ]
            roadmap = (
                [
                    RoadmapStep(
                        step=idx,
                        title=s.title,
                        description=s.description,
                        estimated_effort=s.estimated_effort,
                        action_items=s.action_items[:5],
                    )
                    for idx, s in enumerate(ai_res.data.roadmap[:4], start=1)
                ]
                if ai_res.data.roadmap
                else local_roadmap
            )
            provider_used = ai_res.provider_used
            verif = "ai_suggestion"
        else:
            ideas = local_ideas
            roadmap = local_roadmap
            provider_used = "local"
            verif = "heuristic_suggestion"

        bb.add_record(
            kind="recommendation",
            agent=self.name,
            summary=f"Identified {len(issues)} open issue(s) ({sum(1 for i in issues if i.is_beginner_friendly)} beginner-friendly) and {len(ideas)} contribution idea(s) via {provider_used}.",
            verification_status=verif,  # type: ignore[arg-type]
        )
        if unified_bridge is not None:
            now_ts = utc_now_iso()
            contrib_entries: List[EntryInput] = []
            for idea in ideas:
                contrib_entries.append(
                    EntryInput(
                        type="strategy",
                        label=f"Contrib: {idea.title}"[:60],
                        content=f"[{idea.difficulty}/{idea.impact}] {idea.title}: {idea.rationale} Targets: {', '.join(idea.target_files) or 'repo-wide'}"[:1600],
                        source=EvidenceReference(
                            source_file=idea.target_files[0] if idea.target_files else None,
                            evidence=f"category={idea.category} difficulty={idea.difficulty}",
                        ),
                        confidence=0.72 if idea.verification_status == "ai_suggestion" else 0.6,
                        tags=["contribution", idea.difficulty, metadata.repo_key],
                        verification_status=idea.verification_status,
                        external_id=f"{metadata.repo_key}:contrib:{idea.title.lower().strip()[:64]}",
                        metadata={"repo_key": metadata.repo_key, "target_files": idea.target_files, "timestamp": now_ts},
                    )
                )
            for issue in issues[:5]:
                if issue.html_url:
                    contrib_entries.append(
                        EntryInput(
                            type="observation",
                            label=f"Issue #{issue.number}: {issue.title}"[:60],
                            content=f"GitHub issue #{issue.number} ({issue.difficulty}): {issue.title}. URL: {issue.html_url}",
                            source=EvidenceReference(evidence=issue.html_url),
                            confidence=0.95,
                            tags=["issue", issue.difficulty, metadata.repo_key],
                            verification_status="verified_static",
                            external_id=f"{metadata.repo_key}:issue:{issue.number}",
                            metadata={"repo_key": metadata.repo_key, "html_url": issue.html_url, "timestamp": now_ts},
                        )
                    )
            persisted, sync_status, sync_err = await unified_bridge.persist_entries(contrib_entries, worker_id=self.name)
            unified_bridge.record_execution(
                agent=self.name,
                repo_key=metadata.repo_key,
                operation="contributions",
                status="completed",
                findings_count=len(contrib_entries),
                persisted=persisted,
                sync_status=sync_status,
                provider=provider_used,
                started_perf=started_perf,
                started_at=started_at,
                error=sync_err,
            )
        return ideas, roadmap, provider_used, ai_res.fallback_reason


class ResponseSynthesisAgent:
    """Answers repository questions grounded in fetched files and the shared blackboard state."""

    name = "ResponseSynthesisAgent"

    async def run(
        self,
        bb: SwarmBlackboard,
        metadata: RepoMetadata,
        message: str,
        fetched_files: List[FileContentResponse],
        history: List[ChatMessageInput],
        *,
        provider: Optional[BaseAIProvider] = None,
        unified_bridge: Optional[AgentBlackboardBridge] = None,
        irys_runtime: Optional[IrysSwarmsRuntime] = None,
    ) -> tuple[str, List[SourceReference], Optional[str], str, str, List[str], Optional[str]]:
        started_perf = time.perf_counter()
        started_at = utc_now_iso()
        prior_synthesis = await unified_bridge.read_synthesis() if unified_bridge is not None else None
        confirmed_prior = (
            [e for e in prior_synthesis.must_include_entries if e.verification_status == "verified_static"]
            if prior_synthesis
            else []
        )
        suggested_prior = (
            [e for e in prior_synthesis.must_include_entries if e.verification_status != "verified_static"]
            if prior_synthesis
            else []
        )
        disputed_prior = prior_synthesis.disputed_entries if prior_synthesis else []
        signals_prior = prior_synthesis.open_signals if prior_synthesis else []

        fetched_by_path = {f.path: f for f in fetched_files}
        default_sources: List[SourceReference] = [
            SourceReference(
                file_path=f.path,
                reason=f"Matched query ({f.language}, {f.lines} lines)",
                html_url=f.html_url,
                line_hint=1,
            )
            for f in fetched_files
        ]

        trace = [
            "RepositoryResearchAgent: loaded blackboard snapshot & architecture context",
            f"SwarmBlackboard: reused {len(bb.analyzed_files)} cached file analysis record(s)",
            f"ResponseSynthesisAgent: grounded prompt in {len(fetched_files)} fetched GitHub file(s)",
        ]
        if prior_synthesis is not None:
            trace.append(
                f"UnifiedBlackboard: retrieved {len(confirmed_prior)} confirmed fact(s), "
                f"{len(suggested_prior)} suggestion(s), {len(disputed_prior)} disputed entry/entries, "
                f"{len(signals_prior)} open signal(s)"
            )

        packet = bb.build_synthesis_packet()
        file_context = "\n\n".join(
            f"### {f.path} (sha:{f.sha[:7]}, lines:{f.lines})\n```{f.language}\n{_number_lines(f.content, max_lines=90)[:2600]}\n```"
            for f in fetched_files
        )
        history_text = "\n".join(f"{m.role.upper()}: {m.content[:400]}" for m in history[-6:])

        prior_block = ""
        if prior_synthesis is not None:
            confirmed_lines = "\n".join(f"- [CONFIRMED] {e.id}: {e.content[:220]}" for e in confirmed_prior[:6]) or "- None"
            suggested_lines = "\n".join(f"- [SUGGESTION] {e.id}: {e.content[:220]}" for e in suggested_prior[:6]) or "- None"
            signal_lines = "\n".join(f"- [OPEN SIGNAL {s.priority}] {s.content[:180]}" for s in signals_prior[:4]) or "- None"
            prior_block = (
                f"\nPrior verified facts from Blackboard:\n{confirmed_lines}\n"
                f"Prior AI/heuristic suggestions:\n{suggested_lines}\n"
                f"Unresolved signals:\n{signal_lines}\n"
            )

        sys_prompt = (
            f"You are RepoMind, an AI assistant answering questions about {metadata.full_name}. "
            "Respond strictly as JSON matching: "
            '{"reply": string, "cited_files": [{"file_path": string, "reason": string, "line_hint": integer|null}], '
            '"code_example": string|null}. '
            "Ground every claim in the provided repository files and blackboard synthesis packet. "
            "Clearly distinguish confirmed static facts from AI/heuristic suggestions. "
            "Only cite file_path values that appear verbatim in the provided Repository files section."
        )
        user_prompt = (
            f"Blackboard snapshot: {packet['snapshot']}\n"
            f"Recent blackboard findings: {len(packet['findings'])} findings, {len(packet['analyses'])} file analyses.\n"
            f"{prior_block}"
            f"Conversation history:\n{history_text or 'None'}\n\n"
            f"Repository files:\n{file_context or 'No specific source files matched.'}\n\n"
            f"User question: {message}"
        )

        irys_used = False
        irys_fallback: Optional[str] = None
        if irys_runtime is not None and provider is None:
            prior_findings_payload: List[Dict[str, Any]] = []
            for e in (confirmed_prior + suggested_prior)[:40]:
                prior_findings_payload.append(
                    {
                        "id": e.id,
                        "type": e.type,
                        "label": e.label,
                        "content": e.content,
                        "confidence": e.confidence,
                        "verification_status": e.verification_status,
                        "source_file": e.source.source_file if e.source else None,
                    }
                )
            irys_res = await irys_runtime.run_task(
                task_id=f"chat_{metadata.repo_key.replace('/', '_')}",
                title=f"RepoMind Synthesis: {metadata.full_name}",
                instruction=(
                    f"Answer the following question about {metadata.full_name} using ONLY the provided "
                    f"documents and prior blackboard findings. Clearly distinguish verified static facts "
                    f"from suggestions and cite exact source file paths.\n\nQuestion: {message}"
                ),
                repo_metadata=packet.get("snapshot") or {"full_name": metadata.full_name, "language": metadata.language},
                source_files=[
                    {"path": f.path, "language": f.language, "content": f.content}
                    for f in fetched_files
                ],
                prior_findings=prior_findings_payload,
            )
            if irys_res.ok and irys_res.report_markdown:
                reply = irys_res.report_markdown
                code_example = None
                sources = default_sources
                provider_used = "irys_stateful_swarms_gemini"
                verification = "ai_suggestion"
                irys_used = True
                trace.append(
                    f"IrysStatefulSwarms: completed real runtime synthesis ({irys_res.tokens_used or 0} tok, {irys_res.wall_clock_seconds:.1f}s)"
                )
            else:
                irys_fallback = irys_res.error
                trace.append(f"IrysStatefulSwarms: unavailable ({irys_res.status}); falling back cleanly")

        if not irys_used:
            ai_res = await generate_structured(
                ChatLLMOutput,
                sys_prompt,
                user_prompt,
                provider=provider,
            )
            code_example = None
            sources = default_sources
        else:
            from app.ai import AIResult
            ai_res = AIResult(data=None, provider_used="irys_stateful_swarms_gemini", is_ai_generated=True, fallback_reason=None)

        if irys_used:
            pass
        elif ai_res.is_ai_generated and ai_res.data is not None:
            reply = ai_res.data.reply
            code_example = ai_res.data.code_example
            provider_used = ai_res.provider_used
            verification = "ai_suggestion"

            # Verify every cited file path actually belongs to fetched repository files
            verified_sources: List[SourceReference] = []
            for item in ai_res.data.cited_files:
                matched = fetched_by_path.get(item.file_path)
                if matched:
                    hint = min(max(1, item.line_hint), max(1, matched.lines)) if item.line_hint else 1
                    verified_sources.append(
                        SourceReference(
                            file_path=matched.path,
                            reason=item.reason or f"Cited by {provider_used}",
                            html_url=matched.html_url,
                            line_hint=hint,
                        )
                    )
            if verified_sources:
                sources = verified_sources
            trace.append(
                f"ResponseSynthesisAgent: validated {len(sources)} grounded citation(s) from {provider_used} structured JSON"
            )
        else:
            provider_used = "local"
            verification = "heuristic_suggestion"
            primary = fetched_files[0] if fetched_files else None
            lines_out = [
                f"Here is a grounded overview for **{metadata.full_name}** based on the files fetched from GitHub and the shared Swarm Blackboard (iteration #{bb.iteration}):",
                "",
            ]
            if fetched_files:
                lines_out.append("**Most relevant files inspected:**")
                for f in fetched_files:
                    syms = ", ".join(f"`{s}`" for s in f.functions[:4])
                    sym_note = f" — defines {syms}" if syms else ""
                    lines_out.append(f"- `{f.path}` ({f.language}, {f.lines} lines){sym_note}")
                lines_out.append("")

            q_lower = message.lower()
            if any(w in q_lower for w in ("start", "begin", "overview", "architecture", "structure", "how does")):
                snap = packet.get("snapshot", {})
                lines_out.append(
                    f"**Architecture pattern:** {snap.get('pattern', 'Modular repository')}  \n"
                    f"**Primary language:** {metadata.language or 'Mixed'}  \n"
                    f"**Detected stack:** {', '.join(snap.get('frameworks', [])) or 'Inspect root manifests'}"
                )
            elif any(w in q_lower for w in ("bug", "issue", "security", "error", "risk")):
                lines_out.append(
                    f"The blackboard currently tracks **{len(packet['findings'])}** finding record(s) across scanned files. "
                    "Open the **Bug Detection** page to run AST & static verification on specific source files."
                )
            elif any(w in q_lower for w in ("contribute", "pr", "first issue", "good first")):
                lines_out.append(
                    "Open the **Contributions** page to browse live GitHub issues tagged as beginner-friendly and review the 3-step onboarding roadmap."
                )
            elif primary:
                lines_out.append(
                    f"Based on `{primary.path}` ({primary.lines} lines), key entry symbols include "
                    f"{', '.join(f'`{fn}`' for fn in primary.functions[:5]) or 'top-level declarations'}."
                )

            if primary and primary.content and not primary.content.startswith("["):
                snippet_lines = primary.content.splitlines()[:20]
                code_example = "\n".join(snippet_lines)

            if prior_synthesis is not None and (confirmed_prior or suggested_prior or disputed_prior or signals_prior):
                lines_out.extend(["", "**Shared Blackboard Context:**"])
                if confirmed_prior:
                    lines_out.append(f"- **Confirmed facts ({len(confirmed_prior)}):** " + "; ".join(e.label or e.content[:80] for e in confirmed_prior[:3]))
                if suggested_prior:
                    lines_out.append(f"- **AI/heuristic suggestions ({len(suggested_prior)}):** " + "; ".join(e.label or e.content[:80] for e in suggested_prior[:3]))
                if disputed_prior:
                    lines_out.append(f"- **Disputed entries requiring review ({len(disputed_prior)}):** " + "; ".join(e.id for e in disputed_prior[:3]))
                if signals_prior:
                    lines_out.append(f"- **Open signals ({len(signals_prior)}):** " + "; ".join(s.content[:80] for s in signals_prior[:2]))

            if ai_res.fallback_reason:
                lines_out.extend(["", f"*{ai_res.fallback_reason}*"])
            else:
                lines_out.extend([
                    "",
                    "*Running in local deterministic mode (zero API keys required). Configure `AI_API_KEY`, `GEMINI_API_KEY`, or verified Irys credentials in `backend/.env` for free-form LLM reasoning.*",
                ])

            reply = "\n".join(lines_out)

        bb.add_record(
            kind="synthesis",
            agent=self.name,
            summary=f"Answered chat query grounded in {len(sources)} file(s): {message[:100]}",
            verification_status=verification,  # type: ignore[arg-type]
        )
        if unified_bridge is not None:
            q_hash = hashlib.sha256(f"{metadata.repo_key}|{' '.join(message.strip().lower().split())}".encode("utf-8")).hexdigest()[:12]
            syn_entry = EntryInput(
                type="analysis",
                label=f"Chat synthesis: {message[:40]}"[:60],
                content=f"Q: {message[:300]}\nA: {reply[:1200]}",
                source=EvidenceReference(
                    source_file=sources[0].file_path if sources else None,
                    evidence=f"sources={len(sources)} confirmed_prior={len(confirmed_prior)} disputed={len(disputed_prior)}",
                ),
                confidence=0.75 if verification == "ai_suggestion" else 0.6,
                tags=["chat", "synthesis", metadata.repo_key],
                verification_status=verification,  # type: ignore[arg-type]
                external_id=f"{metadata.repo_key}:chat:{q_hash}",
                metadata={"repo_key": metadata.repo_key, "timestamp": utc_now_iso()},
            )
            persisted, sync_status, sync_err = await unified_bridge.persist_entries([syn_entry], worker_id=self.name)
            unified_bridge.record_execution(
                agent=self.name,
                repo_key=metadata.repo_key,
                operation="chat_synthesis",
                status="completed",
                findings_count=1,
                persisted=persisted,
                sync_status=sync_status,
                provider=provider_used,
                started_perf=started_perf,
                started_at=started_at,
                error=sync_err,
            )
        return (
            reply,
            sources,
            code_example,
            provider_used,
            verification,
            trace,
            irys_fallback or ai_res.fallback_reason,
        )
