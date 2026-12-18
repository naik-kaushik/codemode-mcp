"""Shared helpers for spawning and talking to the mock MCP server in tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
SERVER_SCRIPT = ROOT / "bench" / "mock_mcp_server.py"


@asynccontextmanager
async def mock_session(db_path: Path) -> AsyncIterator[ClientSession]:
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env={**os.environ, "MOCK_DB_PATH": str(db_path)},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


def leftover_sandbox_containers() -> list[str]:
    """Return names of any leftover ``codemode-*`` containers."""
    completed = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=codemode-", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def make_gateway(db_path: Path, **kwargs: Any):
    """Create an unstarted CodeModeGateway pointed at an isolated mock DB."""
    from codemode_mcp.gateway import CodeModeGateway

    # Functional tests should not flake if the runner's first container start
    # is slow; timeout-specific tests pass an explicit smaller value.
    kwargs.setdefault("exec_timeout", 45.0)
    return CodeModeGateway(
        [sys.executable, str(SERVER_SCRIPT)],
        upstream_env={"MOCK_DB_PATH": str(db_path)},
        **kwargs,
    )


async def call_session_tool(
    session: ClientSession,
    name: str,
    arguments: dict[str, Any] | None = None,
) -> Any:
    result = await session.call_tool(name, arguments or {})
    if result.isError:
        text = "".join(
            getattr(content, "text", "") for content in result.content
        ).strip()
        raise RuntimeError(text or f"Tool {name} failed")
    if result.structuredContent is not None and "result" in result.structuredContent:
        return result.structuredContent["result"]
    texts = [getattr(content, "text", "") for content in result.content]
    if len(texts) == 1:
        return json.loads(texts[0])
    return [json.loads(text) for text in texts]


def make_caller(
    session: ClientSession,
) -> Callable[[str, dict[str, Any]], Awaitable[Any]]:
    async def call(name: str, arguments: dict[str, Any] | None = None) -> Any:
        result = await session.call_tool(name, arguments or {})
        if result.isError:
            text = "".join(
                getattr(content, "text", "") for content in result.content
            ).strip()
            raise RuntimeError(text or f"Tool {name} failed")
        if result.structuredContent is not None and "result" in result.structuredContent:
            return result.structuredContent["result"]
        texts = [getattr(content, "text", "") for content in result.content]
        if len(texts) == 1:
            return json.loads(texts[0])
        return [json.loads(text) for text in texts]

    return call
