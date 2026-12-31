from __future__ import annotations

import os
import shlex
from functools import lru_cache
from pathlib import Path
from typing import List, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application configuration loaded strictly from environment variables."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "RepoMind API"
    app_version: str = "1.0.0"
    app_env: str = "development"
    repo_mind_mode: Literal["local", "deployed"] = "local"
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    port: int = 8000

    # GitHub
    github_token: str = ""
    github_api_base: str = "https://api.github.com"

    # AI Provider Adapter: local | openai_compatible | gemini | irys
    ai_provider: str = "local"
    ai_api_key: str = ""
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"
    ai_timeout_seconds: float = 30.0
    ai_max_retries: int = 2
    ai_retry_backoff_seconds: float = 0.6

    # Google Gemini
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"

    # Irys Stateful Swarms self-hosted open-source Python runtime (dl1683/irys-stateful-swarms)
    # SEPARATE from Hosted Irys AI inference, Blackboard MCP, and Supabase.
    irys_swarms_enabled: bool = True
    irys_swarms_repo_dir: str = ".irys_runtime/repo"
    irys_swarms_python: str = ".irys_runtime/venv/Scripts/python.exe"
    irys_swarms_timeout_seconds: float = Field(default=180.0, gt=0.0, le=900.0)
    swarm_worker_model: str = "gemini-3.1-flash-lite"
    swarm_synthesis_model: str = "gemini-3.5-flash"
    swarm_reviewer_model: str = "gemini-3.5-flash"

    # Irys AI / Hosted commercial inference (kept integration-pending until official docs verified)
    irys_api_key: str = ""
    irys_api_base_url: str = ""
    irys_model: str = ""
    irys_protocol_verified: bool = False
    irys_swarm_mode: str = "local_blackboard"

    # Blackboard MCP (separate integration from hosted Irys AI inference & Supabase)
    blackboard_mcp_enabled: bool = True
    blackboard_mcp_command: str = "npx"
    blackboard_mcp_args: str = "--yes @iqidis/blackboard-mcp"
    blackboard_mcp_project_dir: str = ""
    blackboard_default_id: str = ""
    blackboard_remote_transport_url: str = ""
    blackboard_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    max_sync_retries: int = Field(default=2, ge=0, le=10)

    # API security & rate limiting
    api_auth_token: str = ""
    api_rate_limit_per_min: int = Field(default=60, ge=0, le=10000)

    # Supabase persistence (optional, separate integration)
    supabase_url: str = ""
    supabase_service_role_key: str = ""

    # Local persistent blackboard storage
    blackboard_dir: str = "data/blackboards"
    unified_blackboard_dir: str = "data/unified_blackboards"

    @field_validator("repo_mind_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: str) -> str:
        raw = str(value or "local").strip().lower()
        if raw not in ("local", "deployed"):
            raise ValueError("REPO_MIND_MODE must be 'local' or 'deployed'.")
        return raw

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production" or self.repo_mind_mode == "deployed"

    @property
    def auth_required(self) -> bool:
        return self.is_production or bool(self.api_auth_token.strip())

    @property
    def auth_configured(self) -> bool:
        return bool(self.api_auth_token.strip())

    @property
    def cors_origins(self) -> List[str]:
        origins = [o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()]
        return origins or ["http://localhost:5173"]

    @property
    def blackboard_path(self) -> Path:
        raw = Path(self.blackboard_dir)
        path = raw if raw.is_absolute() else BACKEND_ROOT / raw
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def unified_blackboard_path(self) -> Path:
        raw = Path(self.unified_blackboard_dir)
        path = raw if raw.is_absolute() else BACKEND_ROOT / raw
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def parsed_mcp_args(self) -> List[str]:
        raw = (self.blackboard_mcp_args or "").strip()
        if not raw:
            return ["--yes", "@iqidis/blackboard-mcp"]
        return [part.strip('"').strip("'") for part in shlex.split(raw, posix=(os.name != "nt"))]

    @property
    def mcp_project_dir_path(self) -> Path:
        raw = (self.blackboard_mcp_project_dir or "").strip()
        if not raw:
            return BACKEND_ROOT
        p = Path(raw)
        return p if p.is_absolute() else BACKEND_ROOT / p

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url.strip() and self.supabase_service_role_key.strip())

    @property
    def irys_configured(self) -> bool:
        return bool(self.irys_api_key.strip() and self.irys_api_base_url.strip())

    @property
    def irys_swarms_repo_path(self) -> Path:
        raw = Path(self.irys_swarms_repo_dir)
        return raw if raw.is_absolute() else BACKEND_ROOT / raw

    @property
    def irys_swarms_python_path(self) -> Path:
        raw = Path(self.irys_swarms_python)
        return raw if raw.is_absolute() else BACKEND_ROOT / raw

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key.strip())

    def validate_startup(self) -> None:
        """Fail closed when running in production/deployed mode without API_AUTH_TOKEN."""
        if self.is_production and not self.auth_configured:
            raise RuntimeError(
                "Production/deployed mode requires API_AUTH_TOKEN to be configured. "
                "Refusing to start unauthenticated."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
