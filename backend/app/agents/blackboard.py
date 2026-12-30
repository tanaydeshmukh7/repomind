from __future__ import annotations

import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.blackboard.supabase_store import SupabaseStore
from app.config import get_settings
from app.schemas.models import BlackboardRecord, VerificationStatus

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


class SwarmBlackboard:
    """
    Persistent, typed, provenance-tracked shared blackboard inspired by
    the open-source Irys Stateful Swarms pattern (dl1683/irys-stateful-swarms).

    Key guarantees:
    - Agents read/write structured typed records instead of passing unbounded chat history.
    - Every finding carries provenance (agent, source_file, source_sha, line_range, verification_status).
    - Analyzed files are cached by `(path, sha)` so unchanged files are never re-analyzed unnecessarily.
    - Local JSON persistence remains the reliable offline fallback; optional Supabase
      round-trip hydration and guarded sync never silently swallow failures or overwrite
      newer state with stale data.
    """

    def __init__(self, repo_key: str, *, supabase_store: Optional[SupabaseStore] = None) -> None:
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
        self._has_local_file: bool = False

        self.supabase_store: Optional[SupabaseStore] = supabase_store
        self.last_sync_at: Optional[str] = None
        self.last_sync_error: Optional[str] = None
        self.sync_status: str = "local_only"
        self.load()

    def _get_store(self) -> SupabaseStore:
        if self.supabase_store is not None:
            return self.supabase_store
        return SupabaseStore()

    def load(self) -> None:
        """Load persisted local JSON state safely without swallowing unexpected errors silently."""
        if not self.file_path.exists():
            self._has_local_file = False
            return
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            self._has_local_file = False
            self.last_sync_error = f"Local blackboard load failed ({self.file_path.name}): {exc}"
            logger.warning("Failed to load local blackboard %s: %s", self.file_path, exc)
            return
        if not isinstance(data, dict):
            self._has_local_file = False
            self.last_sync_error = f"Local blackboard {self.file_path.name} contains non-object JSON."
            logger.warning("Corrupt local blackboard %s: expected JSON object", self.file_path)
            return
        self._apply_state_dict(data)
        self._has_local_file = True

    def _apply_state_dict(self, data: Dict[str, Any]) -> None:
        self.iteration = int(data.get("iteration", 0))
        self.updated_at = str(data.get("updated_at") or _utc_now())
        self.repo_snapshot = dict(data.get("repo_snapshot") or {})
        self.analyzed_files = dict(data.get("analyzed_files") or {})
        self.records = list(data.get("records") or [])
        self.open_questions = list(data.get("open_questions") or [])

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

    def save(self, *, update_timestamp: bool = True) -> None:
        if update_timestamp:
            self.updated_at = _utc_now()
        payload = self.to_dict()
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        # Unique temp filename + brief retry avoids Windows/OneDrive file-lock PermissionErrors
        tmp_path = self.file_path.with_name(f".{self.file_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        last_exc: Optional[OSError] = None
        for attempt in range(3):
            try:
                tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                tmp_path.replace(self.file_path)
                self._has_local_file = True
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
            except OSError as exc:
                last_exc = exc
                break
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        if last_exc:
            raise last_exc

    async def hydrate_from_supabase(
        self,
        *,
        store: Optional[SupabaseStore] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Restore missing or stale local state from Supabase without overwriting newer local data.
        Returns (hydrated: bool, error: Optional[str]).
        """
        client = store or self._get_store()
        if not client.configured:
            self.sync_status = "local_only"
            return False, None

        res = await client.fetch_blackboard(self.repo_key)
        if not res.ok:
            self.last_sync_error = res.error
            self.sync_status = "error"
            logger.warning("Supabase hydration failed for %s: %s", self.repo_key, res.error)
            return False, res.error

        row = res.data
        if not isinstance(row, dict) or not isinstance(row.get("state_json"), dict):
            self.sync_status = "synced"
            self.last_sync_error = None
            return False, None

        remote_state = dict(row["state_json"])
        remote_ts_raw = str(row.get("updated_at") or remote_state.get("updated_at") or "")
        remote_ts = _parse_iso(remote_ts_raw)
        local_ts = _parse_iso(self.updated_at) if self._has_local_file else None

        # Never overwrite newer or equal local state with stale remote state
        if self._has_local_file and local_ts is not None and remote_ts is not None and remote_ts <= local_ts:
            self.sync_status = "local_newer"
            self.last_sync_error = None
            return False, None

        remote_state["updated_at"] = remote_ts_raw or _utc_now()
        if "iteration" in row and row["iteration"] is not None:
            remote_state["iteration"] = max(int(row["iteration"]), int(remote_state.get("iteration", 0)))
        self._apply_state_dict(remote_state)
        self.save(update_timestamp=False)
        self.last_sync_at = _utc_now()
        self.last_sync_error = None
        self.sync_status = "hydrated"
        return True, None

    async def sync_to_supabase(
        self,
        *,
        store: Optional[SupabaseStore] = None,
        guard_remote_newer: bool = True,
    ) -> bool:
        """
        Sync local blackboard state to Supabase with retry limits, explicit error reporting,
        and protection against overwriting a newer remote snapshot with stale local data.
        """
        client = store or self._get_store()
        if not client.configured:
            self.sync_status = "local_only"
            return False

        if guard_remote_newer:
            check = await client.fetch_blackboard(self.repo_key)
            if not check.ok:
                self.last_sync_error = check.error
                self.sync_status = "error"
                logger.warning("Supabase pre-sync check failed for %s: %s", self.repo_key, check.error)
                return False
            if isinstance(check.data, dict):
                remote_ts = _parse_iso(str(check.data.get("updated_at") or ""))
                local_ts = _parse_iso(self.updated_at)
                if remote_ts is not None and local_ts is not None and remote_ts > local_ts:
                    msg = f"Refused stale overwrite for {self.repo_key}: remote ({remote_ts.isoformat()}) is newer than local ({local_ts.isoformat()})."
                    self.last_sync_error = msg
                    self.sync_status = "conflict_remote_newer"
                    logger.warning(msg)
                    return False

        res = await client.upsert_blackboard(
            repo_key=self.repo_key,
            state_json=self.to_dict(),
            iteration=self.iteration,
            updated_at=self.updated_at,
        )
        if not res.ok:
            self.last_sync_error = res.error
            self.sync_status = "error"
            logger.warning("Supabase upsert failed for %s: %s", self.repo_key, res.error)
            return False

        self.last_sync_at = _utc_now()
        self.last_sync_error = None
        self.sync_status = "synced"
        return True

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
            "sync_status": self.sync_status,
            "last_sync_at": self.last_sync_at,
            "last_sync_error": self.last_sync_error,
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
