"""Host-side ``AF_UNIX`` newline-delimited JSON-RPC bridge.

The Docker sandbox runs with ``--network=none``; sandboxed code reaches upstream
MCP tools exclusively through a Unix domain socket created here on the host.
Every request is checked against the upstream tool allowlist, validated against
the tool's input schema, counted against ``max_tool_calls``, and dispatched with
a per-call timeout.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.types import CallToolResult

_MAX_LINE_BYTES = 4 * 1024 * 1024


def socket_workdir_parent() -> Path:
    """Return the preferred base directory for bridge Unix sockets.

    Docker Desktop on macOS is unreliable at bind-mounting host Unix sockets
    created under ``tempfile.gettempdir()`` (``/var/folders/...``), especially
    when several containers start concurrently. ``/private/tmp`` is a canonical
    shared path and is stable under churn; Linux uses its normal temp dir.
    """
    if sys.platform == "darwin":
        preferred = Path("/private/tmp")
        if preferred.is_dir():
            return preferred
    return Path(tempfile.gettempdir())


class BridgeError(Exception):
    """Structured error returned to sandbox clients as ``ok: false``."""

    def __init__(self, message: str, *, code: str = "bridge_error") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def parse_tool_result(result: CallToolResult) -> Any:
    """Normalize an MCP ``CallToolResult`` into plain JSON-serializable data."""
    if result.isError:
        text = "".join(
            getattr(content, "text", "") for content in result.content
        ).strip()
        raise BridgeError(text or "Upstream tool returned an error", code="tool_error")

    if result.structuredContent is not None:
        if "result" in result.structuredContent:
            return result.structuredContent["result"]
        return result.structuredContent

    texts = [getattr(content, "text", "") for content in result.content]
    if not texts:
        return None
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except (TypeError, json.JSONDecodeError):
            return texts[0]
    parsed: list[Any] = []
    for text in texts:
        try:
            parsed.append(json.loads(text))
        except (TypeError, json.JSONDecodeError):
            parsed.append(text)
    return parsed


class BridgeServer:
    """Owns the host-side Unix socket listener and dispatches calls upstream."""

    def __init__(
        self,
        session: ClientSession,
        allowed_tools: set[str] | frozenset[str],
        schemas: dict[str, dict[str, Any]] | None = None,
        *,
        max_tool_calls: int = 100,
        per_call_timeout: float = 10.0,
        sock_path: Path | None = None,
        socket_path: Path | None = None,
        dispatch_lock: asyncio.Lock | None = None,
    ) -> None:
        if max_tool_calls < 1:
            raise ValueError("max_tool_calls must be >= 1")
        self._session = session
        self._allowed = frozenset(allowed_tools)
        self._schemas = dict(schemas or {})
        self.max_tool_calls = max_tool_calls
        self.per_call_timeout = per_call_timeout
        # Accept both ``sock_path`` and ``socket_path`` for convenience.
        selected = socket_path if socket_path is not None else sock_path
        if selected is None:
            self._owns_dir = True
            self._socket_dir = Path(
                tempfile.mkdtemp(prefix="codemode-bridge-", dir=socket_workdir_parent())
            )
            self._socket_path = self._socket_dir / "mcp.sock"
        else:
            self._owns_dir = False
            self._socket_path = Path(selected)
            self._socket_dir = self._socket_path.parent
            self._socket_dir.mkdir(parents=True, exist_ok=True)
        self._server: asyncio.AbstractServer | None = None
        self._dispatch_lock = dispatch_lock or asyncio.Lock()
        self._attempts = 0
        self._dispatched = 0
        self.calls: list[dict[str, Any]] = []

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    @property
    def sock_path(self) -> Path:
        return self._socket_path

    @property
    def tool_calls_count(self) -> int:
        """Number of tool calls sent upstream after passing bridge guardrails."""
        return self._dispatched

    @property
    def attempts(self) -> int:
        """Total well-formed bridge requests, including rejected ones."""
        return self._attempts

    @property
    def call_log(self) -> list[dict[str, Any]]:
        """Tool calls that passed guardrails and were sent upstream (in order)."""
        return self.calls

    async def start(self) -> Path:
        """Start listening on the Unix domain socket and return its path."""
        if self._server is not None:
            return self._socket_path
        if self._socket_path.exists():
            self._socket_path.unlink()
        os.chmod(self._socket_dir, 0o755)
        self._server = await asyncio.start_unix_server(
            self._handle_connection,
            path=str(self._socket_path),
            limit=_MAX_LINE_BYTES,
        )
        # The container runs as uid 65534; make the socket connectable.
        os.chmod(self._socket_path, 0o666)
        return self._socket_path

    async def close(self) -> None:
        """Stop accepting requests and remove the socket (and temp dir if owned)."""
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(server.wait_closed(), timeout=2.0)
        if self._socket_path.exists():
            with contextlib.suppress(OSError):
                self._socket_path.unlink()
        if self._owns_dir:
            shutil.rmtree(self._socket_dir, ignore_errors=True)

    async def __aenter__(self) -> BridgeServer:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Request handling
    # ------------------------------------------------------------------

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            while True:
                try:
                    line = await reader.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    await self._send_error(writer, None, "Request line too large", "bad_request")
                    # Discard the rest of the oversized line before closing. Closing a
                    # Unix socket with unread inbound bytes can make Linux send RST,
                    # which discards our response before the client can read it.
                    await self._discard_oversized_request(reader)
                    break
                if not line:
                    break
                response = await self._handle_line(line)
                await self._write_json(writer, response)
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except (ConnectionError, OSError, asyncio.CancelledError):
                pass

    async def _send_error(
        self,
        writer: asyncio.StreamWriter,
        request_id: Any,
        message: str,
        code: str,
    ) -> None:
        await self._write_json(
            writer,
            {"id": request_id, "ok": False, "error": message, "code": code},
        )

    async def _discard_oversized_request(
        self,
        reader: asyncio.StreamReader,
        *,
        timeout: float = 2.0,
    ) -> None:
        """Consume the remainder of an over-limit line so close() is graceful."""

        async def _discard() -> None:
            while True:
                chunk = await reader.read(64 * 1024)
                if not chunk or b"\n" in chunk:
                    return

        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await asyncio.wait_for(_discard(), timeout=timeout)

    async def _write_json(self, writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        writer.write(data)
        await writer.drain()

    async def _handle_line(self, line: bytes) -> dict[str, Any]:
        request_id: Any = None
        try:
            try:
                request = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                return {
                    "id": None,
                    "ok": False,
                    "error": f"Malformed JSON request: {exc}",
                    "code": "bad_request",
                }
            if not isinstance(request, dict):
                return {
                    "id": None,
                    "ok": False,
                    "error": "Request must be a JSON object",
                    "code": "bad_request",
                }
            request_id = request.get("id")
            tool = request.get("tool")
            args = request.get("args", {})
            if not isinstance(tool, str) or not tool:
                return {
                    "id": request_id,
                    "ok": False,
                    "error": "Request field 'tool' must be a non-empty string",
                    "code": "bad_request",
                }
            if args is None:
                args = {}
            if not isinstance(args, dict):
                return {
                    "id": request_id,
                    "ok": False,
                    "error": "Request field 'args' must be a JSON object",
                    "code": "bad_request",
                }

            self._attempts += 1
            try:
                result = await self._dispatch(tool, args)
            except BridgeError as exc:
                return {
                    "id": request_id,
                    "ok": False,
                    "error": exc.message,
                    "code": exc.code,
                }
            return {"id": request_id, "ok": True, "result": result}
        except Exception as exc:  # pragma: no cover - defensive last resort
            return {
                "id": request_id,
                "ok": False,
                "error": f"Bridge internal error: {exc}",
                "code": "internal_error",
            }

    async def _dispatch(self, tool: str, args: dict[str, Any]) -> Any:
        if self._attempts > self.max_tool_calls:
            raise BridgeError(
                f"Tool call limit exceeded: maximum {self.max_tool_calls} calls per execute_code",
                code="call_limit_exceeded",
            )
        if tool not in self._allowed:
            raise BridgeError(
                f"Tool '{tool}' is not allowed: not present in upstream tools/list",
                code="tool_not_allowed",
            )
        self._validate_args(tool, args)
        # Every call that passes guardrails and is sent upstream counts, even if
        # the upstream tool returns an error, times out, or raises.
        self._dispatched += 1
        self.calls.append({"tool": tool, "args": args})

        async with self._dispatch_lock:
            try:
                result = await asyncio.wait_for(
                    self._session.call_tool(tool, args),
                    timeout=self.per_call_timeout,
                )
            except TimeoutError as exc:
                raise BridgeError(
                    f"Tool '{tool}' timed out after {self.per_call_timeout:g}s",
                    code="tool_timeout",
                ) from exc
            except BridgeError:
                raise
            except Exception as exc:
                raise BridgeError(
                    f"Tool '{tool}' failed: {exc}",
                    code="tool_error",
                ) from exc

        return parse_tool_result(result)

    def _validate_args(self, tool: str, args: dict[str, Any]) -> None:
        schema = self._schemas.get(tool)
        if not isinstance(schema, dict):
            return
        properties = schema.get("properties")
        required = schema.get("required") or []
        if isinstance(properties, dict):
            unknown = sorted(key for key in args if key not in properties)
            if unknown:
                raise BridgeError(
                    f"Invalid arguments for '{tool}': unknown parameter(s) {', '.join(unknown)}",
                    code="invalid_arguments",
                )
        if isinstance(required, list):
            missing = [name for name in required if name not in args]
            if missing:
                raise BridgeError(
                    f"Invalid arguments for '{tool}': missing required parameter(s) "
                    f"{', '.join(str(name) for name in missing)}",
                    code="invalid_arguments",
                )
