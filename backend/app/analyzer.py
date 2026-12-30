from __future__ import annotations

import ast
import hashlib
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from app.schemas.models import (
    ArchitectureEdge,
    ArchitectureNode,
    ArchitectureSummary,
    BugFinding,
    ContributionIdea,
    RepoMetadata,
    RoadmapStep,
    TreeNode,
)


_CODE_EXTENSIONS = {
    ".py", ".pyi", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".kts", ".scala", ".swift", ".dart",
    ".rb", ".php", ".cs", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hxx", ".hh",
    ".m", ".mm", ".ex", ".exs", ".lua", ".sh", ".bash", ".ps1", ".sql",
    ".vue", ".svelte", ".r", ".zig", ".hs", ".clj",
}

_EXT_TO_LANGUAGE_NAME = {
    ".py": "Python",
    ".pyi": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".scala": "Scala",
    ".go": "Go",
    ".rs": "Rust",
    ".c": "C",
    ".h": "C/C++ Header",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".hxx": "C++",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".dart": "Dart",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sql": "SQL",
    ".sh": "Shell",
    ".ps1": "PowerShell",
}

_ENTRY_CANDIDATES = {
    "main.py", "app.py", "server.py", "manage.py", "wsgi.py", "asgi.py",
    "index.ts", "index.tsx", "index.js", "index.jsx", "main.ts", "main.tsx",
    "app.ts", "app.tsx", "server.ts", "server.js", "cli.py", "cmd/main.go",
    "main.go", "src/main.rs", "src/lib.rs", "program.cs", "application.java",
    "main.java", "main.c", "main.cpp", "src/main.c", "src/main.cpp",
}

_FRAMEWORK_HINTS = {
    "package.json": "Node.js / JS Ecosystem",
    "pnpm-workspace.yaml": "pnpm Monorepo",
    "lerna.json": "Lerna Monorepo",
    "turbo.json": "Turborepo",
    "nx.json": "Nx Monorepo",
    "next.config.js": "Next.js",
    "next.config.ts": "Next.js",
    "next.config.mjs": "Next.js",
    "nuxt.config.ts": "Nuxt",
    "nuxt.config.js": "Nuxt",
    "vite.config.ts": "Vite",
    "vite.config.js": "Vite",
    "vue.config.js": "Vue CLI",
    "svelte.config.js": "Svelte",
    "angular.json": "Angular",
    "astro.config.mjs": "Astro",
    "tsconfig.json": "TypeScript",
    "tailwind.config.js": "Tailwind CSS",
    "tailwind.config.ts": "Tailwind CSS",
    "pyproject.toml": "Python (pyproject)",
    "requirements.txt": "Python",
    "pipfile": "Pipenv",
    "poetry.lock": "Poetry",
    "uv.lock": "uv",
    "cargo.toml": "Rust / Cargo",
    "go.mod": "Go Modules",
    "pom.xml": "Java / Maven",
    "build.gradle": "Java / Gradle",
    "build.gradle.kts": "Kotlin / Gradle",
    "settings.gradle": "Gradle",
    "settings.gradle.kts": "Gradle",
    "cmakelists.txt": "C/C++ / CMake",
    "makefile": "Make",
    "meson.build": "Meson",
    "vcpkg.json": "vcpkg (C/C++)",
    "conanfile.txt": "Conan (C/C++)",
    "gemfile": "Ruby / Bundler",
    "composer.json": "PHP / Composer",
    "mix.exs": "Elixir / Mix",
    "pubspec.yaml": "Dart / Flutter",
    "package.swift": "Swift Package Manager",
    "dockerfile": "Docker",
    "docker-compose.yml": "Docker Compose",
    "docker-compose.yaml": "Docker Compose",
    "prisma/schema.prisma": "Prisma ORM",
    "supabase/config.toml": "Supabase",
    "vercel.json": "Vercel",
    "render.yaml": "Render",
    ".github/workflows": "GitHub Actions CI",
}


def compute_repo_stats(tree: List[TreeNode], metadata: RepoMetadata) -> Dict[str, Any]:
    files = [n for n in tree if n.type == "blob"]
    dirs = [n for n in tree if n.type == "tree"]
    ext_counts = Counter((n.extension or "other").lower() for n in files)
    code_files = [n for n in files if (n.extension or "").lower() in _CODE_EXTENSIONS]
    test_files = [
        n for n in files
        if any(tok in n.path.lower() for tok in ("/test", "tests/", "_test.", ".test.", ".spec."))
    ]
    doc_files = [
        n for n in files
        if (n.extension or "").lower() in {".md", ".mdx", ".rst"} or n.path.lower().startswith("docs/")
    ]
    total_bytes = sum(int(n.size or 0) for n in files)

    lang_total = sum(metadata.languages.values())
    if lang_total > 0:
        language_breakdown = [
            {"language": lang, "bytes": count, "percent": round((count / lang_total) * 100, 1)}
            for lang, count in sorted(metadata.languages.items(), key=lambda x: x[1], reverse=True)[:8]
        ]
    else:
        # Fallback: infer language breakdown from actual file extensions/sizes in tree
        inferred_bytes: Counter = Counter()
        for f in files:
            ext = (f.extension or "").lower()
            lang_name = _EXT_TO_LANGUAGE_NAME.get(ext)
            if lang_name:
                inferred_bytes[lang_name] += max(1, int(f.size or 1))
        inferred_total = sum(inferred_bytes.values()) or 1
        language_breakdown = [
            {"language": lang, "bytes": count, "percent": round((count / inferred_total) * 100, 1)}
            for lang, count in inferred_bytes.most_common(8)
        ]

    return {
        "total_files": len(files),
        "total_directories": len(dirs),
        "code_files": len(code_files),
        "test_files": len(test_files),
        "doc_files": len(doc_files),
        "total_bytes": total_bytes,
        "top_extensions": [
            {"extension": ext, "count": cnt}
            for ext, cnt in ext_counts.most_common(8)
        ],
        "language_breakdown": language_breakdown,
    }


def _classify_top_dir(name: str, files: List[str]) -> Tuple[str, str]:
    lower = name.lower()
    if lower in {"frontend", "web", "client", "ui", "app", "pages", "components", "public", "styles"}:
        return "frontend", "User interface, views, and client-side state"
    if lower in {"backend", "server", "api", "services", "core", "internal", "cmd", "pkg", "src", "lib"}:
        return "backend", "Core application logic, APIs, and domain services"
    if lower in {"agents", "ai", "llm", "prompts", "pipeline"}:
        return "agents", "AI orchestration, agents, models, and inference workflows"
    if lower in {"models", "weights", "checkpoints"}:
        if any(f.endswith((".py", ".ts", ".js", ".go", ".rs", ".java")) for f in files):
            return "data", "Data schemas, domain models, and serialized model definitions"
        return "data", "Model weights, artifacts, and binary/config assets"
    if lower in {"ml"}:
        return "agents", "Machine learning modules and inference pipelines"
    if lower in {"db", "database", "data", "migrations", "prisma", "sql", "schema", "schemas", "storage"}:
        return "data", "Schemas, persistence layer, and data fixtures"
    if lower in {"test", "tests", "__tests__", "spec", "specs", "e2e", "benchmarks"}:
        return "tests", "Automated tests, specs, and verification suites"
    if lower in {"docs", "doc", "documentation", "guides", "examples", "demo"}:
        return "docs", "Documentation, guides, and usage examples"
    if lower in {".github", "scripts", "infra", "deploy", "docker", "k8s", "terraform", "config", ".vscode"}:
        return "config", "CI/CD, deployment manifests, tooling, and scripts"
    if any(f.endswith((".tsx", ".jsx", ".css", ".vue", ".svelte")) for f in files):
        return "frontend", "UI components and client modules"
    if any(f.endswith((".py", ".go", ".rs", ".java")) for f in files):
        return "backend", "Server-side or library implementation modules"
    return "other", "Supporting repository modules and assets"


def build_architecture_summary(tree: List[TreeNode], metadata: RepoMetadata) -> ArchitectureSummary:
    files = [n.path for n in tree if n.type == "blob"]
    if not files:
        return ArchitectureSummary(
            pattern="Empty Repository",
            summary=f"{metadata.full_name} appears to be empty (no files were returned on branch '{metadata.default_branch}').",
            entry_points=[],
            key_directories=[],
            frameworks=[],
            nodes=[],
            edges=[],
        )

    lower_files = {p.lower(): p for p in files}

    entry_points = [
        p for p in files
        if p.lower() in _ENTRY_CANDIDATES or p.lower().rsplit("/", 1)[-1] in {"main.py", "app.py", "index.ts", "index.tsx", "main.go", "main.rs", "main.java", "main.c", "main.cpp"}
    ][:8]

    frameworks: List[str] = []
    for hint, label in _FRAMEWORK_HINTS.items():
        if hint in lower_files or any(p.startswith(hint + "/") or p.endswith("/" + hint) for p in lower_files):
            if label not in frameworks:
                frameworks.append(label)
    if any(p.endswith(".csproj") or p.endswith(".sln") for p in lower_files) and ".NET / C#" not in frameworks:
        frameworks.append(".NET / C#")

    top_groups: Dict[str, List[str]] = {}
    root_files: List[str] = []
    for path in files:
        if "/" in path:
            top = path.split("/", 1)[0]
            top_groups.setdefault(top, []).append(path)
        else:
            root_files.append(path)

    nodes: List[ArchitectureNode] = []
    if root_files:
        nodes.append(
            ArchitectureNode(
                id="root-entry",
                label="Root & Config",
                layer="entry",
                description="Top-level manifests, documentation, and entry configuration",
                file_count=len(root_files),
                sample_files=root_files[:5],
            )
        )

    for top_dir, group_files in sorted(top_groups.items(), key=lambda x: len(x[1]), reverse=True)[:8]:
        layer, desc = _classify_top_dir(top_dir, group_files)
        nodes.append(
            ArchitectureNode(
                id=f"dir-{top_dir}",
                label=top_dir,
                layer=layer,  # type: ignore[arg-type]
                description=desc,
                file_count=len(group_files),
                sample_files=group_files[:5],
            )
        )

    edges: List[ArchitectureEdge] = []
    by_layer: Dict[str, List[ArchitectureNode]] = {}
    for node in nodes:
        by_layer.setdefault(node.layer, []).append(node)

    def _connect(src_layer: str, dst_layer: str, label: str) -> None:
        for s in by_layer.get(src_layer, [])[:1]:
            for d in by_layer.get(dst_layer, [])[:1]:
                if s.id != d.id:
                    edges.append(ArchitectureEdge(source=s.id, target=d.id, label=label))

    _connect("frontend", "backend", "API calls")
    _connect("entry", "backend", "initializes")
    _connect("entry", "frontend", "configures")
    _connect("backend", "agents", "orchestrates")
    _connect("backend", "data", "persists")
    _connect("agents", "data", "reads/writes state")
    _connect("tests", "backend", "verifies")
    _connect("tests", "frontend", "tests UI")
    _connect("config", "entry", "builds & deploys")

    if not edges and len(nodes) > 1:
        for i in range(min(len(nodes) - 1, 4)):
            edges.append(ArchitectureEdge(source=nodes[0].id, target=nodes[i + 1].id, label="contains"))

    # Infer high-level pattern honestly
    has_fe = "frontend" in by_layer
    has_be = "backend" in by_layer
    has_agents = "agents" in by_layer
    is_monorepo = any(d.lower() in {"packages", "apps", "services", "modules", "workspaces"} for d in top_groups) or any(
        fw.endswith("Monorepo") for fw in frameworks
    )
    if is_monorepo:
        pattern = "Monorepo / Multi-Package Architecture"
    elif has_fe and has_be and has_agents:
        pattern = "Full-Stack Multi-Agent Architecture"
    elif has_fe and has_be:
        pattern = "Client–Server Full-Stack Architecture"
    elif has_agents:
        pattern = "AI / Pipeline Modular Architecture"
    elif len(top_groups) >= 5:
        pattern = "Modular Multi-Package Codebase"
    elif any("src" == d.lower() for d in top_groups):
        pattern = "Standard Source-Layout Library / App"
    elif len(top_groups) == 0:
        pattern = "Flat Single-Directory Layout"
    else:
        pattern = "Compact Repository Layout"

    key_dirs = [d for d, _ in sorted(top_groups.items(), key=lambda x: len(x[1]), reverse=True)[:8]]
    summary = (
        f"{metadata.full_name} follows a {pattern.lower()} organized across "
        f"{len(top_groups)} top-level directories and {len(files)} files. "
        f"Primary language: {metadata.language or 'mixed'}."
    )

    return ArchitectureSummary(
        pattern=pattern,
        summary=summary,
        entry_points=entry_points,
        key_directories=key_dirs,
        frameworks=frameworks[:10],
        nodes=nodes,
        edges=edges,
    )


def extract_symbols(path: str, content: str) -> List[Dict[str, str]]:
    """Extract classes and functions using Python AST or lightweight regexes."""
    symbols: List[Dict[str, str]] = []
    lower = path.lower()

    if lower.endswith(".py"):
        try:
            tree = ast.parse(content)
            for node in ast.iter_child_nodes(tree):
                if isinstance(node, ast.ClassDef):
                    symbols.append({
                        "name": node.name,
                        "kind": "class",
                        "line": str(node.lineno),
                        "detail": (ast.get_docstring(node) or "").split("\n")[0][:120],
                    })
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    kind = "async function" if isinstance(node, ast.AsyncFunctionDef) else "function"
                    symbols.append({
                        "name": node.name,
                        "kind": kind,
                        "line": str(node.lineno),
                        "detail": (ast.get_docstring(node) or "").split("\n")[0][:120],
                    })
            return symbols[:40]
        except SyntaxError:
            pass

    patterns = [
        ("class", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_]\w*)", re.MULTILINE)),
        ("function", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)", re.MULTILINE)),
        ("function", re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?\([^)]*\)\s*(?::\s*[^=]+)?=>", re.MULTILINE)),
        ("function", re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(", re.MULTILINE)),
        ("function", re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)", re.MULTILINE)),
        ("class", re.compile(r"^\s*(?:pub\s+)?struct\s+([A-Za-z_]\w*)", re.MULTILINE)),
    ]
    seen = set()
    for kind, pattern in patterns:
        for match in pattern.finditer(content):
            name = match.group(1)
            if name in seen or name in {"if", "for", "while", "switch", "return"}:
                continue
            seen.add(name)
            line_no = content.count("\n", 0, match.start()) + 1
            symbols.append({"name": name, "kind": kind, "line": str(line_no), "detail": ""})
    return symbols[:40]


def extract_dependencies(path: str, content: str) -> List[str]:
    """Extract imported modules/packages from source code."""
    deps: List[str] = []
    seen = set()

    def _add(item: str) -> None:
        clean = item.strip().strip("'\"")
        if clean and clean not in seen and len(clean) < 120:
            seen.add(clean)
            deps.append(clean)

    lower = path.lower()
    if lower.endswith(".py"):
        try:
            tree = ast.parse(content)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        _add(alias.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = ("." * node.level) + (node.module or "")
                    if mod:
                        _add(mod)
            return deps[:30]
        except SyntaxError:
            pass

    for match in re.finditer(r"""(?:import|export)\s+(?:[^'"]+\s+from\s+)?['"]([^'"]+)['"]""", content):
        _add(match.group(1))
    for match in re.finditer(r"""require\(\s*['"]([^'"]+)['"]\s*\)""", content):
        _add(match.group(1))
    for match in re.finditer(r"""^\s*use\s+([A-Za-z0-9_:]+)""", content, re.MULTILINE):
        _add(match.group(1))

    return deps[:30]


def extract_symbol_excerpt(content: str, symbol: Optional[str]) -> str:
    if not symbol:
        return content[:12000]
    lines = content.splitlines()
    pattern = re.compile(rf"\b{re.escape(symbol)}\b")
    for idx, line in enumerate(lines):
        if re.search(rf"(def|class|function|const|func|fn|struct)\s+{re.escape(symbol)}\b", line) or (
            idx < len(lines) and pattern.search(line)
        ):
            start = max(0, idx - 2)
            end = min(len(lines), idx + 80)
            return "\n".join(lines[start:end])
    return content[:12000]


def _finding_id(file_path: str, line_start: int, category: str) -> str:
    digest = hashlib.sha1(f"{file_path}:{line_start}:{category}".encode()).hexdigest()[:10]
    return f"F-{digest}"


def run_static_bug_checks(file_path: str, content: str) -> List[BugFinding]:
    """Deterministic static analysis producing verified_static and heuristic_suggestion findings."""
    findings: List[BugFinding] = []
    lines = content.splitlines()
    lower = file_path.lower()

    # 1. Python AST checks (verified_static)
    if lower.endswith(".py"):
        try:
            tree = ast.parse(content)
            for node in ast.walk(tree):
                # Bare except
                if isinstance(node, ast.ExceptHandler) and node.type is None:
                    line = node.lineno
                    findings.append(
                        BugFinding(
                            id=_finding_id(file_path, line, "bare-except"),
                            severity="medium",
                            category="Error Handling",
                            title="Bare `except:` clause catches system exits",
                            file_path=file_path,
                            line_start=line,
                            snippet=lines[line - 1].strip() if 0 < line <= len(lines) else None,
                            explanation="A bare `except:` catches `KeyboardInterrupt` and `SystemExit`, hiding fatal errors and complicating debugging.",
                            suggestion="Catch a specific exception type (e.g., `except ValueError:`) or `except Exception as exc:` and log context.",
                            verification_status="verified_static",
                            agent="BugDetectionAgent",
                        )
                    )
                # Mutable default argument
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in node.args.defaults + node.args.kw_defaults:
                        if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                            line = node.lineno
                            findings.append(
                                BugFinding(
                                    id=_finding_id(file_path, line, "mutable-default"),
                                    severity="medium",
                                    category="State Bug",
                                    title=f"Mutable default argument in `{node.name}`",
                                    file_path=file_path,
                                    line_start=line,
                                    snippet=lines[line - 1].strip() if 0 < line <= len(lines) else None,
                                    explanation="Default mutable objects (`[]`, `{}`, `set()`) are shared across all calls to the function, causing subtle state leakage.",
                                    suggestion="Use `None` as the default value and initialize a fresh list/dict/set inside the function body.",
                                    verification_status="verified_static",
                                    agent="BugDetectionAgent",
                                )
                            )
                            break
                # Dangerous eval/exec
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                    line = node.lineno
                    findings.append(
                        BugFinding(
                            id=_finding_id(file_path, line, f"py-{node.func.id}"),
                            severity="high",
                            category="Security",
                            title=f"Dynamic code execution via `{node.func.id}()`",
                            file_path=file_path,
                            line_start=line,
                            snippet=lines[line - 1].strip() if 0 < line <= len(lines) else None,
                            explanation=f"Calling `{node.func.id}()` on untrusted input allows arbitrary code execution.",
                            suggestion="Replace with safe parsing (e.g., `ast.literal_eval`, JSON parsing, or explicit dispatch tables).",
                            verification_status="verified_static",
                            agent="BugDetectionAgent",
                        )
                    )
                # subprocess shell=True
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            line = node.lineno
                            findings.append(
                                BugFinding(
                                    id=_finding_id(file_path, line, "shell-true"),
                                    severity="high",
                                    category="Security",
                                    title="Subprocess invoked with `shell=True`",
                                    file_path=file_path,
                                    line_start=line,
                                    snippet=lines[line - 1].strip() if 0 < line <= len(lines) else None,
                                    explanation="Using `shell=True` risks command injection when arguments originate from external input.",
                                    suggestion="Pass an argument list with `shell=False` (the default) and validate inputs.",
                                    verification_status="verified_static",
                                    agent="BugDetectionAgent",
                                )
                            )
        except SyntaxError as syn:
            findings.append(
                BugFinding(
                    id=_finding_id(file_path, syn.lineno or 1, "syntax-error"),
                    severity="high",
                    category="Syntax",
                    title="Python syntax error detected",
                    file_path=file_path,
                    line_start=syn.lineno or 1,
                    snippet=syn.text.strip() if syn.text else None,
                    explanation=f"AST parser failed: {syn.msg}.",
                    suggestion="Fix the syntax error before running or deploying this module.",
                    verification_status="verified_static",
                    agent="BugDetectionAgent",
                )
            )

    # 2. Cross-language line-level static patterns
    pattern_rules = [
        (
            re.compile(r"""dangerouslySetInnerHTML"""),
            "high",
            "Security",
            "Use of `dangerouslySetInnerHTML`",
            "Injecting raw HTML can introduce cross-site scripting (XSS) vulnerabilities if content is not sanitized.",
            "Sanitize HTML with a proven library (such as DOMPurify) or render declarative React elements.",
            "verified_static",
        ),
        (
            re.compile(r"""\beval\s*\("""),
            "high",
            "Security",
            "Dynamic `eval()` call detected",
            "Evaluating dynamic strings can execute arbitrary code and harm performance.",
            "Use structured parsing or safe lookup maps instead of `eval()`.",
            "verified_static",
        ),
        (
            re.compile(r"""(api[_-]?key|secret|password|token)\s*[:=]\s*['"][A-Za-z0-9_\-]{16,}['"]""", re.IGNORECASE),
            "high",
            "Secrets",
            "Potential hardcoded secret or token",
            "Literal credentials in source code can be leaked via version control or client bundles.",
            "Move secrets into environment variables and rotate any exposed credentials.",
            "heuristic_suggestion",
        ),
        (
            re.compile(r"""catch\s*\([^)]*\)\s*\{\s*\}"""),
            "medium",
            "Error Handling",
            "Empty catch block swallows errors silently",
            "Ignoring caught exceptions makes failures difficult to observe and debug.",
            "Log the error with context, rethrow, or explicitly comment why ignoring it is safe.",
            "verified_static",
        ),
        (
            re.compile(r"""\b(TODO|FIXME|HACK|XXX)\b"""),
            "info",
            "Maintainability",
            "Unresolved developer marker comment",
            "Pending TODO/FIXME/HACK markers indicate unfinished work or known technical debt.",
            "Track important items as GitHub issues with clear acceptance criteria.",
            "verified_static",
        ),
    ]

    for idx, line in enumerate(lines, start=1):
        for regex, sev, cat, title, expl, sugg, status in pattern_rules:
            if regex.search(line):
                # Avoid duplicate eval reporting on python files
                if lower.endswith(".py") and "eval()" in title:
                    continue
                if "secret" in cat.lower() and any(w in line.lower() for w in ("example", "placeholder", "your_", "test", "dummy")):
                    continue
                findings.append(
                    BugFinding(
                        id=_finding_id(file_path, idx, f"{cat}-{title[:12]}"),
                        severity=sev,  # type: ignore[arg-type]
                        category=cat,
                        title=title,
                        file_path=file_path,
                        line_start=idx,
                        snippet=line.strip()[:160],
                        explanation=expl,
                        suggestion=sugg,
                        verification_status=status,  # type: ignore[arg-type]
                        agent="BugDetectionAgent",
                    )
                )

    # 3. Code quality heuristic: very large file
    if len(lines) > 500:
        findings.append(
            BugFinding(
                id=_finding_id(file_path, 1, "large-file"),
                severity="low",
                category="Maintainability",
                title=f"Large source file ({len(lines)} lines)",
                file_path=file_path,
                line_start=1,
                line_end=len(lines),
                snippet=None,
                explanation="Files exceeding 500 lines often mix multiple responsibilities, increasing cognitive load and merge conflicts.",
                suggestion="Consider splitting cohesive responsibilities into smaller modules with focused unit tests.",
                verification_status="heuristic_suggestion",
                agent="BugDetectionAgent",
            )
        )

    # Deduplicate by id, cap per file so report remains readable
    unique: Dict[str, BugFinding] = {}
    for f in findings:
        unique.setdefault(f.id, f)
    severity_order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    return sorted(unique.values(), key=lambda x: (severity_order.get(x.severity, 9), x.line_start))[:25]


def generate_local_contributions(
    metadata: RepoMetadata,
    tree: List[TreeNode],
    stats: Dict[str, Any],
) -> Tuple[List[ContributionIdea], List[RoadmapStep]]:
    """Deterministic contribution ideas grounded in actual repository structure."""
    paths = [n.path for n in tree if n.type == "blob"]
    lower_paths = [p.lower() for p in paths]
    ideas: List[ContributionIdea] = []

    if stats.get("test_files", 0) == 0:
        ideas.append(
            ContributionIdea(
                title="Add initial automated test suite",
                category="Testing",
                difficulty="beginner",
                impact="high",
                rationale=f"No dedicated test files were detected across {stats.get('total_files', 0)} files in {metadata.full_name}.",
                target_files=paths[:3],
                verification_status="heuristic_suggestion",
            )
        )
    elif stats.get("test_files", 0) < max(2, stats.get("code_files", 0) // 10):
        ideas.append(
            ContributionIdea(
                title="Expand unit test coverage for core modules",
                category="Testing",
                difficulty="intermediate",
                impact="high",
                rationale=f"Only {stats.get('test_files', 0)} test files were detected relative to {stats.get('code_files', 0)} source files.",
                target_files=[p for p in paths if "test" in p.lower()][:4],
                verification_status="heuristic_suggestion",
            )
        )

    if not any("contributing.md" in p for p in lower_paths):
        ideas.append(
            ContributionIdea(
                title="Create CONTRIBUTING.md onboarding guide",
                category="Documentation",
                difficulty="beginner",
                impact="medium",
                rationale="Adding a clear setup, branching, and PR checklist lowers the barrier for first-time contributors.",
                target_files=["README.md"],
                verification_status="heuristic_suggestion",
            )
        )

    if not any(p.startswith(".github/workflows/") for p in lower_paths):
        ideas.append(
            ContributionIdea(
                title="Add GitHub Actions CI workflow",
                category="DevEx / CI",
                difficulty="intermediate",
                impact="high",
                rationale="No `.github/workflows` pipeline was found; automated lint/test checks prevent regressions.",
                target_files=[".github/workflows/ci.yml"],
                verification_status="heuristic_suggestion",
            )
        )

    if not any("security.md" in p for p in lower_paths):
        ideas.append(
            ContributionIdea(
                title="Document security reporting policy (SECURITY.md)",
                category="Documentation",
                difficulty="beginner",
                impact="low",
                rationale="A security policy tells researchers how to responsibly disclose vulnerabilities.",
                target_files=["SECURITY.md"],
                verification_status="heuristic_suggestion",
            )
        )

    ideas.append(
        ContributionIdea(
            title="Improve inline docstrings and type annotations",
            category="Code Quality",
            difficulty="beginner",
            impact="medium",
            rationale=f"Adding typed signatures and docstrings across key {metadata.language or 'source'} modules improves IDE navigation and onboarding.",
            target_files=[p for p in paths if any(p.endswith(e) for e in _CODE_EXTENSIONS)][:4],
            verification_status="heuristic_suggestion",
        )
    )

    roadmap = [
        RoadmapStep(
            step=1,
            title="Set up and run locally",
            description=f"Fork and clone {metadata.full_name}, read README.md, and verify you can build or execute the entry points.",
            estimated_effort="30–60 min",
            action_items=[
                f"Fork {metadata.url}",
                "Install dependencies and confirm tests/build pass",
                "Use RepoMind File Explorer to inspect the main directories",
            ],
        ),
        RoadmapStep(
            step=2,
            title="Claim a small, focused change",
            description="Start with a `good first issue`, documentation improvement, or missing unit test to learn repo conventions.",
            estimated_effort="1–3 hours",
            action_items=[
                "Comment on the GitHub issue to confirm nobody else is working on it",
                "Run RepoMind AI Explainer on the affected file(s)",
                "Write a minimal change following existing style conventions",
            ],
        ),
        RoadmapStep(
            step=3,
            title="Verify quality and open a PR",
            description="Run static checks and tests, then submit a concise pull request linking the issue.",
            estimated_effort="30–45 min",
            action_items=[
                "Run RepoMind Bug Detection on modified source files",
                "Include before/after notes or test output in the PR description",
                "Respond constructively to maintainer review feedback",
            ],
        ),
    ]
    return ideas, roadmap


def select_relevant_files(query: str, tree: List[TreeNode], focus_files: List[str], limit: int = 5) -> List[str]:
    """Keyword-score repository files to ground chat responses in real source code."""
    tokens = {
        t.lower() for t in re.findall(r"[A-Za-z0-9_]{3,}", query)
        if t.lower() not in {"the", "and", "for", "with", "that", "this", "what", "how", "does", "file", "code", "repo", "where", "can", "you", "about", "explain"}
    }
    blob_paths = [n.path for n in tree if n.type == "blob"]
    blob_set = set(blob_paths)

    selected: List[str] = []
    for fp in focus_files:
        if fp in blob_set and fp not in selected:
            selected.append(fp)

    scored: List[Tuple[int, str]] = []
    for path in blob_paths:
        if path in selected:
            continue
        lower = path.lower()
        name = lower.rsplit("/", 1)[-1]
        score = 0
        for tok in tokens:
            if tok in name:
                score += 5
            elif tok in lower:
                score += 2
        if name == "readme.md":
            score += 1
        if name in {"package.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml"}:
            score += 1
        if any(lower.endswith(ext) for ext in _CODE_EXTENSIONS):
            score += 1
        if any(skip in lower for skip in ("node_modules/", "dist/", "build/", ".lock", "package-lock.json")):
            score -= 10
        if score > 1:
            scored.append((score, path))

    scored.sort(key=lambda x: (-x[0], len(x[1])))
    for _, path in scored:
        if len(selected) >= limit:
            break
        selected.append(path)

    if not selected:
        for fallback in ("README.md", "README", "package.json", "pyproject.toml", "main.py"):
            for path in blob_paths:
                if path.lower().endswith(fallback.lower()) and path not in selected:
                    selected.append(path)
                    break
    if not selected:
        selected.extend(blob_paths[:limit])
    return selected[:limit]
