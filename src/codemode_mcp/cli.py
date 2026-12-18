"""Command-line entry point for the Code-Mode Gateway MCP proxy."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
from pathlib import Path

from .gateway import CodeModeGateway, create_proxy_server


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codemode-mcp",
        description=(
            "Expose any stdio or Streamable HTTP MCP server through search_tools + "
            "execute_code. Run `codemode-mcp wizard` for interactive client-config setup."
        ),
    )
    parser.add_argument(
        "--upstream",
        nargs=argparse.REMAINDER,
        help="Upstream stdio MCP server command, e.g. --upstream uv run python bench/mock_mcp_server.py",
    )
    parser.add_argument(
        "--upstream-url",
        default=None,
        help="Upstream Streamable HTTP MCP server URL, e.g. https://api.githubcopilot.com/mcp/",
    )
    parser.add_argument(
        "--bearer-token-env",
        metavar="VAR",
        default=None,
        help="Read a bearer token from environment variable VAR and send it as Authorization: Bearer.",
    )
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="NAME: VALUE",
        help="Literal HTTP header for --upstream-url (repeatable; avoid secrets in argv).",
    )
    parser.add_argument(
        "--header-env",
        action="append",
        default=[],
        metavar="NAME=VAR",
        help="HTTP header whose value is read from environment variable VAR (repeatable).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Connect to the upstream, print indexed tools, and exit (no MCP client needed).",
    )
    parser.add_argument(
        "--check-query",
        default=None,
        help="With --check, also run search_tools for this query and print the matching stubs.",
    )
    parser.add_argument(
        "--mock-db",
        default=None,
        help="Sets MOCK_DB_PATH in the upstream server environment.",
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Environment variable for the stdio upstream server (repeatable).",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        metavar="PATH",
        help="Load KEY=VALUE environment variables for the stdio upstream from PATH.",
    )
    parser.add_argument("--max-tool-calls", type=int, default=100)
    parser.add_argument("--exec-timeout", type=float, default=15.0)
    parser.add_argument("--call-timeout", type=float, default=10.0)
    parser.add_argument("--image", default="python:3.12-slim")
    return parser


def _upstream_headers(args: argparse.Namespace) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw in args.header or []:
        if ":" not in raw:
            raise ValueError(f"Invalid --header {raw!r}; expected 'Name: Value'")
        name, value = raw.split(":", 1)
        headers[name.strip()] = value.strip()
    for raw in args.header_env or []:
        if "=" not in raw:
            raise ValueError(f"Invalid --header-env {raw!r}; expected 'Name=ENV_VAR'")
        name, var = raw.split("=", 1)
        value = os.environ.get(var.strip())
        if value is None:
            raise ValueError(f"Environment variable {var.strip()!r} is not set")
        headers[name.strip()] = value
    if args.bearer_token_env:
        token = os.environ.get(args.bearer_token_env)
        if not token:
            raise ValueError(
                f"Environment variable {args.bearer_token_env!r} is not set"
            )
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _parse_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        raise ValueError(f"Env file not found: {path}")
    env: dict[str, str] = {}
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ValueError(
                f"Invalid line {line_number} in {path}: expected KEY=VALUE"
            )
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Invalid line {line_number} in {path}: empty key")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        env[key] = value
    return env


def _upstream_env(args: argparse.Namespace) -> dict[str, str]:
    env: dict[str, str] = {}
    if args.mock_db:
        env["MOCK_DB_PATH"] = args.mock_db
    if args.env_file:
        env.update(_parse_env_file(Path(args.env_file).expanduser()))
    for raw in args.env or []:
        if "=" not in raw:
            raise ValueError(f"Invalid --env {raw!r}; expected KEY=VALUE")
        key, value = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Invalid --env {raw!r}; key is empty")
        env[key] = value
    return env


async def _serve(args: argparse.Namespace) -> None:
    upstream = list(args.upstream or [])
    if upstream and upstream[0] == "--":
        upstream = upstream[1:]
    if args.upstream_url and upstream:
        raise ValueError("Specify either --upstream-url or --upstream, not both")
    if args.upstream_url and (args.env or args.env_file):
        raise ValueError("--env/--env-file are only valid with a stdio --upstream")
    if not args.upstream_url and not upstream:
        default_server = Path.cwd() / "bench" / "mock_mcp_server.py"
        upstream = [sys.executable, str(default_server)]
    env = _upstream_env(args)

    if args.upstream_url:
        gateway = CodeModeGateway(
            upstream_url=args.upstream_url,
            upstream_headers=_upstream_headers(args) or None,
            image=args.image,
            max_tool_calls=args.max_tool_calls,
            exec_timeout=args.exec_timeout,
            call_timeout=args.call_timeout,
        )
    else:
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
        if args.check:
            tools = sorted(gateway.index.tool_names) if gateway.index else []
            print(f"Connected: {len(tools)} upstream tools indexed")
            if args.check_query:
                print()
                print(f"search_tools({args.check_query!r}, top_k=5):")
                print(gateway.search_tools(args.check_query, top_k=5))
            else:
                preview = ", ".join(tools[:10])
                suffix = f" ... (+{len(tools) - 10} more)" if len(tools) > 10 else ""
                print(f"Tools: {preview}{suffix}")
            return
        server = create_proxy_server(gateway)
        await server.run_stdio_async()
    finally:
        await gateway.aclose()


def main(argv: list[str] | None = None) -> None:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in {"wizard", "setup"}:
        from .wizard import wizard_main

        wizard_main(args_list[1:])
        return
    args = _build_parser().parse_args(args_list)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve(args))
