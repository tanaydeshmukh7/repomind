from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from app.blackboard.models import (
    AdapterHealth,
    AddEntriesResult,
    AddSignalResult,
    Blackboard,
    BlackboardListItem,
    ConvergenceReport,
    Document,
    EntryInput,
    IterateResult,
    SearchResult,
    SignalPriority,
    SignalType,
    SnapshotInfo,
    SynthesisPacket,
)


class BlackboardError(Exception):
    """Typed error raised by unified blackboard adapters."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "blackboard_error",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.retryable = retryable


class BlackboardAdapter(ABC):
    """
    Unified asynchronous interface over RepoMind's local JSON blackboard
    and the official @iqidis/blackboard-mcp server.
    """

    name: str
    transport: str

    @abstractmethod
    async def health(self) -> AdapterHealth:
        """Report honest connectivity, transport, and deployment status."""

    @abstractmethod
    async def list_blackboards(self) -> List[BlackboardListItem]:
        """List accessible blackboards."""

    @abstractmethod
    async def create_blackboard(
        self,
        task: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Blackboard:
        """Create a new blackboard and return its initialized state."""

    @abstractmethod
    async def get_state(
        self,
        blackboard_id: str,
        *,
        entry_status: str = "active,disputed",
        max_entries: int = 100,
    ) -> Blackboard:
        """Fetch blackboard entries, signals, documents, and summary."""

    @abstractmethod
    async def add_document(
        self,
        blackboard_id: str,
        name: str,
        text: str,
        sections: Optional[List[str]] = None,
    ) -> Document:
        """Register a source document for provenance tracking."""

    @abstractmethod
    async def add_entries(
        self,
        blackboard_id: str,
        entries: List[EntryInput],
        *,
        worker_id: str = "agent",
    ) -> AddEntriesResult:
        """Append structured typed entries while preserving edges, disputes, and provenance."""

    @abstractmethod
    async def add_signal(
        self,
        blackboard_id: str,
        signal_type: SignalType,
        content: str,
        *,
        priority: SignalPriority = "medium",
        origin_entry: Optional[str] = None,
    ) -> AddSignalResult:
        """Add a deduplicated unresolved question, gap, or contradiction signal."""

    @abstractmethod
    async def search(
        self,
        blackboard_id: str,
        query: str,
        *,
        max_results: int = 20,
        context_chars: int = 500,
    ) -> SearchResult:
        """Case-insensitive search over registered documents and entries."""

    @abstractmethod
    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        """Return must-include entries, disputed entries, open signals, and document coverage."""

    @abstractmethod
    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        """Compute completion gates (critical signals, disputes, unread docs)."""

    @abstractmethod
    async def snapshot(
        self,
        blackboard_id: str,
        *,
        label: Optional[str] = None,
    ) -> SnapshotInfo:
        """Persist a named milestone snapshot of the blackboard state."""

    @abstractmethod
    async def mark_read(
        self,
        blackboard_id: str,
        doc_id: str,
        sections: Optional[List[str]] = None,
    ) -> Document:
        """Mark specific sections (or all sections) of a registered document as read."""

    @abstractmethod
    async def iterate(
        self,
        blackboard_id: str,
        *,
        expire_stale: bool = True,
    ) -> IterateResult:
        """Advance iteration count and optionally expire stale low/medium signals."""
