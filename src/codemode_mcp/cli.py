"""Command-line entry point for the Code-Mode Gateway MCP proxy."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from pathlib import Path

from .gateway import CodeModeGateway, create_proxy_server


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codemode-mcp",
        description="Expose any stdio MCP server through search_tools + execute_code.",
    )
    parser.add_argument(
        "--upstream",
        nargs=argparse.REMAINDER,
        help="Upstream MCP server command, e.g. --upstream uv run python bench/mock_mcp_server.py",
    )
    parser.add_argument(
        "--mock-db",
        default=None,
        help="Sets MOCK_DB_PATH in the upstream server environment.",
    )
    parser.add_argument("--max-tool-calls", type=int, default=100)
    parser.add_argument("--exec-timeout", type=float, default=15.0)
    parser.add_argument("--call-timeout", type=float, default=10.0)
    parser.add_argument("--image", default="python:3.12-slim")
    return parser


async def _serve(args: argparse.Namespace) -> None:
    upstream = list(args.upstream or [])
    if upstream and upstream[0] == "--":
        upstream = upstream[1:]
    if not upstream:
        default_server = Path.cwd() / "bench" / "mock_mcp_server.py"
        upstream = [sys.executable, str(default_server)]
    env = {}
    if args.mock_db:
        env["MOCK_DB_PATH"] = args.mock_db

    gateway = CodeModeGateway(
        upstream,
        upstream_env=env or None,
        image=args.image,
        max_tool_calls=args.max_tool_calls,
        exec_timeout=args.exec_timeout,
        call_timeout=args.call_timeout,
    )
    await gateway.start()
    try:
        server = create_proxy_server(gateway)
        await server.run_stdio_async()
    finally:
        await gateway.aclose()


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve(args))
