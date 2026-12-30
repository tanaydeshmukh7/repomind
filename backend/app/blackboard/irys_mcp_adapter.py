from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Protocol

from app.blackboard.base import BlackboardAdapter, BlackboardError
from app.blackboard.models import (
    AdapterHealth,
    AddEntriesResult,
    AddSignalResult,
    Blackboard,
    BlackboardListItem,
    ConvergenceReport,
    Document,
    DocumentSearchHit,
    Entry,
    EntryInput,
    EntrySearchHit,
    IterateResult,
    OperatingMode,
    SearchResult,
    Signal,
    SignalPriority,
    SignalType,
    SnapshotInfo,
    SynthesisPacket,
)
from app.irys_adapter import scrub_sensitive

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2024-11-05"


class McpTransport(Protocol):
    """Minimal protocol for dependency-injected MCP client transports."""

    transport_name: str

    async def start(self) -> None: ...

    async def list_tools(self) -> List[Dict[str, Any]]: ...

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]: ...

    async def close(self) -> None: ...


class StdioMcpTransport:
    """
    Genuine MCP stdio client speaking newline-delimited JSON-RPC 2.0 over stdin/stdout.

    NOTE: `BLACKBOARD_MCP_OUTPUT=json` controls tool *response payload* formatting only;
    transport framing is strictly UTF-8 newline-delimited JSON-RPC 2.0 lines per the
    MCP StdioServerTransport specification.
    """

    transport_name = "stdio_jsonrpc"

    def __init__(
        self,
        command: str = "npx",
        args: Optional[List[str]] = None,
        *,
        cwd: Optional[Path] = None,
        env_overrides: Optional[Dict[str, str]] = None,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.4,
    ) -> None:
        self.command = command
        self.args = list(args) if args is not None else ["--yes", "@iqidis/blackboard-mcp"]
        self.cwd = Path(cwd) if cwd else None
        self.env_overrides = dict(env_overrides or {})
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = max(0.05, backoff_seconds)

        self._proc: Optional[asyncio.subprocess.Process] = None
        self._sync_proc: Optional[subprocess.Popen[bytes]] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stderr_lines: Deque[str] = deque(maxlen=50)
        self._stderr_task: Optional[asyncio.Task[None]] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._req_id: int = 0
        self._lock = asyncio.Lock()
        self._initialized: bool = False

    def _resolve_command(self) -> str:
        resolved = shutil.which(self.command)
        if not resolved:
            raise BlackboardError(
                f"MCP command '{self.command}' not found on PATH. Install Node.js >=18 and ensure '{self.command}' is available.",
                code="command_not_found",
                retryable=False,
            )
        return resolved

    def _build_env(self) -> Dict[str, str]:
        env = os.environ.copy()
        # Request machine-readable JSON tool payloads (transport remains newline-delimited JSON-RPC)
        env["BLACKBOARD_MCP_OUTPUT"] = "json"
        if self.cwd is not None:
            env["CLAUDE_PROJECT_DIR"] = str(self.cwd)
        env.update(self.env_overrides)
        return env

    async def _drain_stderr(self) -> None:
        if not self._proc or not self._proc.stderr:
            return
        try:
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_lines.append(scrub_sensitive(text))
        except (OSError, asyncio.CancelledError):
            pass

    def _stderr_summary(self) -> str:
        if not self._stderr_lines:
            return ""
        return " | ".join(list(self._stderr_lines)[-5:])

    def _drain_stderr_sync(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.stderr is None:
            return
        try:
            while True:
                line = proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_lines.append(scrub_sensitive(text))
        except (OSError, ValueError):
            pass

    @staticmethod
    def _write_sync(proc: subprocess.Popen[bytes], line: bytes) -> None:
        if proc.stdin is None:
            raise OSError("MCP stdio stdin pipe is closed.")
        proc.stdin.write(line)
        proc.stdin.flush()

    def _is_process_alive(self) -> bool:
        if self._proc is not None:
            return self._proc.returncode is None
        if self._sync_proc is not None:
            return self._sync_proc.poll() is None
        return False

    def _process_returncode(self) -> Optional[int]:
        if self._proc is not None:
            return self._proc.returncode
        if self._sync_proc is not None:
            return self._sync_proc.poll()
        return None

    async def _write_message(self, payload: Dict[str, Any]) -> None:
        if (not self._proc or not self._proc.stdin) and (not self._sync_proc or not self._sync_proc.stdin):
            raise BlackboardError("MCP stdio process is not running.", code="transport_closed", retryable=True)
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            if self._proc is not None and self._proc.stdin is not None:
                self._proc.stdin.write(line)
                await self._proc.stdin.drain()
            elif self._sync_proc is not None:
                await asyncio.to_thread(self._write_sync, self._sync_proc, line)
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError) as exc:
            raise BlackboardError(
                f"Failed writing to MCP stdio process: {exc}",
                code="transport_closed",
                retryable=True,
            ) from exc

    async def _read_response(self, expected_id: int) -> Dict[str, Any]:
        if (not self._proc or not self._proc.stdout) and (not self._sync_proc or not self._sync_proc.stdout):
            raise BlackboardError("MCP stdio process is not running.", code="transport_closed", retryable=True)
        while True:
            try:
                if self._proc is not None and self._proc.stdout is not None:
                    raw_line = await asyncio.wait_for(
                        self._proc.stdout.readline(),
                        timeout=self.timeout_seconds,
                    )
                elif self._sync_proc is not None and self._sync_proc.stdout is not None:
                    raw_line = await asyncio.wait_for(
                        asyncio.to_thread(self._sync_proc.stdout.readline),
                        timeout=self.timeout_seconds,
                    )
                else:
                    raise BlackboardError("MCP stdio process is not running.", code="transport_closed", retryable=True)
            except asyncio.TimeoutError as exc:
                stderr_note = self._stderr_summary()
                raise BlackboardError(
                    f"MCP stdio request timed out after {self.timeout_seconds:.1f}s."
                    + (f" stderr: {stderr_note}" if stderr_note else ""),
                    code="timeout",
                    retryable=True,
                ) from exc
            except (OSError, ValueError) as exc:
                stderr_note = self._stderr_summary()
                raise BlackboardError(
                    f"MCP stdio stdout read failed: {exc}"
                    + (f" stderr: {stderr_note}" if stderr_note else ""),
                    code="transport_closed",
                    retryable=True,
                ) from exc

            if not raw_line:
                stderr_note = self._stderr_summary()
                rc = self._process_returncode()
                raise BlackboardError(
                    f"MCP stdio server closed stdout unexpectedly (exit={rc})."
                    + (f" stderr: {stderr_note}" if stderr_note else ""),
                    code="transport_closed",
                    retryable=True,
                )

            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError as exc:
                logger.debug("Skipping non-JSON stdout line from MCP server: %s", text[:120])
                continue

            if not isinstance(msg, dict):
                continue
            # Ignore notifications (no id) while awaiting response
            if "id" not in msg:
                continue
            if msg.get("id") != expected_id:
                continue
            if "error" in msg and msg["error"]:
                err_obj = msg["error"]
                err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
                raise BlackboardError(
                    scrub_sensitive(f"MCP JSON-RPC error: {err_msg}"),
                    code="rpc_error",
                    retryable=False,
                )
            return msg.get("result") or {}

    async def _request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self._req_id += 1
        req_id = self._req_id
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        await self._write_message(payload)
        return await self._read_response(req_id)

    async def start(self) -> None:
        current_loop = asyncio.get_running_loop()
        if self._loop is not None and self._loop is not current_loop:
            # Subprocess pipes cannot cross closed/different event loops — recreate cleanly
            self._proc = None
            self._stderr_task = None
            if self._sync_proc is not None:
                self._terminate_sync_proc_blocking(self._sync_proc)
                self._sync_proc = None
            self._stderr_thread = None
            self._initialized = False
            self._lock = asyncio.Lock()
        async with self._lock:
            if (
                self._initialized
                and self._is_process_alive()
                and self._loop is current_loop
            ):
                return
            last_err: Optional[BlackboardError] = None
            attempts = self.max_retries + 1
            for attempt in range(1, attempts + 1):
                try:
                    await self._close_unlocked()
                    cmd = self._resolve_command()
                    if self.cwd is not None:
                        self.cwd.mkdir(parents=True, exist_ok=True)
                    self._loop = current_loop
                    self._stderr_lines.clear()
                    env = self._build_env()
                    cwd_str = str(self.cwd) if self.cwd else None
                    try:
                        self._proc = await asyncio.create_subprocess_exec(
                            cmd,
                            *self.args,
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            cwd=cwd_str,
                            env=env,
                        )
                        self._stderr_task = asyncio.create_task(self._drain_stderr())
                    except NotImplementedError:
                        # Windows SelectorEventLoop (e.g. `uvicorn --reload`) does not implement
                        # asyncio.create_subprocess_exec; fall back to threaded subprocess.Popen.
                        logger.info(
                            "Event loop %s lacks async subprocess support; using threaded stdio fallback.",
                            type(current_loop).__name__,
                        )
                        self._sync_proc = subprocess.Popen(
                            [cmd, *self.args],
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            cwd=cwd_str,
                            env=env,
                            bufsize=0,
                        )
                        self._stderr_thread = threading.Thread(
                            target=self._drain_stderr_sync,
                            args=(self._sync_proc,),
                            name="mcp-stderr-drain",
                            daemon=True,
                        )
                        self._stderr_thread.start()

                    await self._request(
                        "initialize",
                        {
                            "protocolVersion": MCP_PROTOCOL_VERSION,
                            "capabilities": {},
                            "clientInfo": {"name": "repomind-backend", "version": "1.0.0"},
                        },
                    )
                    await self._write_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
                    self._initialized = True
                    return
                except BlackboardError as exc:
                    last_err = exc
                    await self._close_unlocked()
                    if not exc.retryable or attempt >= attempts:
                        raise
                    await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)))
                except OSError as exc:
                    last_err = BlackboardError(
                        scrub_sensitive(f"Failed to start MCP server process: {exc}"),
                        code="startup_failed",
                        retryable=attempt < attempts,
                    )
                    await self._close_unlocked()
                    if attempt >= attempts:
                        raise last_err from exc
                    await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)))
            if last_err:
                raise last_err

    async def list_tools(self) -> List[Dict[str, Any]]:
        await self.start()
        async with self._lock:
            result = await self._request("tools/list", {})
        tools = result.get("tools")
        return tools if isinstance(tools, list) else []

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        last_err: Optional[BlackboardError] = None
        attempts = self.max_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                await self.start()
                async with self._lock:
                    result = await self._request(
                        "tools/call",
                        {"name": name, "arguments": arguments},
                    )
                if result.get("isError"):
                    content_text = self._extract_text(result)
                    raise BlackboardError(
                        scrub_sensitive(f"MCP tool '{name}' failed: {content_text}"),
                        code="tool_error",
                        retryable=False,
                    )
                text = self._extract_text(result)
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise BlackboardError(
                        f"MCP tool '{name}' returned non-JSON payload (expected BLACKBOARD_MCP_OUTPUT=json).",
                        code="malformed_response",
                        retryable=False,
                    ) from exc
                if not isinstance(parsed, dict):
                    raise BlackboardError(
                        f"MCP tool '{name}' returned unexpected JSON type ({type(parsed).__name__}).",
                        code="malformed_response",
                        retryable=False,
                    )
                if "error" in parsed and len(parsed) == 1:
                    err_msg = str(parsed["error"])
                    code = "not_found" if "not found" in err_msg.lower() else "tool_error"
                    raise BlackboardError(scrub_sensitive(err_msg), code=code, retryable=False)
                return parsed
            except BlackboardError as exc:
                last_err = exc
                if exc.retryable:
                    async with self._lock:
                        await self._close_unlocked()
                if not exc.retryable or attempt >= attempts:
                    raise
                await asyncio.sleep(self.backoff_seconds * (2 ** (attempt - 1)))
        raise last_err or BlackboardError(f"MCP tool '{name}' failed.", code="tool_error")

    @staticmethod
    def _extract_text(result: Dict[str, Any]) -> str:
        content = result.get("content") or []
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts).strip()

    @staticmethod
    def _terminate_sync_proc_blocking(proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
        except (ProcessLookupError, OSError, subprocess.TimeoutExpired):
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream and not stream.closed:
                    stream.close()
            except OSError:
                pass

    async def _close_unlocked(self) -> None:
        self._initialized = False
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except (asyncio.CancelledError, OSError):
                pass
            self._stderr_task = None
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=3.0)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
            except (ProcessLookupError, OSError):
                pass
        if self._sync_proc is not None:
            sync_proc = self._sync_proc
            self._sync_proc = None
            await asyncio.to_thread(self._terminate_sync_proc_blocking, sync_proc)
        if self._stderr_thread is not None:
            thread = self._stderr_thread
            self._stderr_thread = None
            await asyncio.to_thread(thread.join, 1.0)

    async def close(self) -> None:
        async with self._lock:
            await self._close_unlocked()


class IrysMcpAdapter(BlackboardAdapter):
    """
    Unified adapter communicating with @iqidis/blackboard-mcp over genuine stdio
    JSON-RPC 2.0 in local mode, while honestly reporting `pending_remote_transport`
    in deployed mode when no verified remote transport is configured.
    """

    name = "irys_mcp"

    def __init__(
        self,
        *,
        mode: OperatingMode = "local",
        transport: Optional[McpTransport] = None,
        command: str = "npx",
        args: Optional[List[str]] = None,
        project_dir: Optional[Path] = None,
        remote_transport_url: Optional[str] = None,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
    ) -> None:
        self.mode: OperatingMode = mode
        self.remote_transport_url = (remote_transport_url or "").strip()
        self.project_dir = Path(project_dir) if project_dir else None
        self._transport: Optional[McpTransport] = transport
        if self._transport is None and mode == "local":
            self._transport = StdioMcpTransport(
                command=command,
                args=args,
                cwd=self.project_dir,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
        self.transport = self._transport.transport_name if self._transport else "pending_remote_transport"

    def _require_transport(self) -> McpTransport:
        if self.mode == "deployed" and not self.remote_transport_url:
            raise BlackboardError(
                "Deployed Blackboard MCP integration is pending_remote_transport: "
                "@iqidis/blackboard-mcp@0.2.4 supports stdio only and no verified remote transport is configured.",
                code="pending_remote_transport",
                retryable=False,
            )
        if self._transport is None:
            raise BlackboardError(
                "No MCP transport is configured for IrysMcpAdapter.",
                code="pending_remote_transport",
                retryable=False,
            )
        return self._transport

    async def health(self) -> AdapterHealth:
        if self.mode == "deployed" and not self.remote_transport_url:
            return AdapterHealth(
                adapter=self.name,
                mode="deployed",
                available=False,
                connected=False,
                status="pending_remote_transport",
                transport="none",
                deployment_status="pending_remote_transport",
                tool_count=0,
                error=(
                    "@iqidis/blackboard-mcp@0.2.4 supports StdioServerTransport only. "
                    "A verified remote transport (or Node.js sidecar + persistent disk) is required for deployed mode."
                ),
            )
        if self._transport is None:
            return AdapterHealth(
                adapter=self.name,
                mode=self.mode,
                available=False,
                connected=False,
                status="disconnected",
                transport="none",
                deployment_status="unavailable",
                error="No MCP transport configured.",
            )
        try:
            tools = await self._transport.list_tools()
            tool_names = [str(t.get("name", "")) for t in tools if isinstance(t, dict)]
            return AdapterHealth(
                adapter=self.name,
                mode=self.mode,
                available=True,
                connected=True,
                status="connected",
                transport=self._transport.transport_name,
                deployment_status="connected_remote" if self.mode == "deployed" else "ready_local",
                tool_count=len(tool_names),
                details={
                    "tools": tool_names,
                    "project_dir": str(self.project_dir) if self.project_dir else None,
                    "output_mode": "json",
                },
            )
        except BlackboardError as exc:
            return AdapterHealth(
                adapter=self.name,
                mode=self.mode,
                available=False,
                connected=False,
                status="error",
                transport=self._transport.transport_name,
                deployment_status="pending_remote_transport" if self.mode == "deployed" else "unavailable",
                error=scrub_sensitive(exc.message),
            )

    async def list_blackboards(self) -> List[BlackboardListItem]:
        transport = self._require_transport()
        data = await transport.call_tool("bb_list", {})
        items: List[BlackboardListItem] = []
        for raw in data.get("blackboards", []):
            if not isinstance(raw, dict):
                continue
            items.append(
                BlackboardListItem(
                    blackboard_id=str(raw.get("blackboard_id", "")),
                    task=str(raw.get("task", "")),
                    entries=int(raw.get("entries") or 0),
                    open_signals=int(raw.get("open_signals") or 0),
                    documents=list(raw.get("documents") or []),
                    entry_types=dict(raw.get("entry_types") or {}),
                    iteration=int(raw.get("iteration") or 0),
                    updated_at=str(raw.get("updated_at") or ""),
                    adapter=self.name,
                    is_legacy=False,
                )
            )
        return items

    async def create_blackboard(
        self,
        task: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Blackboard:
        transport = self._require_transport()
        args: Dict[str, Any] = {"task": task}
        if metadata:
            args["metadata"] = json.dumps(metadata)
        data = await transport.call_tool("bb_create", args)
        return Blackboard(
            id=str(data.get("blackboard_id", "")),
            task=str(data.get("task", task)),
            metadata=dict(metadata or {}),
            iteration=int((data.get("summary") or {}).get("iteration") or 0),
            adapter=self.name,
            summary=dict(data.get("summary") or {}),
        )

    async def get_state(
        self,
        blackboard_id: str,
        *,
        entry_status: str = "active,disputed",
        max_entries: int = 100,
    ) -> Blackboard:
        transport = self._require_transport()
        data = await transport.call_tool(
            "bb_get_state",
            {
                "blackboard_id": blackboard_id,
                "entry_status": entry_status,
                "max_entries": max_entries,
            },
        )
        summary = dict(data.get("summary") or {})
        return Blackboard(
            id=str(data.get("blackboard_id", blackboard_id)),
            task=str(data.get("task", "")),
            iteration=int(summary.get("iteration") or 0),
            entries=[Entry.from_mcp_dict(e) for e in data.get("entries", []) if isinstance(e, dict)],
            signals=[Signal.from_mcp_dict(s) for s in data.get("signals", []) if isinstance(s, dict)],
            documents=[Document.from_mcp_dict(d) for d in data.get("documents", []) if isinstance(d, dict)],
            adapter=self.name,
            summary=summary,
        )

    async def add_document(
        self,
        blackboard_id: str,
        name: str,
        text: str,
        sections: Optional[List[str]] = None,
    ) -> Document:
        transport = self._require_transport()
        args: Dict[str, Any] = {"blackboard_id": blackboard_id, "name": name, "text": text}
        if sections:
            args["sections"] = list(sections)
        data = await transport.call_tool("bb_add_document", args)
        return Document(
            id=str(data.get("doc_id", "")),
            name=str(data.get("name", name)),
            text=text,
            text_length=int(data.get("text_length") or len(text)),
            sections=list(data.get("sections") or []),
            sections_read=[],
            read_status="unread",
        )

    async def add_entries(
        self,
        blackboard_id: str,
        entries: List[EntryInput],
        *,
        worker_id: str = "agent",
    ) -> AddEntriesResult:
        transport = self._require_transport()
        data = await transport.call_tool(
            "bb_add_entries",
            {
                "blackboard_id": blackboard_id,
                "entries": [e.to_mcp_dict() for e in entries],
                "worker_id": worker_id,
            },
        )
        return AddEntriesResult(
            created_entries=[Entry.from_mcp_dict(e) for e in data.get("created_entries", []) if isinstance(e, dict)],
            new_signals=[Signal.from_mcp_dict(s) for s in data.get("new_signals", []) if isinstance(s, dict)],
            summary=dict(data.get("summary") or {}),
        )

    async def add_signal(
        self,
        blackboard_id: str,
        signal_type: SignalType,
        content: str,
        *,
        priority: SignalPriority = "medium",
        origin_entry: Optional[str] = None,
    ) -> AddSignalResult:
        transport = self._require_transport()
        args: Dict[str, Any] = {
            "blackboard_id": blackboard_id,
            "signal_type": signal_type,
            "content": content,
            "priority": priority,
        }
        if origin_entry:
            args["origin_entry"] = origin_entry
        data = await transport.call_tool("bb_add_signal", args)
        sig_raw = data.get("signal")
        return AddSignalResult(
            signal=Signal.from_mcp_dict(sig_raw) if isinstance(sig_raw, dict) else None,
            deduped=bool(data.get("deduped", False)),
            summary=dict(data.get("summary") or {}),
        )

    async def search(
        self,
        blackboard_id: str,
        query: str,
        *,
        max_results: int = 20,
        context_chars: int = 500,
    ) -> SearchResult:
        transport = self._require_transport()
        data = await transport.call_tool(
            "bb_search",
            {
                "blackboard_id": blackboard_id,
                "query": query,
                "max_results": max_results,
                "context_chars": context_chars,
            },
        )
        doc_hits = [
            DocumentSearchHit(
                doc_id=str(d.get("doc_id", "")),
                name=str(d.get("name", "")),
                start=int(d.get("start") or 0),
                end=int(d.get("end") or 0),
                snippet=str(d.get("snippet", "")),
            )
            for d in data.get("document_results", [])
            if isinstance(d, dict)
        ]
        entry_hits = [
            EntrySearchHit(
                entry_id=str(e.get("entry_id", "")),
                type=e.get("type", "observation"),  # type: ignore[arg-type]
                content=str(e.get("content", "")),
                confidence=float(e.get("confidence", 0.7)),
                status=e.get("status", "active"),  # type: ignore[arg-type]
            )
            for e in data.get("entry_results", [])
            if isinstance(e, dict)
        ]
        return SearchResult(
            query=str(data.get("query", query)),
            document_results=doc_hits,
            entry_results=entry_hits,
            total_documents=int(data.get("total_documents") or len(doc_hits)),
            total_entries=int(data.get("total_entries") or len(entry_hits)),
        )

    async def synthesis(self, blackboard_id: str) -> SynthesisPacket:
        transport = self._require_transport()
        data = await transport.call_tool("bb_synthesis", {"blackboard_id": blackboard_id})
        return SynthesisPacket(
            task=str(data.get("task", "")),
            must_include_entries=[Entry.from_mcp_dict(e) for e in data.get("must_include_entries", []) if isinstance(e, dict)],
            disputed_entries=[Entry.from_mcp_dict(e) for e in data.get("disputed_entries", []) if isinstance(e, dict)],
            open_signals=[Signal.from_mcp_dict(s) for s in data.get("open_signals", []) if isinstance(s, dict)],
            documents=[{"name": str(d.get("name", "")), "read_status": str(d.get("read_status", "unread"))} for d in data.get("documents", []) if isinstance(d, dict)],
            summary=dict(data.get("summary") or {}),
        )

    async def convergence(self, blackboard_id: str) -> ConvergenceReport:
        transport = self._require_transport()
        data = await transport.call_tool("bb_convergence", {"blackboard_id": blackboard_id})
        return ConvergenceReport(
            converged=bool(data.get("converged", False)),
            blockers=[str(b) for b in data.get("blockers", [])],
            critical_signals=[Signal.from_mcp_dict(s) for s in data.get("critical_signals", []) if isinstance(s, dict)],
            high_signals=[Signal.from_mcp_dict(s) for s in data.get("high_signals", []) if isinstance(s, dict)],
            disputed_entries=[Entry.from_mcp_dict(e) for e in data.get("disputed_entries", []) if isinstance(e, dict)],
            unread_documents=[Document.from_mcp_dict(d) for d in data.get("unread_documents", []) if isinstance(d, dict)],
            partially_read_documents=[Document.from_mcp_dict(d) for d in data.get("partially_read_documents", []) if isinstance(d, dict)],
            summary=dict(data.get("summary") or {}),
        )

    async def snapshot(
        self,
        blackboard_id: str,
        *,
        label: Optional[str] = None,
    ) -> SnapshotInfo:
        transport = self._require_transport()
        args: Dict[str, Any] = {"blackboard_id": blackboard_id}
        if label:
            args["label"] = label
        data = await transport.call_tool("bb_snapshot", args)
        return SnapshotInfo(
            path=str(data.get("path", "")),
            blackboard_id=blackboard_id,
            label=label,
            summary=dict(data.get("summary") or {}),
        )

    async def mark_read(
        self,
        blackboard_id: str,
        doc_id: str,
        sections: Optional[List[str]] = None,
    ) -> Document:
        transport = self._require_transport()
        args: Dict[str, Any] = {"blackboard_id": blackboard_id, "doc_id": doc_id}
        if sections is not None:
            args["sections"] = list(sections)
        data = await transport.call_tool("bb_mark_read", args)
        return Document(
            id=str(data.get("doc_id", doc_id)),
            name="",
            sections_read=list(data.get("sections_read") or []),
            read_status=data.get("read_status", "fully_read"),  # type: ignore[arg-type]
        )

    async def iterate(
        self,
        blackboard_id: str,
        *,
        expire_stale: bool = True,
    ) -> IterateResult:
        transport = self._require_transport()
        data = await transport.call_tool(
            "bb_iterate",
            {"blackboard_id": blackboard_id, "expire_stale": expire_stale},
        )
        return IterateResult(
            iteration=int(data.get("iteration") or 0),
            expired_signals=[Signal.from_mcp_dict(s) for s in data.get("expired_signals", []) if isinstance(s, dict)],
            summary=dict(data.get("summary") or {}),
        )

    async def close(self) -> None:
        if self._transport is not None:
            await self._transport.close()
