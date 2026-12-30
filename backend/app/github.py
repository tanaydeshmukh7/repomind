from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import base64
import binascii
import logging
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

import httpx

from app.config import get_settings
from app.schemas.models import FileContentResponse, GitHubIssue, RepoMetadata, TreeNode

logger = logging.getLogger("repomind.github")

_RETRYABLE_STATUS_CODES = {502, 503, 504}
_MAX_TREE_ITEMS = 2500
_MAX_FILE_CHARS = 120_000


class GitHubError(Exception):
    """Structured error raised for GitHub API failures or invalid URLs."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SSH_GITHUB_RE = re.compile(r"^git@github\.com:([^/]+)/([^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)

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
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".md": "markdown",
    ".mdx": "markdown",
    ".rst": "text",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".swift": "swift",
    ".dart": "dart",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".c": "c",
    ".h": "c",
    ".hpp": "cpp",
    ".hxx": "cpp",
    ".hh": "cpp",
    ".m": "objectivec",
    ".mm": "objectivec",
    ".ex": "elixir",
    ".exs": "elixir",
    ".lua": "lua",
    ".r": "r",
    ".zig": "zig",
    ".hs": "haskell",
    ".clj": "clojure",
    ".vue": "vue",
    ".svelte": "svelte",
    ".css": "css",
    ".scss": "scss",
    ".sass": "scss",
    ".less": "css",
    ".html": "html",
    ".htm": "html",
    ".sql": "sql",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".ps1": "powershell",
    ".dockerfile": "dockerfile",
    ".xml": "xml",
    ".gradle": "groovy",
    ".svg": "xml",
    ".cmake": "cmake",
    ".proto": "protobuf",
    ".graphql": "graphql",
    ".gql": "graphql",
}

_BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff",
    ".pdf", ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".lib",
    ".class", ".jar", ".war", ".pyc", ".pyo", ".pyd", ".wasm",
    ".mp3", ".mp4", ".wav", ".ogg", ".avi", ".mov", ".webm",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".pt", ".pth", ".onnx", ".safetensors", ".pkl", ".h5", ".parquet", ".db", ".sqlite",
}


def detect_language(path: str) -> str:
    lower = path.lower()
    name = lower.rsplit("/", 1)[-1]
    if name == "dockerfile" or name.startswith("dockerfile."):
        return "dockerfile"
    if name == "makefile" or name.endswith(".mk"):
        return "makefile"
    if name == "cmakelists.txt":
        return "cmake"
    dot = name.rfind(".")
    if dot != -1:
        ext = name[dot:]
        if ext in _EXT_LANG_MAP:
            return _EXT_LANG_MAP[ext]
    return "text"


def is_binary_path(path: str) -> bool:
    name = path.lower().rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return dot != -1 and name[dot:] in _BINARY_EXTENSIONS


def parse_github_url(raw: str) -> Tuple[str, str]:
    """Validate and parse a public GitHub URL, SSH URL, or owner/repo shorthand."""
    value = (raw or "").strip()
    if not value:
        raise GitHubError("Please enter a GitHub repository URL.", 400)

    # Support git@github.com:owner/repo.git
    ssh_match = _SSH_GITHUB_RE.match(value)
    if ssh_match:
        owner, repo = ssh_match.group(1), ssh_match.group(2).removesuffix(".git")
        return _validate_owner_repo(owner, repo)

    # Support shorthand "owner/repo"
    if "://" not in value and not value.lower().startswith(("github.com", "www.github.com")):
        clean_short = value.split("?", 1)[0].split("#", 1)[0].strip("/")
        parts = [p for p in clean_short.split("/") if p]
        if len(parts) == 2:
            owner, repo = parts[0], parts[1].removesuffix(".git")
            return _validate_owner_repo(owner, repo)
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
    return _validate_owner_repo(owner, repo)


def _validate_owner_repo(owner: str, repo: str) -> Tuple[str, str]:
    if owner in {".", ".."} or repo in {".", ".."}:
        raise GitHubError("Repository owner or name cannot be '.' or '..'.", 400)
    if not _REPO_NAME_RE.match(owner) or not _REPO_NAME_RE.match(repo):
        raise GitHubError("Repository owner or name contains invalid characters.", 400)
    if owner.lower() in {"settings", "explore", "topics", "marketplace", "orgs", "features", "search", "login", "signup"}:
        raise GitHubError("That GitHub URL does not point to a repository.", 400)
    return owner, repo


def canonical_repo_key(owner: str, repo: str) -> str:
    return f"{owner.lower()}/{repo.lower()}"


def _quote_segment(value: str) -> str:
    return quote(value, safe="")


def _quote_repo_path(path: str) -> str:
    return "/".join(quote(seg, safe="") for seg in path.split("/") if seg)


def _extract_next_link(link_header: str) -> Optional[str]:
    if not link_header:
        return None
    for part in link_header.split(","):
        section = part.strip()
        if 'rel="next"' in section:
            m = re.match(r"<([^>]+)>", section)
            if m:
                return m.group(1)
    return None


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
    """Async GitHub REST API client with retries, pagination, URL encoding, and clear errors."""

    def __init__(self, *, max_retries: int = 2, backoff_seconds: float = 0.4, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.settings = get_settings()
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = max(0.05, backoff_seconds)
        self.transport = transport

    def _headers(self, *, include_auth: bool = True) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "RepoMind/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if include_auth:
            token = get_settings().github_token.strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def _is_trusted_github_api_url(self, url: str) -> bool:
        target_host = (urlparse(url).hostname or "").lower()
        configured_host = (urlparse(get_settings().github_api_base).hostname or "api.github.com").lower()
        return target_host in {configured_host, "api.github.com"}

    @staticmethod
    def _scrub_token(text: str) -> str:
        token = get_settings().github_token.strip()
        if token and token in text:
            return text.replace(token, "[REDACTED]")
        return text

    def _rate_limit_message(self, resp: httpx.Response) -> str:
        reset = resp.headers.get("x-ratelimit-reset")
        retry_after = resp.headers.get("retry-after")
        hint = ""
        if retry_after and retry_after.isdigit():
            hint = f" Retry after ~{max(1, int(retry_after))}s."
        elif reset and reset.isdigit():
            wait_mins = max(1, int((int(reset) - time.time()) / 60))
            hint = f" Limit resets in ~{wait_mins} min."
        if get_settings().github_token.strip():
            return f"Authenticated GitHub API rate limit exceeded.{hint} Wait for reset or check token quota."
        return f"GitHub API rate limit exceeded.{hint} Add GITHUB_TOKEN in backend/.env to increase to 5,000 req/hr."

    async def _request_with_headers(
        self,
        path_or_url: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Any, httpx.Headers]:
        if path_or_url.startswith(("https://", "http://")):
            url = path_or_url
            req_params = None
        else:
            url = f"{get_settings().github_api_base.rstrip('/')}{path_or_url}"
            req_params = params

        include_auth = self._is_trusted_github_api_url(url)
        total_attempts = self.max_retries + 1
        last_err: Optional[GitHubError] = None

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False, transport=self.transport) as client:
            for attempt in range(1, total_attempts + 1):
                try:
                    resp = await client.get(url, headers=self._headers(include_auth=include_auth), params=req_params)
                    # Follow safe GitHub redirects manually without leaking Authorization to third-party hosts
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "")
                        if loc.startswith(("https://", "http://")):
                            redir_auth = include_auth and self._is_trusted_github_api_url(loc)
                            resp = await client.get(loc, headers=self._headers(include_auth=redir_auth))
                except httpx.TimeoutException as exc:
                    last_err = GitHubError("GitHub API request timed out. Please try again.", 504)
                    if attempt >= total_attempts:
                        raise last_err from exc
                    await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.05))
                    continue
                except httpx.RequestError as exc:
                    last_err = GitHubError(
                        self._scrub_token(f"Could not reach GitHub API: {type(exc).__name__}."),
                        502,
                    )
                    if attempt >= total_attempts:
                        raise last_err from exc
                    await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.05))
                    continue

                if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < total_attempts:
                    await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.05))
                    continue

                if resp.status_code == 404:
                    raise GitHubError("Repository or file not found on GitHub (it may be private, empty, or renamed).", 404)
                if resp.status_code == 409:
                    raise GitHubError("Git repository is empty.", 409)
                if resp.status_code == 410:
                    raise GitHubError("Requested GitHub resource is disabled or permanently unavailable.", 410)
                if resp.status_code == 422:
                    raise GitHubError("GitHub could not process this request (invalid branch, path, or query).", 422)
                if resp.status_code == 429:
                    raise GitHubError(self._rate_limit_message(resp), 429)
                if resp.status_code == 403:
                    remaining = resp.headers.get("x-ratelimit-remaining")
                    body_lower = (resp.text or "").lower()
                    if remaining == "0" or "rate limit" in body_lower or "secondary rate limit" in body_lower:
                        raise GitHubError(self._rate_limit_message(resp), 429)
                    raise GitHubError("GitHub API denied access to this resource (it may be private or restricted).", 403)
                if resp.status_code == 401:
                    if get_settings().github_token.strip():
                        raise GitHubError("Configured GITHUB_TOKEN is invalid or expired.", 401)
                    raise GitHubError("GitHub API returned 401 Unauthorized.", 401)
                if resp.status_code >= 400:
                    raise GitHubError(f"GitHub API returned status {resp.status_code}.", resp.status_code)

                try:
                    data = resp.json()
                except ValueError as exc:
                    raise GitHubError("GitHub API returned an invalid JSON response.", 502) from exc
                return data, resp.headers

        raise last_err or GitHubError("GitHub API request failed.", 502)

    async def fetch_rate_limit(self) -> Dict[str, Any]:
        """Query GitHub GET /rate_limit using configured auth headers and return real quota values."""
        token_configured = bool(get_settings().github_token.strip())
        data, headers = await self._request_with_headers("/rate_limit")
        resources = data.get("resources") if isinstance(data, dict) else {}
        core = resources.get("core") if isinstance(resources, dict) else {}
        if not isinstance(core, dict):
            core = data.get("rate") if isinstance(data, dict) and isinstance(data.get("rate"), dict) else {}

        def _as_int(val: Any) -> Optional[int]:
            if isinstance(val, bool):
                return None
            if isinstance(val, (int, float)):
                return int(val)
            if isinstance(val, str) and val.isdigit():
                return int(val)
            return None

        limit = _as_int(core.get("limit"))
        if limit is None:
            limit = _as_int(headers.get("x-ratelimit-limit"))
        remaining = _as_int(core.get("remaining"))
        if remaining is None:
            remaining = _as_int(headers.get("x-ratelimit-remaining"))
        used = _as_int(core.get("used"))
        if used is None:
            used = _as_int(headers.get("x-ratelimit-used"))
        reset_ts = _as_int(core.get("reset"))
        if reset_ts is None:
            reset_ts = _as_int(headers.get("x-ratelimit-reset"))

        reset_iso = (
            datetime.fromtimestamp(reset_ts, tz=timezone.utc).isoformat()
            if reset_ts is not None
            else None
        )
        # GitHub returns 60/hr unauthenticated and typically 5,000/hr authenticated
        authenticated = bool(token_configured and (limit is None or limit > 60))
        return {
            "token_configured": token_configured,
            "authenticated": authenticated,
            "limit": limit,
            "remaining": remaining,
            "used": used,
            "reset_timestamp": reset_ts,
            "reset_at": reset_iso,
            "header_limit": _as_int(headers.get("x-ratelimit-limit")),
            "header_remaining": _as_int(headers.get("x-ratelimit-remaining")),
            "header_reset": _as_int(headers.get("x-ratelimit-reset")),
            "api_version": headers.get("x-github-api-version") or "2022-11-28",
        }

    async def _request(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        data, _ = await self._request_with_headers(path, params=params)
        return data

    async def fetch_metadata(self, owner: str, repo: str, force_refresh: bool = False) -> RepoMetadata:
        key = f"meta:{canonical_repo_key(owner, repo)}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached:
                return cached

        q_owner, q_repo = _quote_segment(owner), _quote_segment(repo)
        data = await self._request(f"/repos/{q_owner}/{q_repo}")
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned unexpected repository metadata format.", 502)

        languages: Dict[str, int] = {}
        try:
            raw_langs = await self._request(f"/repos/{q_owner}/{q_repo}/languages")
            if isinstance(raw_langs, dict):
                languages = {str(k): int(v) for k, v in raw_langs.items() if isinstance(v, (int, float))}
        except GitHubError as exc:
            logger.warning("Languages fetch failed for %s/%s: %s", owner, repo, exc.message)
            languages = {}

        license_info = data.get("license") if isinstance(data.get("license"), dict) else {}
        owner_info = data.get("owner") if isinstance(data.get("owner"), dict) else {}
        raw_topics = data.get("topics")
        topics = [str(t) for t in raw_topics] if isinstance(raw_topics, list) else []

        meta = RepoMetadata(
            repo_key=canonical_repo_key(owner, repo),
            owner=str(owner_info.get("login") or owner),
            name=str(data.get("name") or repo),
            full_name=str(data.get("full_name") or f"{owner}/{repo}"),
            url=str(data.get("html_url") or f"https://github.com/{owner}/{repo}"),
            description=str(data["description"]) if data.get("description") is not None else None,
            stars=int(data.get("stargazers_count") or 0),
            forks=int(data.get("forks_count") or 0),
            open_issues_count=int(data.get("open_issues_count") or 0),
            watchers=int(data.get("subscribers_count") or data.get("watchers_count") or 0),
            language=str(data["language"]) if data.get("language") else None,
            languages=languages,
            default_branch=str(data.get("default_branch") or "main"),
            license=(license_info.get("spdx_id") or license_info.get("name")) or None,
            topics=topics,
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

        q_owner, q_repo = _quote_segment(owner), _quote_segment(repo)
        try:
            data = await self._request(f"/repos/{q_owner}/{q_repo}/readme")
            if not isinstance(data, dict):
                text = ""
            else:
                encoded = str(data.get("content") or "")
                encoding = str(data.get("encoding") or "")
                if encoding == "base64" and encoded:
                    try:
                        decoded = base64.b64decode(encoded, validate=False)
                        text = "" if b"\x00" in decoded[:2048] else decoded.decode("utf-8", errors="replace")
                    except (binascii.Error, ValueError):
                        text = ""
                else:
                    text = ""
        except GitHubError as exc:
            if exc.status_code in (404, 409, 410):
                text = ""
            else:
                raise

        _cache.set(key, text)
        return text

    async def fetch_tree(
        self, owner: str, repo: str, branch: str, force_refresh: bool = False
    ) -> Tuple[List[TreeNode], bool]:
        safe_branch = branch or "main"
        key = f"tree:{canonical_repo_key(owner, repo)}:{safe_branch}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached is not None:
                return cached

        q_owner, q_repo, q_branch = _quote_segment(owner), _quote_segment(repo), _quote_segment(safe_branch)
        try:
            data = await self._request(
                f"/repos/{q_owner}/{q_repo}/git/trees/{q_branch}",
                params={"recursive": "1"},
            )
        except GitHubError as exc:
            # Empty GitHub repositories return 409 Conflict ("Git Repository is empty.")
            if exc.status_code == 409:
                result: Tuple[List[TreeNode], bool] = ([], False)
                _cache.set(key, result)
                return result
            raise

        if not isinstance(data, dict):
            raise GitHubError("GitHub returned unexpected repository tree format.", 502)

        raw_tree = data.get("tree") if isinstance(data.get("tree"), list) else []
        truncated = bool(data.get("truncated"))

        nodes: List[TreeNode] = []
        for item in raw_tree[:_MAX_TREE_ITEMS]:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "")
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
        if len(raw_tree) > _MAX_TREE_ITEMS:
            truncated = True

        result = (nodes, truncated)
        _cache.set(key, result)
        return result

    async def fetch_file(
        self, owner: str, repo: str, path: str, ref: Optional[str] = None
    ) -> FileContentResponse:
        clean_path = path.lstrip("/").replace("\\", "/")
        if not clean_path or ".." in clean_path.split("/"):
            raise GitHubError("Invalid file path.", 400)

        key = f"file:{canonical_repo_key(owner, repo)}:{ref or 'default'}:{clean_path}"
        cached = _cache.get(key)
        if cached:
            return cached

        # Fast-skip known binary extensions without wasting content decoding work
        q_owner, q_repo, q_path = _quote_segment(owner), _quote_segment(repo), _quote_repo_path(clean_path)
        params = {"ref": ref} if ref else None
        data = await self._request(f"/repos/{q_owner}/{q_repo}/contents/{q_path}", params=params)
        if isinstance(data, list):
            raise GitHubError("The selected path is a directory, not a file.", 400)
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned unexpected file payload format.", 502)

        encoding = str(data.get("encoding") or "")
        raw_content = str(data.get("content") or "")
        size = int(data.get("size") or 0)
        truncated = False

        if is_binary_path(clean_path):
            content = "[Binary file format is skipped and cannot be displayed as source text]"
            truncated = True
        elif encoding == "base64" and raw_content:
            try:
                decoded = base64.b64decode(raw_content, validate=False)
                if b"\x00" in decoded[:2048]:
                    content = "[Binary file cannot be displayed as source text]"
                    truncated = True
                else:
                    content = decoded.decode("utf-8", errors="replace")
            except (binascii.Error, ValueError):
                content = "[Unable to decode file content]"
                truncated = True
        elif data.get("download_url") and 0 < size <= 1_000_000:
            dl_url = str(data["download_url"])
            dl_host = (urlparse(dl_url).hostname or "").lower()
            dl_headers = self._headers() if dl_host in {"raw.githubusercontent.com", "api.github.com"} else {}
            try:
                async with httpx.AsyncClient(timeout=20.0, follow_redirects=False, transport=self.transport) as client:
                    r = await client.get(dl_url, headers=dl_headers)
                    if r.status_code == 200:
                        if b"\x00" in r.content[:2048]:
                            content = "[Binary file cannot be displayed as source text]"
                            truncated = True
                        else:
                            content = r.content.decode("utf-8", errors="replace")
                    else:
                        content = f"[Unable to download file content (HTTP {r.status_code})]"
                        truncated = True
            except (httpx.TimeoutException, httpx.RequestError):
                content = "[Unable to download large file due to a network error]"
                truncated = True
        elif size > 1_000_000:
            content = "[File exceeds the 1 MB inline preview limit]"
            truncated = True
        else:
            content = "[File is empty]"

        if len(content) > _MAX_FILE_CHARS:
            content = content[:_MAX_FILE_CHARS] + "\n\n... [truncated for display] ..."
            truncated = True

        lang = detect_language(clean_path)
        from app.analyzer import extract_symbols

        symbols = [] if content.startswith("[Binary file") or content.startswith("[File exceeds") else extract_symbols(clean_path, content)
        resp = FileContentResponse(
            repo_key=canonical_repo_key(owner, repo),
            path=str(data.get("path") or clean_path),
            name=str(data.get("name") or clean_path.rsplit("/", 1)[-1]),
            sha=str(data.get("sha") or ""),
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
        safe_limit = min(max(limit, 1), 100)
        key = f"issues:{canonical_repo_key(owner, repo)}:{safe_limit}"
        if not force_refresh:
            cached = _cache.get(key)
            if cached is not None:
                return cached

        q_owner, q_repo = _quote_segment(owner), _quote_segment(repo)
        next_target: Optional[str] = f"/repos/{q_owner}/{q_repo}/issues"
        params: Optional[Dict[str, Any]] = {
            "state": "open",
            "per_page": min(safe_limit, 60),
            "sort": "updated",
            "direction": "desc",
        }
        issues: List[GitHubIssue] = []
        pages = 0
        max_pages = 3

        while next_target and len(issues) < safe_limit and pages < max_pages:
            pages += 1
            try:
                raw, headers = await self._request_with_headers(next_target, params=params)
            except GitHubError as exc:
                # Issues disabled or empty repo
                if exc.status_code in (404, 409, 410):
                    break
                raise
            if not isinstance(raw, list) or not raw:
                break
            for item in raw:
                if not isinstance(item, dict) or "pull_request" in item:
                    continue
                labels = [
                    str(lbl.get("name", ""))
                    for lbl in (item.get("labels") or [])
                    if isinstance(lbl, dict) and lbl.get("name")
                ]
                lower_labels = {l.lower() for l in labels}
                is_beginner = any(b in l for l in lower_labels for b in _BEGINNER_LABELS)
                is_advanced = any(a in l for l in lower_labels for a in _ADVANCED_LABELS)
                if is_beginner:
                    difficulty = "good-first"
                elif is_advanced:
                    difficulty = "advanced"
                else:
                    difficulty = "moderate"

                body = str(item.get("body") or "").strip().replace("\r\n", " ")
                preview = body[:240] + ("…" if len(body) > 240 else "")

                user_info = item.get("user") if isinstance(item.get("user"), dict) else {}
                issues.append(
                    GitHubIssue(
                        number=int(item.get("number") or 0),
                        title=str(item.get("title") or "Untitled issue"),
                        state=str(item.get("state") or "open"),
                        html_url=str(item.get("html_url") or ""),
                        labels=labels,
                        comments=int(item.get("comments") or 0),
                        created_at=item.get("created_at"),
                        updated_at=item.get("updated_at"),
                        author=user_info.get("login"),
                        body_preview=preview,
                        is_beginner_friendly=is_beginner,
                        difficulty=difficulty,
                    )
                )
                if len(issues) >= safe_limit:
                    break
            next_target = _extract_next_link(headers.get("link", ""))
            params = None  # Pagination URL already embeds query params

        _cache.set(key, issues, ttl=180)
        return issues

    def clear_repo_cache(self, repo_key: str) -> None:
        for prefix in (f"meta:{repo_key}", f"readme:{repo_key}", f"tree:{repo_key}", f"issues:{repo_key}"):
            _cache.clear_prefix(prefix)
