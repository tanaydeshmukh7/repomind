from __future__ import annotations

import base64
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.schemas.models import FileContentResponse, GitHubIssue, RepoMetadata, TreeNode


class GitHubError(Exception):
    """Structured error raised for GitHub API failures or invalid URLs."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_BEGINNER_LABELS = {
    "good first issue",
    "good-first-issue",
    "beginner",
    "beginner-friendly",
    "easy",
    "help wanted",
    "starter",
    "first-timers-only",
    "up-for-grabs",
    "documentation",
    "docs",
}
_ADVANCED_LABELS = {
    "breaking change",
    "breaking",
    "security",
    "performance",
    "architecture",
    "compiler",
    "core",
    "rfc",
    "critical",
    "complex",
}

_EXT_LANG_MAP = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".md": "markdown",
    ".mdx": "markdown",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".c": "c",
    ".h": "c",
    ".hpp": "cpp",
    ".css": "css",
    ".scss": "scss",
    ".html": "html",
    ".sql": "sql",
    ".sh": "bash",
    ".bash": "bash",
    ".dockerfile": "dockerfile",
    ".xml": "xml",
    ".svg": "xml",
}


def detect_language(path: str) -> str:
    lower = path.lower()
    if lower.endswith("dockerfile"):
        return "dockerfile"
    if lower.endswith("makefile"):
        return "makefile"
    dot = lower.rfind(".")
    if dot != -1:
        ext = lower[dot:]
        if ext in _EXT_LANG_MAP:
            return _EXT_LANG_MAP[ext]
    return "text"


def parse_github_url(raw: str) -> Tuple[str, str]:
    """Validate and parse a public GitHub URL or owner/repo string."""
    value = raw.strip()
    if not value:
        raise GitHubError("Please enter a GitHub repository URL.", 400)

    # Support shorthand "owner/repo"
    if "://" not in value and not value.startswith("github.com") and not value.startswith("www.github.com"):
        parts = [p for p in value.strip("/").split("/") if p]
        if len(parts) == 2:
            owner, repo = parts[0], parts[1].removesuffix(".git")
            if (
                owner not in {".", ".."}
                and repo not in {".", ".."}
                and _REPO_NAME_RE.match(owner)
                and _REPO_NAME_RE.match(repo)
            ):
                return owner, repo
        raise GitHubError(
            "Invalid repository format. Use a public GitHub URL like https://github.com/owner/repo",
            400,
        )

    if not value.startswith(("http://", "https://")):
        value = f"https://{value}"

    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        raise GitHubError("Only public github.com repository URLs are supported.", 400)

    segments = [s for s in parsed.path.split("/") if s]
    if len(segments) < 2:
        raise GitHubError(
            "Repository URL must include both owner and repository name (e.g. https://github.com/owner/repo).",
            400,
        )

    owner = segments[0]
    repo = segments[1].removesuffix(".git")
    if owner in {".", ".."} or repo in {".", ".."}:
        raise GitHubError("Repository owner or name cannot be '.' or '..'.", 400)
    if not _REPO_NAME_RE.match(owner) or not _REPO_NAME_RE.match(repo):
        raise GitHubError("Repository owner or name contains invalid characters.", 400)
    if owner in {"settings", "explore", "topics", "marketplace", "orgs", "features", "search"}:
        raise GitHubError("That GitHub URL does not point to a repository.", 400)

    return owner, repo


def canonical_repo_key(owner: str, repo: str) -> str:
    return f"{owner.lower()}/{repo.lower()}"


class _TTLCache:
    def __init__(self, ttl_seconds: int = 300):
        self.ttl = ttl_seconds
        self._store: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str) -> Optional[Any]:
        entry = self._store.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if time.time() > expires_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        self._store[key] = (time.time() + (ttl if ttl is not None else self.ttl), value)

    def clear_prefix(self, prefix: str) -> None:
        for k in list(self._store.keys()):
            if k.startswith(prefix):
                self._store.pop(k, None)


_cache = _TTLCache(ttl_seconds=300)


class GitHubClient:
    """Async GitHub REST API client with caching and clear error reporting."""

    def __init__(self) -> None:
        self.settings = get_settings()

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "RepoMind/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = self.settings.github_token.strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _request(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.settings.github_api_base.rstrip('/')}{path}"
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                resp = await client.get(url, headers=self._headers(), params=params)
        except httpx.TimeoutException as exc:
            raise GitHubError("GitHub API request timed out. Please try again.", 504) from exc
        except httpx.RequestError as exc:
            raise GitHubError(f"Could not reach GitHub API: {exc}", 502) from exc

        if resp.status_code == 404:
            raise GitHubError("Repository or file not found on GitHub (it may be private or renamed).", 404)
        if resp.status_code == 403:
            remaining = resp.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                reset = resp.headers.get("x-ratelimit-reset")
                hint = ""
                if reset and reset.isdigit():
                    wait_mins = max(1, int((int(reset) - time.time()) / 60))
                    hint = f" Limit resets in ~{wait_mins} min."
                raise GitHubError(
                    f"GitHub API rate limit exceeded.{hint} Add GITHUB_TOKEN in backend/.env to increase to 5,000 req/hr.",
                    429,
                )
            raise GitHubError("GitHub API denied access to this resource.", 403)
        if resp.status_code == 401:
            raise GitHubError("Configured GITHUB_TOKEN is invalid or expired.", 401)
        if resp.status_code >= 400:
            raise GitHubError(f"GitHub API returned status {resp.status_code}.", resp.status_code)

        return resp.json()

    async def fetch_metadata(self, owner: str, repo: str, force_refresh: bool = False) -> RepoMetadata:
        key = f"meta:{canonical_repo_key(owner, repo)}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached:
                return cached

        data = await self._request(f"/repos/{owner}/{repo}")
        languages: Dict[str, int] = {}
        try:
            languages = await self._request(f"/repos/{owner}/{repo}/languages")
        except GitHubError:
            languages = {}

        license_info = data.get("license") or {}
        owner_info = data.get("owner") or {}

        meta = RepoMetadata(
            repo_key=canonical_repo_key(owner, repo),
            owner=owner_info.get("login", owner),
            name=data.get("name", repo),
            full_name=data.get("full_name", f"{owner}/{repo}"),
            url=data.get("html_url", f"https://github.com/{owner}/{repo}"),
            description=data.get("description"),
            stars=int(data.get("stargazers_count") or 0),
            forks=int(data.get("forks_count") or 0),
            open_issues_count=int(data.get("open_issues_count") or 0),
            watchers=int(data.get("subscribers_count") or data.get("watchers_count") or 0),
            language=data.get("language"),
            languages=languages if isinstance(languages, dict) else {},
            default_branch=data.get("default_branch", "main"),
            license=license_info.get("spdx_id") or license_info.get("name"),
            topics=list(data.get("topics") or []),
            updated_at=data.get("updated_at"),
            pushed_at=data.get("pushed_at"),
            created_at=data.get("created_at"),
            size_kb=int(data.get("size") or 0),
            avatar_url=owner_info.get("avatar_url"),
            homepage=data.get("homepage") or None,
            is_fork=bool(data.get("fork")),
        )
        _cache.set(key, meta)
        return meta

    async def fetch_readme(self, owner: str, repo: str, force_refresh: bool = False) -> str:
        key = f"readme:{canonical_repo_key(owner, repo)}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached is not None:
                return cached

        try:
            data = await self._request(f"/repos/{owner}/{repo}/readme")
            encoded = data.get("content", "")
            encoding = data.get("encoding", "")
            if encoding == "base64" and encoded:
                text = base64.b64decode(encoded).decode("utf-8", errors="replace")
            else:
                text = ""
        except GitHubError as exc:
            if exc.status_code == 404:
                text = ""
            else:
                raise

        _cache.set(key, text)
        return text

    async def fetch_tree(
        self, owner: str, repo: str, branch: str, force_refresh: bool = False
    ) -> Tuple[List[TreeNode], bool]:
        key = f"tree:{canonical_repo_key(owner, repo)}:{branch}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached is not None:
                return cached

        data = await self._request(
            f"/repos/{owner}/{repo}/git/trees/{branch}",
            params={"recursive": "1"},
        )
        raw_tree = data.get("tree") or []
        truncated = bool(data.get("truncated"))

        nodes: List[TreeNode] = []
        max_items = 2500
        for item in raw_tree[:max_items]:
            path = item.get("path", "")
            item_type = item.get("type")
            if item_type not in ("blob", "tree") or not path:
                continue
            name = path.rsplit("/", 1)[-1]
            ext = None
            if item_type == "blob" and "." in name:
                ext = "." + name.rsplit(".", 1)[-1].lower()
            nodes.append(
                TreeNode(
                    path=path,
                    name=name,
                    type=item_type,
                    size=item.get("size"),
                    sha=item.get("sha"),
                    extension=ext,
                )
            )
        if len(raw_tree) > max_items:
            truncated = True

        result = (nodes, truncated)
        _cache.set(key, result)
        return result

    async def fetch_file(
        self, owner: str, repo: str, path: str, ref: Optional[str] = None
    ) -> FileContentResponse:
        clean_path = path.lstrip("/").replace("\\", "/")
        if ".." in clean_path.split("/"):
            raise GitHubError("Invalid file path.", 400)

        key = f"file:{canonical_repo_key(owner, repo)}:{ref or 'default'}:{clean_path}"
        cached = _cache.get(key)
        if cached:
            return cached

        params = {"ref": ref} if ref else None
        data = await self._request(f"/repos/{owner}/{repo}/contents/{clean_path}", params=params)
        if isinstance(data, list):
            raise GitHubError("The selected path is a directory, not a file.", 400)

        encoding = data.get("encoding", "")
        raw_content = data.get("content", "")
        size = int(data.get("size") or 0)
        truncated = False

        if encoding == "base64" and raw_content:
            decoded = base64.b64decode(raw_content)
            # Check for binary bytes
            if b"\x00" in decoded[:2048]:
                content = "[Binary file cannot be displayed as source text]"
                truncated = True
            else:
                content = decoded.decode("utf-8", errors="replace")
        elif data.get("download_url") and size > 0 and size <= 1_000_000:
            dl_url = str(data["download_url"])
            dl_host = (urlparse(dl_url).hostname or "").lower()
            dl_headers = self._headers() if dl_host in {"raw.githubusercontent.com", "api.github.com"} else {}
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
                r = await client.get(dl_url, headers=dl_headers)
                content = r.text if r.status_code == 200 else "[Unable to download large file]"
        else:
            content = "[File is empty or too large to display inline]"
            truncated = size > 1_000_000

        max_chars = 120_000
        if len(content) > max_chars:
            content = content[:max_chars] + "\n\n... [truncated for display] ..."
            truncated = True

        lang = detect_language(clean_path)
        from app.analyzer import extract_symbols

        symbols = extract_symbols(clean_path, content)
        resp = FileContentResponse(
            repo_key=canonical_repo_key(owner, repo),
            path=data.get("path", clean_path),
            name=data.get("name", clean_path.rsplit("/", 1)[-1]),
            sha=data.get("sha", ""),
            size=size,
            language=lang,
            content=content,
            html_url=data.get("html_url"),
            lines=len(content.splitlines()) if content else 0,
            functions=[s["name"] for s in symbols[:40]],
            truncated=truncated,
        )
        _cache.set(key, resp)
        return resp

    async def fetch_issues(
        self, owner: str, repo: str, limit: int = 30, force_refresh: bool = False
    ) -> List[GitHubIssue]:
        key = f"issues:{canonical_repo_key(owner, repo)}:{limit}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached is not None:
                return cached

        raw = await self._request(
            f"/repos/{owner}/{repo}/issues",
            params={"state": "open", "per_page": min(max(limit, 1), 60), "sort": "updated", "direction": "desc"},
        )
        issues: List[GitHubIssue] = []
        for item in raw:
            # Exclude pull requests returned by the /issues endpoint
            if "pull_request" in item:
                continue
            labels = [lbl.get("name", "") for lbl in (item.get("labels") or []) if lbl.get("name")]
            lower_labels = {l.lower() for l in labels}
            is_beginner = any(
                b in l for l in lower_labels for b in _BEGINNER_LABELS
            )
            is_advanced = any(
                a in l for l in lower_labels for a in _ADVANCED_LABELS
            )
            if is_beginner:
                difficulty = "good-first"
            elif is_advanced:
                difficulty = "advanced"
            else:
                difficulty = "moderate"

            body = (item.get("body") or "").strip().replace("\r\n", " ")
            preview = body[:240] + ("…" if len(body) > 240 else "")

            issues.append(
                GitHubIssue(
                    number=int(item.get("number", 0)),
                    title=item.get("title", "Untitled issue"),
                    state=item.get("state", "open"),
                    html_url=item.get("html_url", ""),
                    labels=labels,
                    comments=int(item.get("comments") or 0),
                    created_at=item.get("created_at"),
                    updated_at=item.get("updated_at"),
                    author=(item.get("user") or {}).get("login"),
                    body_preview=preview,
                    is_beginner_friendly=is_beginner,
                    difficulty=difficulty,
                )
            )
        _cache.set(key, issues, ttl=180)
        return issues

    def clear_repo_cache(self, repo_key: str) -> None:
        for prefix in (f"meta:{repo_key}", f"readme:{repo_key}", f"tree:{repo_key}", f"issues:{repo_key}"):
            _cache.clear_prefix(prefix)
