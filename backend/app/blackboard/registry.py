from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from app.blackboard.base import BlackboardAdapter
from app.blackboard.irys_mcp_adapter import IrysMcpAdapter
from app.blackboard.local_adapter import LocalBlackboardAdapter
from app.blackboard.models import OperatingMode


class BlackboardRegistry:
    """
    Central registry resolving RepoMind's unified Blackboard adapters while keeping
    three integrations explicitly separated:
      1. Blackboard MCP (@iqidis/blackboard-mcp) — persistent structured reasoning
      2. Supabase persistence — optional cloud backing store (Phase F)
      3. Hosted Irys AI inference — separate pending API (irys_adapter.py)
    """

    def __init__(
        self,
        *,
        mode: OperatingMode = "local",
        local_adapter: Optional[LocalBlackboardAdapter] = None,
        mcp_adapter: Optional[IrysMcpAdapter] = None,
        store_dir: Optional[Path] = None,
        legacy_dir: Optional[Path] = None,
        mcp_enabled: bool = True,
        mcp_command: str = "npx",
        mcp_args: Optional[list[str]] = None,
        mcp_project_dir: Optional[Path] = None,
        remote_transport_url: Optional[str] = None,
        active_blackboard_id: Optional[str] = None,
    ) -> None:
        self.mode: OperatingMode = mode
        self.mcp_enabled = mcp_enabled
        self.active_blackboard_id = active_blackboard_id
        self.local: LocalBlackboardAdapter = local_adapter or LocalBlackboardAdapter(
            store_dir=store_dir or Path("data/unified_blackboards"),
            legacy_dir=legacy_dir,
        )
        self.mcp: Optional[IrysMcpAdapter] = mcp_adapter
        if self.mcp is None and mcp_enabled:
            self.mcp = IrysMcpAdapter(
                mode=mode,
                command=mcp_command,
                args=mcp_args,
                project_dir=mcp_project_dir,
                remote_transport_url=remote_transport_url,
            )

    def get_primary_adapter(self) -> BlackboardAdapter:
        """Return MCP adapter when enabled & in local mode (or remote verified); else local adapter."""
        if self.mcp is not None:
            if self.mode == "local":
                return self.mcp
            if self.mcp.remote_transport_url:
                return self.mcp
        return self.local

    def get_fallback_adapter(self) -> LocalBlackboardAdapter:
        return self.local

    async def status(self) -> Dict[str, Any]:
        local_health = await self.local.health()
        mcp_health = await self.mcp.health() if self.mcp is not None else None
        primary = self.get_primary_adapter()
        return {
            "mode": self.mode,
            "active_blackboard_id": self.active_blackboard_id,
            "primary_adapter": primary.name,
            "local_adapter": local_health.model_dump(),
            "mcp_adapter": mcp_health.model_dump() if mcp_health else None,
            "integrations_separated": {
                "blackboard_mcp": mcp_health.status if mcp_health else "disabled",
                "hosted_irys_ai": "separate_pending_official_api",
                "supabase_persistence": "separate_optional_cloud_store",
            },
        }
