"""Shared helpers for spawning and talking to the mock MCP server in tests."""

from __future__ import annotations

import json
import os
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
