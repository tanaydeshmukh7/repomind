from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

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

    # Irys AI / Stateful Swarms (kept integration-pending until official API docs & credentials are verified)
    irys_api_key: str = ""
    irys_api_base_url: str = ""
    irys_model: str = ""
    irys_protocol_verified: bool = False
    irys_swarm_mode: str = "local_blackboard"

    # Supabase persistence (optional)
    supabase_url: str = ""
    supabase_service_role_key: str = ""

    # Local persistent blackboard storage
    blackboard_dir: str = "data/blackboards"

    @property
    def cors_origins(self) -> List[str]:
        origins = [o.strip() for o in self.allowed_origins.split(",") if o.strip()]
        return origins or ["http://localhost:5173"]

    @property
    def blackboard_path(self) -> Path:
        raw = Path(self.blackboard_dir)
        path = raw if raw.is_absolute() else BACKEND_ROOT / raw
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url.strip() and self.supabase_service_role_key.strip())

    @property
    def irys_configured(self) -> bool:
        return bool(self.irys_api_key.strip() and self.irys_api_base_url.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
