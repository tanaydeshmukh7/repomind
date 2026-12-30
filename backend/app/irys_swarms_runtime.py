from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import httpx

from app.config import get_settings
from app.irys_adapter import scrub_sensitive

logger = logging.getLogger("repomind.irys_swarms")

OFFICIAL_REPO_URL = "https://github.com/dl1683/irys-stateful-swarms"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

GeminiKeyStatus = Literal["missing", "valid", "invalid", "unverified"]
RuntimeStatus = Literal["connected", "disconnected", "disabled"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_filename(path: str, index: int) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", path.strip().replace("/", "__").replace("\\", "__"))
    clean = clean.strip("._") or f"file_{index}"
    # src/ingestion/__init__.py only supports {.txt, .md, .json, .docx, .xlsx, .pptx, .pdf, .eml}
    if not clean.lower().endswith((".txt", ".md", ".json")):
        clean = f"{clean}.txt"
    return f"{index:02d}_{clean[:96]}"


@dataclass
class IrysSwarmRunResult:
    """Result from invoking the real `dl1683/irys-stateful-swarms` CLI runtime."""

    ok: bool
    status: Literal["completed", "unavailable", "missing_key", "invalid_key", "timeout", "failed"]
    task_id: str
    report_markdown: Optional[str] = None
    tokens_used: Optional[int] = None
    tokens_input: Optional[int] = None
    tokens_output: Optional[int] = None
    cost_usd: Optional[float] = None
    wall_clock_seconds: float = 0.0
    worker_model: Optional[str] = None
    synthesis_model: Optional[str] = None
    reviewer_model: Optional[str] = None
    error: Optional[str] = None
    mode: Literal["real_irys_runtime", "not_executed"] = "not_executed"
    metadata: Dict[str, Any] = field(default_factory=dict)


class IrysSwarmsRuntime:
    """
    Integration bridge for the real open-source `dl1683/irys-stateful-swarms` Python runtime
    powered by Gemini (`GEMINI_API_KEY`).

    SEPARATION OF CONCERNS:
    - This is the self-hosted open-source Irys Stateful Swarms runtime.
    - It is NOT Hosted Irys AI inference (commercial API, kept separate).
    - It is NOT Blackboard MCP (persistent shared state via @iqidis/blackboard-mcp).
    - It is NOT Supabase (cloud persistence).
    """

    def __init__(
        self,
        *,
        enabled: Optional[bool] = None,
        repo_dir: Optional[Path] = None,
        python_exe: Optional[Path] = None,
        gemini_api_key: Optional[str] = None,
        worker_model: Optional[str] = None,
        synthesis_model: Optional[str] = None,
        reviewer_model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        state_path: Optional[Path] = None,
        gemini_transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        settings = get_settings()
        self.enabled = settings.irys_swarms_enabled if enabled is None else enabled
        self.repo_dir = Path(repo_dir) if repo_dir is not None else settings.irys_swarms_repo_path
        self.python_exe = Path(python_exe) if python_exe is not None else settings.irys_swarms_python_path
        self._gemini_api_key = (settings.gemini_api_key if gemini_api_key is None else gemini_api_key).strip()
        self.worker_model = (worker_model or settings.swarm_worker_model or "gemini-3.1-flash-lite").strip()
        self.synthesis_model = (synthesis_model or settings.swarm_synthesis_model or "gemini-3.5-flash").strip()
        self.reviewer_model = (reviewer_model or settings.swarm_reviewer_model or "gemini-3.5-flash").strip()
        self.timeout_seconds = float(timeout_seconds if timeout_seconds is not None else settings.irys_swarms_timeout_seconds)
        self.state_path = (
            Path(state_path)
            if state_path is not None
            else (settings.unified_blackboard_path / "_sync" / "irys_swarms_runtime.json")
        )
        self._gemini_transport = gemini_transport

        self._last_success_at: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_task_id: Optional[str] = None
        self._last_gemini_status: GeminiKeyStatus = "missing" if not self._gemini_api_key else "unverified"
        self._last_gemini_checked_at: Optional[str] = None
        self._load_state()

    def _scrub(self, text: Optional[str]) -> Optional[str]:
        if not text:
            return None
        return scrub_sensitive(text, self._gemini_api_key)

    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._last_success_at = raw.get("last_success_at")
                self._last_error = self._scrub(raw.get("last_error"))
                self._last_task_id = raw.get("last_task_id")
                cached_status = raw.get("last_gemini_status")
                if self._gemini_api_key and cached_status in ("valid", "invalid", "unverified"):
                    self._last_gemini_status = cached_status
                elif not self._gemini_api_key:
                    self._last_gemini_status = "missing"
                self._last_gemini_checked_at = raw.get("last_gemini_checked_at")
        except (OSError, json.JSONDecodeError):
            pass

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "last_success_at": self._last_success_at,
                "last_error": self._scrub(self._last_error),
                "last_task_id": self._last_task_id,
                "last_gemini_status": self._last_gemini_status,
                "last_gemini_checked_at": self._last_gemini_checked_at,
                "updated_at": _utc_now(),
            }
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError as exc:
            logger.warning("Could not persist Irys runtime state metadata: %s", exc)

    def _runtime_files_present(self) -> tuple[bool, Optional[str]]:
        if not self.enabled:
            return False, "Irys Stateful Swarms runtime is disabled (IRYS_SWARMS_ENABLED=false)."
        if not self.repo_dir.exists() or not (self.repo_dir / "src" / "cli.py").is_file():
            return (
                False,
                f"Official irys-stateful-swarms repo not found at configured IRYS_SWARMS_REPO_DIR. "
                f"Clone {OFFICIAL_REPO_URL} and install in Python 3.12/3.13.",
            )
        if not self.python_exe.is_file():
            return (
                False,
                "Configured IRYS_SWARMS_PYTHON executable not found. "
                "Note: irys-stateful-swarms requires Python >=3.12,<3.14.",
            )
        return True, None

    def _build_env(self) -> Dict[str, str]:
        env = os.environ.copy()
        env.pop("GOOGLE_API_KEY", None)
        if self._gemini_api_key:
            env["GEMINI_API_KEY"] = self._gemini_api_key
        else:
            env.pop("GEMINI_API_KEY", None)
        env["SWARM_WORKER_MODEL"] = self.worker_model
        env["SWARM_SYNTHESIS_MODEL"] = self.synthesis_model
        env["SWARM_REVIEWER_MODEL"] = self.reviewer_model
        # Bound per-call timeout and avoid long upstream 5x retry hangs on bad keys
        env["GEMINI_TIMEOUT_MS"] = str(max(10_000, int(self.timeout_seconds * 1000)))
        env["GEMINI_TIMEOUT_ATTEMPTS"] = "1"
        env["PYTHONUTF8"] = "1"
        return env

    @staticmethod
    def _run_subprocess_sync(
        cmd: List[str],
        *,
        cwd: Path,
        env: Dict[str, str],
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    async def probe_runtime(self) -> Dict[str, Any]:
        """Verify Python version, editable package imports, and `python -m src.cli --help`."""
        ok_files, err = self._runtime_files_present()
        if not ok_files:
            return {
                "installed": False,
                "cli_ready": False,
                "python_version": None,
                "error": err,
                "verified_modules": [],
            }
        probe_code = (
            "import json, sys, src.cli, src.runner, src.providers.gemini, src.swarm; "
            "print(json.dumps({'python': sys.version.split()[0], "
            "'modules': ['src.cli', 'src.runner', 'src.providers.gemini', 'src.swarm']}))"
        )
        try:
            proc = await asyncio.to_thread(
                self._run_subprocess_sync,
                [str(self.python_exe), "-c", probe_code],
                cwd=self.repo_dir,
                env=self._build_env(),
                timeout=min(25.0, self.timeout_seconds),
            )
            if proc.returncode != 0:
                detail = self._scrub((proc.stderr or proc.stdout or "").strip()[:300])
                return {
                    "installed": False,
                    "cli_ready": False,
                    "python_version": None,
                    "error": f"Irys runtime import check failed (exit={proc.returncode}): {detail}",
                    "verified_modules": [],
                }
            info = json.loads((proc.stdout or "{}").strip().splitlines()[-1])
            return {
                "installed": True,
                "cli_ready": True,
                "python_version": info.get("python"),
                "verified_modules": info.get("modules", []),
                "error": None,
            }
        except subprocess.TimeoutExpired:
            return {
                "installed": False,
                "cli_ready": False,
                "python_version": None,
                "error": "Irys runtime probe timed out.",
                "verified_modules": [],
            }
        except (OSError, ValueError, IndexError) as exc:
            return {
                "installed": False,
                "cli_ready": False,
                "python_version": None,
                "error": self._scrub(f"Irys runtime probe error: {exc}"),
                "verified_modules": [],
            }

    async def verify_gemini_key(self) -> Dict[str, Any]:
        """
        Fast single-shot check against the official Google Gemini models endpoint using
        `x-goog-api-key` header (never placed in URL query strings or logs).
        """
        if not self._gemini_api_key:
            self._last_gemini_status = "missing"
            self._last_gemini_checked_at = _utc_now()
            self._save_state()
            return {
                "configured": False,
                "status": "missing",
                "status_label": "Missing",
                "checked_at": self._last_gemini_checked_at,
                "error": "GEMINI_API_KEY is not configured in backend/.env.",
            }

        try:
            async with httpx.AsyncClient(timeout=12.0, transport=self._gemini_transport) as client:
                resp = await client.get(
                    GEMINI_MODELS_URL,
                    params={"pageSize": "1"},
                    headers={"x-goog-api-key": self._gemini_api_key},
                )
        except httpx.TimeoutException:
            self._last_gemini_status = "unverified"
            self._last_gemini_checked_at = _utc_now()
            self._save_state()
            return {
                "configured": True,
                "status": "unverified",
                "status_label": "Unverified",
                "checked_at": self._last_gemini_checked_at,
                "error": "Gemini credential verification timed out.",
            }
        except httpx.RequestError as exc:
            self._last_gemini_status = "unverified"
            self._last_gemini_checked_at = _utc_now()
            self._save_state()
            return {
                "configured": True,
                "status": "unverified",
                "status_label": "Unverified",
                "checked_at": self._last_gemini_checked_at,
                "error": self._scrub(f"Could not reach Gemini API: {exc}"),
            }

        self._last_gemini_checked_at = _utc_now()
        if resp.status_code == 200:
            self._last_gemini_status = "valid"
            self._save_state()
            return {
                "configured": True,
                "status": "valid",
                "status_label": "Configured",
                "checked_at": self._last_gemini_checked_at,
                "error": None,
            }
        if resp.status_code in (400, 401, 403):
            self._last_gemini_status = "invalid"
            self._save_state()
            return {
                "configured": True,
                "status": "invalid",
                "status_label": "Invalid",
                "checked_at": self._last_gemini_checked_at,
                "error": f"Gemini API rejected GEMINI_API_KEY (HTTP {resp.status_code}).",
            }
        self._last_gemini_status = "unverified"
        self._save_state()
        return {
            "configured": True,
            "status": "unverified",
            "status_label": "Unverified",
            "checked_at": self._last_gemini_checked_at,
            "error": f"Gemini API returned HTTP {resp.status_code}; could not confirm key validity.",
        }

    def prepare_task_dir(
        self,
        task_root: Path,
        *,
        title: str,
        instruction: str,
        repo_metadata: Optional[Dict[str, Any]] = None,
        readme: str = "",
        source_files: Optional[List[Dict[str, str]]] = None,
        prior_findings: Optional[List[Dict[str, Any]]] = None,
        work_type: str = "repository_intelligence",
    ) -> Path:
        """
        Build a valid `dl1683/irys-stateful-swarms` task folder matching `src/runner.py`
        and `src/ingestion/__init__.py` (`task.json` + `docs/` with supported extensions).
        """
        docs_dir = task_root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)

        task_payload = {
            "title": title[:200],
            "work_type": work_type,
            "instructions": instruction,
            "docs_path": "docs",
            "deliverables": {"report": "analysis.md"},
        }
        (task_root / "task.json").write_text(json.dumps(task_payload, indent=2), encoding="utf-8")

        if repo_metadata:
            (docs_dir / "00_repository_metadata.json").write_text(
                json.dumps(repo_metadata, indent=2), encoding="utf-8"
            )
        if readme.strip():
            (docs_dir / "01_README.md").write_text(readme[:40000], encoding="utf-8")
        if prior_findings:
            (docs_dir / "02_prior_blackboard_findings.json").write_text(
                json.dumps(prior_findings[:80], indent=2), encoding="utf-8"
            )
        for idx, item in enumerate(source_files or [], start=3):
            path = str(item.get("path", f"source_{idx}.txt"))
            content = str(item.get("content", ""))
            fname = _safe_filename(path, idx)
            header = f"# Source file: {path}\n# Language: {item.get('language', 'text')}\n\n"
            (docs_dir / fname).write_text(header + content[:25000], encoding="utf-8")

        return task_root

    async def run_task(
        self,
        *,
        task_id: str,
        title: str,
        instruction: str,
        repo_metadata: Optional[Dict[str, Any]] = None,
        readme: str = "",
        source_files: Optional[List[Dict[str, str]]] = None,
        prior_findings: Optional[List[Dict[str, Any]]] = None,
    ) -> IrysSwarmRunResult:
        """Execute the real `python -m src.cli run <task_dir>` workflow using Gemini."""
        t0 = time.perf_counter()
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", task_id).strip("_") or "repomind_task"

        ok_files, err = self._runtime_files_present()
        if not ok_files:
            self._last_error = err
            self._save_state()
            return IrysSwarmRunResult(
                ok=False,
                status="unavailable",
                task_id=safe_id,
                error=err,
                worker_model=self.worker_model,
                synthesis_model=self.synthesis_model,
                reviewer_model=self.reviewer_model,
            )

        if not self._gemini_api_key:
            msg = "GEMINI_API_KEY is missing in backend/.env. Cannot execute Irys Stateful Swarms with Gemini."
            self._last_gemini_status = "missing"
            self._last_error = msg
            self._save_state()
            return IrysSwarmRunResult(
                ok=False,
                status="missing_key",
                task_id=safe_id,
                error=msg,
                worker_model=self.worker_model,
                synthesis_model=self.synthesis_model,
                reviewer_model=self.reviewer_model,
            )

        # Fast key preflight prevents hanging in upstream 5x retry loop on bad credentials
        key_check = await self.verify_gemini_key()
        if key_check["status"] == "invalid":
            self._last_error = key_check["error"]
            self._save_state()
            return IrysSwarmRunResult(
                ok=False,
                status="invalid_key",
                task_id=safe_id,
                error=key_check["error"],
                worker_model=self.worker_model,
                synthesis_model=self.synthesis_model,
                reviewer_model=self.reviewer_model,
            )

        with tempfile.TemporaryDirectory(prefix="repomind_irys_") as tmp_str:
            tmp_root = Path(tmp_str)
            task_dir = tmp_root / "task" / safe_id
            out_dir = tmp_root / "results"
            self.prepare_task_dir(
                task_dir,
                title=title,
                instruction=instruction,
                repo_metadata=repo_metadata,
                readme=readme,
                source_files=source_files,
                prior_findings=prior_findings,
            )
            cmd = [
                str(self.python_exe),
                "-m",
                "src.cli",
                "run",
                str(task_dir),
                "--output",
                str(out_dir),
                "--worker-model",
                self.worker_model,
                "--synthesis-model",
                self.synthesis_model,
            ]
            try:
                proc = await asyncio.to_thread(
                    self._run_subprocess_sync,
                    cmd,
                    cwd=self.repo_dir,
                    env=self._build_env(),
                    timeout=self.timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                elapsed = round(time.perf_counter() - t0, 2)
                msg = f"Irys Stateful Swarms run timed out after {self.timeout_seconds:.0f}s."
                self._last_error = msg
                self._save_state()
                return IrysSwarmRunResult(
                    ok=False,
                    status="timeout",
                    task_id=safe_id,
                    wall_clock_seconds=elapsed,
                    error=msg,
                    worker_model=self.worker_model,
                    synthesis_model=self.synthesis_model,
                    reviewer_model=self.reviewer_model,
                )
            except OSError as exc:
                msg = self._scrub(f"Failed to launch Irys Stateful Swarms subprocess: {exc}") or "Launch error"
                self._last_error = msg
                self._save_state()
                return IrysSwarmRunResult(
                    ok=False,
                    status="failed",
                    task_id=safe_id,
                    error=msg,
                )

            elapsed = round(time.perf_counter() - t0, 2)
            if proc.returncode != 0:
                stderr_snip = self._scrub((proc.stderr or proc.stdout or "").strip()[:400])
                msg = f"Irys runtime exited with code {proc.returncode}: {stderr_snip}"
                self._last_error = msg
                self._save_state()
                return IrysSwarmRunResult(
                    ok=False,
                    status="failed",
                    task_id=safe_id,
                    wall_clock_seconds=elapsed,
                    error=msg,
                    worker_model=self.worker_model,
                    synthesis_model=self.synthesis_model,
                    reviewer_model=self.reviewer_model,
                )

            run_subdir = out_dir / "task" / safe_id
            report_path = run_subdir / "output" / "analysis.md"
            status_path = run_subdir / "status.json"
            metrics_path = run_subdir / "metrics.json"

            if not report_path.is_file():
                # Fallback search inside out_dir in case task_id path shape varies
                matches = list(out_dir.rglob("analysis.md"))
                report_path = matches[0] if matches else report_path
            if not status_path.is_file():
                matches_s = list(out_dir.rglob("status.json"))
                status_path = matches_s[0] if matches_s else status_path
            if not metrics_path.is_file():
                matches_m = list(out_dir.rglob("metrics.json"))
                metrics_path = matches_m[0] if matches_m else metrics_path

            status_data: Dict[str, Any] = {}
            metrics_data: Dict[str, Any] = {}
            try:
                if status_path.is_file():
                    status_data = json.loads(status_path.read_text(encoding="utf-8-sig"))
                if metrics_path.is_file():
                    metrics_data = json.loads(metrics_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                pass

            report_text = report_path.read_text(encoding="utf-8", errors="replace").strip() if report_path.is_file() else ""
            if not report_text:
                msg = "Irys runtime finished without producing output/analysis.md."
                self._last_error = msg
                self._save_state()
                return IrysSwarmRunResult(
                    ok=False,
                    status="failed",
                    task_id=safe_id,
                    wall_clock_seconds=elapsed,
                    error=msg,
                )

            self._last_success_at = _utc_now()
            self._last_task_id = safe_id
            self._last_error = None
            self._save_state()

            return IrysSwarmRunResult(
                ok=True,
                status="completed",
                task_id=safe_id,
                report_markdown=report_text,
                tokens_used=int(metrics_data.get("total_tokens") or status_data.get("tokens_used") or 0),
                tokens_input=int(metrics_data.get("input_tokens") or status_data.get("tokens_input") or 0),
                tokens_output=int(metrics_data.get("output_tokens") or status_data.get("tokens_output") or 0),
                cost_usd=float(metrics_data.get("cost_total_usd") or status_data.get("cost_usd") or 0.0),
                wall_clock_seconds=float(metrics_data.get("wall_clock_seconds") or elapsed),
                worker_model=self.worker_model,
                synthesis_model=self.synthesis_model,
                reviewer_model=self.reviewer_model,
                mode="real_irys_runtime",
                metadata={
                    "documents_read": metrics_data.get("documents_read"),
                    "cost_by_model": metrics_data.get("cost_by_model", {}),
                },
            )

    async def get_status(self, *, probe: bool = False, verify_gemini: bool = False) -> Dict[str, Any]:
        """Return safe, secret-free runtime & Gemini status for Settings & API endpoints."""
        ok_files, file_err = self._runtime_files_present()
        runtime_probe: Optional[Dict[str, Any]] = None
        if probe and ok_files:
            runtime_probe = await self.probe_runtime()

        gemini_info: Dict[str, Any] = {
            "configured": bool(self._gemini_api_key),
            "status": self._last_gemini_status if self._gemini_api_key else "missing",
            "status_label": (
                "Missing"
                if not self._gemini_api_key
                else {
                    "valid": "Configured",
                    "invalid": "Invalid",
                    "unverified": "Unverified",
                }.get(self._last_gemini_status, "Unverified")
            ),
            "checked_at": self._last_gemini_checked_at,
            "error": None,
        }
        if verify_gemini:
            gemini_info = await self.verify_gemini_key()

        installed = runtime_probe["installed"] if runtime_probe is not None else ok_files
        cli_ready = runtime_probe["cli_ready"] if runtime_probe is not None else False
        gemini_ready = gemini_info["status"] == "valid"

        # Honest status: Connected ONLY when runtime is actually ready AND Gemini key is valid!
        if not self.enabled:
            conn_status: RuntimeStatus = "disabled"
        elif installed and cli_ready and gemini_ready:
            conn_status = "connected"
        else:
            conn_status = "disconnected"

        safe_err = (
            (runtime_probe or {}).get("error")
            or file_err
            or gemini_info.get("error")
            or self._last_error
        )

        return {
            "integration": "irys_stateful_swarms_runtime",
            "official_repo": OFFICIAL_REPO_URL,
            "note": (
                "Self-hosted open-source Irys Stateful Swarms Python runtime powered by Gemini. "
                "This is strictly separate from Hosted Irys AI inference, Blackboard MCP, and Supabase."
            ),
            "enabled": self.enabled,
            "status": conn_status,
            "status_label": "Connected" if conn_status == "connected" else ("Disabled" if conn_status == "disabled" else "Disconnected"),
            "available": bool(installed and cli_ready),
            "initialized": bool(runtime_probe["cli_ready"]) if runtime_probe is not None else False,
            "python_version": runtime_probe.get("python_version") if runtime_probe else None,
            "verified_modules": runtime_probe.get("verified_modules", []) if runtime_probe else [],
            "models": {
                "worker": self.worker_model,
                "synthesis": self.synthesis_model,
                "reviewer": self.reviewer_model,
            },
            "gemini": gemini_info,
            "timeout_seconds": self.timeout_seconds,
            "last_success_at": self._last_success_at,
            "last_task_id": self._last_task_id,
            "error": self._scrub(safe_err),
        }

    async def safe_runtime_test(self) -> Dict[str, Any]:
        """
        Safe end-to-end runtime verification WITHOUT modifying any existing blackboard:
        1. Probes Python 3.12/3.13 + official `src.cli`, `src.runner`, `src.providers.gemini`, `src.swarm` imports.
        2. Builds a temporary task directory and validates `src.ingestion.discover_documents` reads it cleanly.
        3. Verifies `GEMINI_API_KEY` via single-shot official Gemini endpoint (no 150s retry hang).
        Never fabricates a successful LLM run if GEMINI_API_KEY is missing or invalid.
        """
        probe = await self.probe_runtime()
        gemini = await self.verify_gemini_key()

        ingestion_ok = False
        ingestion_docs = 0
        ingestion_err: Optional[str] = None
        if probe["installed"]:
            with tempfile.TemporaryDirectory(prefix="repomind_irys_selftest_") as tmp_str:
                task_dir = Path(tmp_str) / "selftest_task"
                self.prepare_task_dir(
                    task_dir,
                    title="RepoMind Safe Runtime Self-Test",
                    instruction="Verify task folder ingestion.",
                    repo_metadata={"repo": "selftest/check", "purpose": "ingestion_check"},
                    readme="# Self-test\nVerifies official Irys document discovery.",
                    prior_findings=[{"type": "observation", "content": "Self-test finding", "confidence": 1.0}],
                )
                code = (
                    f"import json; from pathlib import Path; "
                    f"from src.ingestion import discover_documents; "
                    f"docs = discover_documents(Path({str(task_dir)!r}), 'docs'); "
                    f"print(json.dumps({{'count': len(docs), 'names': [d.name for d in docs]}}))"
                )
                try:
                    proc = await asyncio.to_thread(
                        self._run_subprocess_sync,
                        [str(self.python_exe), "-c", code],
                        cwd=self.repo_dir,
                        env=self._build_env(),
                        timeout=20.0,
                    )
                    if proc.returncode == 0:
                        info = json.loads((proc.stdout or "{}").strip().splitlines()[-1])
                        ingestion_docs = int(info.get("count") or 0)
                        ingestion_ok = ingestion_docs >= 3
                    else:
                        ingestion_err = self._scrub((proc.stderr or proc.stdout or "").strip()[:300])
                except (subprocess.TimeoutExpired, OSError, ValueError, IndexError) as exc:
                    ingestion_err = self._scrub(str(exc))

        runtime_ready = bool(probe["installed"] and probe["cli_ready"] and ingestion_ok)
        connected = bool(runtime_ready and gemini["status"] == "valid")
        if runtime_ready and connected:
            note = (
                "Runtime imports, task.json schema, and document ingestion passed cleanly; "
                "GEMINI_API_KEY is valid — ready for live `run_task` invocations."
            )
        elif runtime_ready:
            note = (
                "Runtime imports, task.json schema, and document ingestion passed cleanly; "
                f"live Gemini inference is blocked until GEMINI_API_KEY is valid (current status: {gemini['status_label']})."
            )
        else:
            note = (
                f"Irys runtime self-test failed: "
                f"{probe.get('error') or ingestion_err or 'runtime not ready'}."
            )
        return {
            "ok": runtime_ready,
            "connected": connected,
            "status": "connected" if connected else ("runtime_ready_gemini_pending" if runtime_ready else "unavailable"),
            "runtime_probe": probe,
            "ingestion_test": {
                "ok": ingestion_ok,
                "documents_discovered": ingestion_docs,
                "error": ingestion_err,
            },
            "gemini": gemini,
            "real_inference_executed": False,
            "note": note,
        }


_runtime_instance: Optional[IrysSwarmsRuntime] = None


def get_irys_swarms_runtime() -> IrysSwarmsRuntime:
    global _runtime_instance
    if _runtime_instance is None:
        _runtime_instance = IrysSwarmsRuntime()
    return _runtime_instance


def reset_irys_swarms_runtime() -> None:
    global _runtime_instance
    _runtime_instance = None
