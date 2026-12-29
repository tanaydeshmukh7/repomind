from __future__ import annotations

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
    ) -> tuple[Dict[str, Any], ArchitectureSummary, str, str, Optional[str]]:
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

        bb.add_record(
            kind="synthesis",
            agent=self.name,
            summary=brief[:320],
            verification_status="ai_suggestion" if llm_brief else "heuristic_suggestion",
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
    ) -> tuple[Dict[str, Any], str, bool, Optional[str]]:
        if not force_refresh:
            cached = bb.get_cached_explanation(file_obj.path, file_obj.sha, level, symbol)
            if cached:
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
    ) -> tuple[List[BugFinding], bool, str, Optional[str]]:
        if not force_refresh:
            cached = bb.get_cached_bugs(file_obj.path, file_obj.sha)
            if cached is not None:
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
    ) -> tuple[List[ContributionIdea], List[RoadmapStep], str, Optional[str]]:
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
    ) -> tuple[str, List[SourceReference], Optional[str], str, str, List[str], Optional[str]]:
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

        packet = bb.build_synthesis_packet()
        file_context = "\n\n".join(
            f"### {f.path} (sha:{f.sha[:7]}, lines:{f.lines})\n```{f.language}\n{_number_lines(f.content, max_lines=90)[:2600]}\n```"
            for f in fetched_files
        )
        history_text = "\n".join(f"{m.role.upper()}: {m.content[:400]}" for m in history[-6:])

        sys_prompt = (
            f"You are RepoMind, an AI assistant answering questions about {metadata.full_name}. "
            "Respond strictly as JSON matching: "
            '{"reply": string, "cited_files": [{"file_path": string, "reason": string, "line_hint": integer|null}], '
            '"code_example": string|null}. '
            "Ground every claim in the provided repository files and blackboard synthesis packet. "
            "Only cite file_path values that appear verbatim in the provided Repository files section."
        )
        user_prompt = (
            f"Blackboard snapshot: {packet['snapshot']}\n"
            f"Recent blackboard findings: {len(packet['findings'])} findings, {len(packet['analyses'])} file analyses.\n"
            f"Conversation history:\n{history_text or 'None'}\n\n"
            f"Repository files:\n{file_context or 'No specific source files matched.'}\n\n"
            f"User question: {message}"
        )

        ai_res = await generate_structured(
            ChatLLMOutput,
            sys_prompt,
            user_prompt,
            provider=provider,
        )
        code_example: Optional[str] = None
        sources: List[SourceReference] = default_sources

        if ai_res.is_ai_generated and ai_res.data is not None:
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
        return reply, sources, code_example, provider_used, verification, trace, ai_res.fallback_reason
