"""Minimal second MCP server with a different shape from the 40-tool mock.

Used to prove the gateway compiles any upstream server's schemas dynamically:
- ``zebra_lookup`` has no docstring, a required enum, boolean default, array param
- ``slow_echo`` sleeps asynchronously to exercise host per-call timeouts
- ``explode`` always returns a structured MCP tool error
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

mcp = FastMCP("generic-test-server")


@mcp.tool()
async def zebra_lookup(
    kind: Annotated[Literal["alpha", "beta"], Field(description="Which kind to look up.")],
    flag: Annotated[bool, Field(description="Include the flag in the result.")] = False,
    tags: Annotated[list[str] | None, Field(description="Optional label list.")] = None,
    count: Annotated[int, Field(ge=1, le=10, description="Number of records.")] = 2,
) -> dict:
    return {"kind": kind, "flag": flag, "tags": tags or [], "count": count}


@mcp.tool()
async def slow_echo(
    text: Annotated[str, Field(description="Text to echo.")],
    delay: Annotated[float, Field(ge=0.0, description="Seconds to sleep.")] = 1.0,
) -> dict:
    """Sleep for delay seconds, then echo the supplied text."""
    await asyncio.sleep(delay)
    return {"echo": text, "delay": delay}


@mcp.tool()
async def explode(
    reason: Annotated[str, Field(description="Failure reason.")] = "kaboom",
) -> dict:
    """Always fail, returning a structured MCP tool error."""
    raise RuntimeError(f"intentional failure: {reason}")


if __name__ == "__main__":
    mcp.run()
