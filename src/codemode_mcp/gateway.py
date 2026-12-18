"""Unified Code-Mode gateway exposing only ``search_tools`` and ``execute_code``."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP

from .bridge import BridgeServer, socket_workdir_parent
from .sandbox import (
    DEFAULT_MAX_OUTPUT_CHARS,
    DEFAULT_TIMEOUT_SECONDS,
    DockerSandbox,
)
from .schema_index import DetailLevel, SchemaIndex, estimate_tokens


class CodeModeGateway:
    """Connects to any upstream MCP server and exposes two code-mode tools."""

    def __init__(
        self,
        upstream_command: Sequence[str] | None = None,
        *,
        upstream_env: dict[str, str] | None = None,
        upstream_url: str | None = None,
        upstream_headers: dict[str, str] | None = None,
        image: str = "python:3.12-slim",
        max_tool_calls: int = 100,
        exec_timeout: float = DEFAULT_TIMEOUT_SECONDS,
        call_timeout: float = 10.0,
        max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
        sandbox: DockerSandbox | None = None,
    ) -> None:
        if bool(upstream_command) == bool(upstream_url):
            raise ValueError(
                "Provide exactly one of upstream_command or upstream_url"
            )
        self.upstream_command = list(upstream_command) if upstream_command else []
        self.upstream_url = upstream_url
        self.upstream_headers = dict(upstream_headers) if upstream_headers else None
        self.upstream_env = dict(upstream_env) if upstream_env else None
        self.max_tool_calls = max_tool_calls
        self.exec_timeout = exec_timeout
        self.call_timeout = call_timeout
        self.max_output_chars = max_output_chars
        self.sandbox = sandbox or DockerSandbox(
            image=image,
            timeout=exec_timeout,
            max_output_chars=max_output_chars,
        )
        self.index: SchemaIndex | None = None
        self._schemas: dict[str, dict[str, Any]] = {}
        self._session: ClientSession | None = None
        self._stack: AsyncExitStack | None = None
        self._started = False
        # Shared across execute_code invocations so upstream session calls stay
        # serialized even when multiple sandboxes run concurrently.
        self._dispatch_lock = asyncio.Lock()
        # Upstream tool calls dispatched through execute_code, in order. Useful
        # for observability and for benchmark verifiers.
        self.tool_call_log: list[dict[str, Any]] = []

    @property
    def session(self) -> ClientSession:
        if self._session is None:
            raise RuntimeError("Gateway is not started; call await gateway.start() first")
        return self._session

    @property
    def allowed_tools(self) -> frozenset[str]:
        if self.index is None:
            raise RuntimeError("Gateway is not started")
        return self.index.tool_names

    async def start(self) -> None:
        """Spawn and initialize the upstream MCP server and build the schema index."""
        if self._started:
            return
        stack = AsyncExitStack()
        try:
            if self.upstream_url is not None:
                transport = streamablehttp_client(
                    self.upstream_url,
                    headers=self.upstream_headers,
                    timeout=30,
                )
                read_stream, write_stream, _ = await stack.enter_async_context(transport)
            else:
                env: dict[str, str] | None = None
                if self.upstream_env is not None:
                    env = {**os.environ, **self.upstream_env}
                params = StdioServerParameters(
                    command=self.upstream_command[0],
                    args=self.upstream_command[1:],
                    env=env,
                )
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(params)
                )
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            tools_result = await session.list_tools()
            self.index = SchemaIndex(tools_result.tools)
            self._schemas = {
                tool.name: tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
                for tool in tools_result.tools
            }
            self._session = session
            self._stack = stack
            self._started = True
        except BaseException:
            await stack.aclose()
            raise

    async def aclose(self) -> None:
        """Close the upstream MCP session and clean up resources."""
        stack = self._stack
        self._stack = None
        self._session = None
        self._started = False
        if stack is not None:
            await stack.aclose()

    async def __aenter__(self) -> CodeModeGateway:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------
    # Tool 1: search_tools
    # ------------------------------------------------------------------

    def search_tools(
        self,
        query: str,
        top_k: int = 6,
        detail_level: DetailLevel = "brief",
    ) -> str:
        """Search upstream tools and return compact typed Python stubs."""
        if self.index is None:
            raise RuntimeError("Gateway is not started; call await gateway.start() first")
        top_k = max(1, min(int(top_k), 20))
        stubs = self.index.search(query, top_k=top_k, detail_level=detail_level)
        if not stubs:
            return f"No tools matched query: {query!r}. Try broader or different keywords."
        return self.index.render_results(stubs, detail_level=detail_level)

    # ------------------------------------------------------------------
    # Tool 2: execute_code
    # ------------------------------------------------------------------

    async def execute_code(self, code: str) -> str:
        """Run Python in the Docker sandbox and return a JSON result string."""
        if not self._started or self._session is None:
            raise RuntimeError("Gateway is not started; call await gateway.start() first")
        if not isinstance(code, str):
            raise TypeError("code must be a string")

        started = time.perf_counter()
        workdir = Path(
            tempfile.mkdtemp(prefix="codemode-exec-", dir=socket_workdir_parent())
        )
        os.chmod(workdir, 0o755)
        socket_path = workdir / "mcp.sock"
        bridge = BridgeServer(
            self._session,
            self.allowed_tools,
            schemas=self._schemas,
            max_tool_calls=self.max_tool_calls,
            per_call_timeout=self.call_timeout,
            socket_path=socket_path,
            dispatch_lock=self._dispatch_lock,
        )
        try:
            await bridge.start()
            result = await self.sandbox.run(
                code,
                socket_path=socket_path,
                timeout=self.exec_timeout,
                max_output_chars=self.max_output_chars,
            )
        finally:
            self.tool_call_log.extend(bridge.call_log)
            await bridge.close()
            shutil.rmtree(workdir, ignore_errors=True)

        duration_ms = int((time.perf_counter() - started) * 1000)
        payload: dict[str, Any] = {
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "tool_calls_count": bridge.tool_calls_count,
            "duration_ms": duration_ms,
        }
        if result.timed_out:
            payload["timed_out"] = True
        if result.error:
            payload["error"] = result.error
        return json.dumps(payload, ensure_ascii=False)


def create_proxy_server(
    gateway: CodeModeGateway,
    *,
    name: str = "codemode-gateway",
) -> FastMCP:
    """Wrap a started gateway as a FastMCP stdio proxy exposing exactly 2 tools."""
    server = FastMCP(name)

    @server.tool()
    async def search_tools(query: str, top_k: int = 6) -> str:
        """Search upstream MCP tools and return compact typed Python stub signatures."""
        return gateway.search_tools(query, top_k=top_k)

    @server.tool()
    async def execute_code(code: str) -> str:
        """Execute Python in an isolated Docker sandbox with `mcp.call(tool, **kwargs)` access."""
        return await gateway.execute_code(code)

    return server


__all__ = [
    "CodeModeGateway",
    "SchemaIndex",
    "create_proxy_server",
    "estimate_tokens",
]
