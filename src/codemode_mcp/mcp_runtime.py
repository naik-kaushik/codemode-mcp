#!/usr/bin/env python3
"""Self-contained runtime injected read-only into the Docker sandbox.

Reads the user's Python code from stdin, exposes a global ``mcp`` helper backed
by the host-side Unix socket bridge, captures stdout/stderr/tracebacks, and
emits a single JSON result envelope on its real stdout.
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import socket
import sys
import time
import traceback

SOCKET_PATH = os.environ.get("MCP_SOCKET_PATH", "/run/mcp.sock")
RESULT_MARKER = "__CODEMODE_RESULT__"
_RETRYABLE_CONNECT_ERRNOS = frozenset(
    {errno.ENOENT, errno.ECONNREFUSED, errno.EACCES, errno.EAGAIN}
)


class MCPToolError(RuntimeError):
    """Raised when the host bridge reports ``ok: false`` for a tool call."""

    def __init__(self, tool: str, message: str, code: str = "tool_error") -> None:
        super().__init__(message)
        self.tool = tool
        self.code = code


class MCPClient:
    """Newline-delimited JSON client over one persistent Unix socket connection."""

    def __init__(
        self,
        socket_path: str = SOCKET_PATH,
        connect_retry_seconds: float = 2.0,
    ) -> None:
        self._socket_path = socket_path
        self._connect_retry_seconds = connect_retry_seconds
        self._next_id = 0
        self._sock: socket.socket | None = None
        self._buffer = b""

    def _close(self) -> None:
        sock = self._sock
        self._sock = None
        self._buffer = b""
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()

    def _ensure_socket(self) -> socket.socket:
        if self._sock is not None:
            return self._sock
        deadline = time.monotonic() + self._connect_retry_seconds
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(30.0)
            try:
                sock.connect(self._socket_path)
                self._sock = sock
                self._buffer = b""
                return sock
            except OSError as exc:
                with contextlib.suppress(OSError):
                    sock.close()
                if exc.errno not in _RETRYABLE_CONNECT_ERRNOS or time.monotonic() >= deadline:
                    raise RuntimeError(f"MCP bridge connection failed: {exc}") from exc
                time.sleep(0.05)

    def call(self, tool_name: str, arguments: dict | None = None, **kwargs) -> object:
        if not isinstance(tool_name, str) or not tool_name:
            raise ValueError("tool_name must be a non-empty string")
        args: dict = {}
        if arguments is not None:
            if not isinstance(arguments, dict):
                raise TypeError("arguments must be a dict")
            args.update(arguments)
        args.update(kwargs)

        self._next_id += 1
        request_id = self._next_id
        request = {"id": request_id, "tool": tool_name, "args": args}
        line = (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")

        try:
            sock = self._ensure_socket()
        except RuntimeError:
            raise
        except OSError as exc:  # pragma: no cover - _ensure_socket wraps errors
            raise RuntimeError(f"MCP bridge connection failed: {exc}") from exc

        try:
            sock.sendall(line)
            while b"\n" not in self._buffer:
                chunk = sock.recv(65536)
                if not chunk:
                    self._close()
                    raise RuntimeError("MCP bridge closed the connection without a response")
                self._buffer += chunk
            raw, self._buffer = self._buffer.split(b"\n", 1)
        except OSError as exc:
            self._close()
            raise RuntimeError(f"MCP bridge connection failed: {exc}") from exc

        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"MCP bridge returned invalid JSON: {exc}") from exc

        if response.get("id") not in (None, request_id):
            raise RuntimeError("MCP bridge response id mismatch")
        if not response.get("ok"):
            raise MCPToolError(
                tool_name,
                str(response.get("error", f"Tool '{tool_name}' failed")),
                str(response.get("code", "tool_error")),
            )
        return response.get("result")

    def __getattr__(self, tool_name: str):
        if tool_name.startswith("_"):
            raise AttributeError(tool_name)

        def _tool(**kwargs):
            return self.call(tool_name, **kwargs)

        _tool.__name__ = tool_name
        return _tool


mcp = MCPClient()


def _build_envelope(exit_code: int, stdout: str, stderr: str) -> str:
    payload = {"exit_code": exit_code, "stdout": stdout, "stderr": stderr}
    return RESULT_MARKER + json.dumps(payload, ensure_ascii=False, default=str)


def main() -> None:
    code = sys.stdin.read()
    out_buffer = io.StringIO()
    err_buffer = io.StringIO()
    exit_code = 0
    namespace = {
        "__name__": "__main__",
        "__builtins__": __builtins__,
        "mcp": mcp,
        "MCPToolError": MCPToolError,
    }
    try:
        compiled = compile(code, "<execute_code>", "exec")
        with contextlib.redirect_stdout(out_buffer), contextlib.redirect_stderr(err_buffer):
            exec(compiled, namespace, namespace)
    except SystemExit as exc:
        if exc.code is None:
            exit_code = 0
        elif isinstance(exc.code, int):
            exit_code = exc.code
        else:
            print(exc.code, file=err_buffer)
            exit_code = 1
    except BaseException:
        exit_code = 1
        traceback.print_exc(file=err_buffer)
    finally:
        mcp._close()

    envelope = _build_envelope(exit_code, out_buffer.getvalue(), err_buffer.getvalue())
    sys.stdout.flush()
    sys.stderr.flush()
    sys.__stdout__.write("\n" + envelope + "\n")
    sys.__stdout__.flush()


if __name__ == "__main__":
    main()
