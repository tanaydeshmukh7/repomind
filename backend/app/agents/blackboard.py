from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from app.config import get_settings
from app.schemas.models import BlackboardRecord, VerificationStatus


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SwarmBlackboard:
    """
    Persistent, typed, provenance-tracked shared blackboard inspired by
    the open-source Irys Stateful Swarms pattern (dl1683/irys-stateful-swarms).

    Key guarantees:
    - Agents read/write structured typed records instead of passing unbounded chat history.
    - Every finding carries provenance (agent, source_file, source_sha, line_range, verification_status).
    - Analyzed files are cached by `(path, sha)` so unchanged files are never re-analyzed unnecessarily.
    - Iteration audit artifacts are persisted to disk (and optionally Supabase when configured).
    """

    def __init__(self, repo_key: str) -> None:
        self.repo_key = repo_key.lower()
        self.settings = get_settings()
        safe_name = self.repo_key.replace("/", "__").replace("..", "")
        self.file_path: Path = self.settings.blackboard_path / f"{safe_name}.json"

        self.iteration: int = 0
        self.updated_at: str = _utc_now()
        self.repo_snapshot: Dict[str, Any] = {}
        self.analyzed_files: Dict[str, Dict[str, Any]] = {}
        self.records: List[Dict[str, Any]] = []
        self.open_questions: List[Dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        if self.file_path.exists():
            try:
                data = json.loads(self.file_path.read_text(encoding="utf-8"))
                self.iteration = int(data.get("iteration", 0))
                self.updated_at = data.get("updated_at", _utc_now())
                self.repo_snapshot = data.get("repo_snapshot", {})
                self.analyzed_files = data.get("analyzed_files", {})
                self.records = data.get("records", [])
                self.open_questions = data.get("open_questions", [])
            except (json.JSONDecodeError, OSError):
                pass

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repo_key": self.repo_key,
            "architecture": "stateful_swarm_blackboard",
            "reference": "https://github.com/dl1683/irys-stateful-swarms",
            "state_backend": "supabase" if self.settings.supabase_configured else "local_blackboard",
            "iteration": self.iteration,
            "updated_at": self.updated_at,
            "repo_snapshot": self.repo_snapshot,
            "analyzed_files": self.analyzed_files,
            "records": self.records[-120:],
            "open_questions": self.open_questions[-40:],
        }

    def save(self) -> None:
        self.updated_at = _utc_now()
        payload = self.to_dict()
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    async def sync_to_supabase(self) -> bool:
        """Best-effort sync to Supabase PostgREST when SUPABASE_URL & service key are configured."""
        if not self.settings.supabase_configured:
            return False
        url = f"{self.settings.supabase_url.rstrip('/')}/rest/v1/swarm_blackboards"
        headers = {
            "apikey": self.settings.supabase_service_role_key,
            "Authorization": f"Bearer {self.settings.supabase_service_role_key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        }
        body = {
            "repo_key": self.repo_key,
            "state_json": self.to_dict(),
            "iteration": self.iteration,
            "updated_at": self.updated_at,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(url, headers=headers, json=body)
                return resp.status_code in (200, 201, 204)
        except httpx.RequestError:
            return False

    def next_iteration(self) -> int:
        self.iteration += 1
        return self.iteration

    def add_record(
        self,
        kind: str,
        agent: str,
        summary: str,
        source_file: Optional[str] = None,
        source_sha: Optional[str] = None,
        line_range: Optional[str] = None,
        verification_status: VerificationStatus = "heuristic_suggestion",
        payload: Optional[Dict[str, Any]] = None,
    ) -> BlackboardRecord:
        record = BlackboardRecord(
            id=f"rec-{uuid.uuid4().hex[:8]}",
            kind=kind,  # type: ignore[arg-type]
            agent=agent,
            summary=summary,
            source_file=source_file,
            source_sha=source_sha,
            line_range=line_range,
            verification_status=verification_status,
            payload=payload or {},
            timestamp=_utc_now(),
        )
        self.records.append(record.model_dump())
        if len(self.records) > 150:
            self.records = self.records[-150:]
        return record

    def get_cached_explanation(self, file_path: str, sha: str, level: str, symbol: Optional[str]) -> Optional[Dict[str, Any]]:
        entry = self.analyzed_files.get(file_path)
        if not entry or entry.get("sha") != sha:
            return None
        key = f"explain:{level}:{symbol or '__file__'}"
        return entry.get("explanations", {}).get(key)

    def store_explanation(self, file_path: str, sha: str, level: str, symbol: Optional[str], data: Dict[str, Any]) -> None:
        entry = self.analyzed_files.setdefault(file_path, {"sha": sha, "explanations": {}, "bugs": None})
        if entry.get("sha") != sha:
            entry["sha"] = sha
            entry["explanations"] = {}
            entry["bugs"] = None
        key = f"explain:{level}:{symbol or '__file__'}"
        entry.setdefault("explanations", {})[key] = data
        entry["updated_at"] = _utc_now()

    def get_cached_bugs(self, file_path: str, sha: str) -> Optional[List[Dict[str, Any]]]:
        entry = self.analyzed_files.get(file_path)
        if not entry or entry.get("sha") != sha:
            return None
        return entry.get("bugs")

    def store_bugs(self, file_path: str, sha: str, findings: List[Dict[str, Any]]) -> None:
        entry = self.analyzed_files.setdefault(file_path, {"sha": sha, "explanations": {}, "bugs": None})
        if entry.get("sha") != sha:
            entry["sha"] = sha
            entry["explanations"] = {}
        entry["bugs"] = findings
        entry["updated_at"] = _utc_now()

    def summary(self) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for rec in self.records:
            k = rec.get("kind", "observation")
            counts[k] = counts.get(k, 0) + 1
        return {
            "repo_key": self.repo_key,
            "state_backend": "supabase" if self.settings.supabase_configured else "local_blackboard",
            "mode": "stateful_swarm_blackboard",
            "irys_hosted_api": "not_connected",
            "iteration": self.iteration,
            "cached_files_count": len(self.analyzed_files),
            "record_count": len(self.records),
            "records_by_kind": counts,
            "updated_at": self.updated_at,
            "recent_records": self.records[-8:],
        }

    def build_synthesis_packet(self) -> Dict[str, Any]:
        """Structured synthesis packet modeled after Irys Stateful Swarms bb_synthesis/synthesis_packet."""
        return {
            "repo_key": self.repo_key,
            "iteration": self.iteration,
            "snapshot": self.repo_snapshot,
            "cached_files": list(self.analyzed_files.keys()),
            "observations": [r for r in self.records if r.get("kind") == "observation"][-10:],
            "analyses": [r for r in self.records if r.get("kind") == "analysis"][-10:],
            "findings": [r for r in self.records if r.get("kind") == "finding"][-15:],
            "recommendations": [r for r in self.records if r.get("kind") == "recommendation"][-10:],
            "open_questions": self.open_questions[-10:],
        }
