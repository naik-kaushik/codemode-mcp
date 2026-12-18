"""Interactive setup wizard that generates a paste-ready MCP client config.

Run ``codemode-mcp wizard`` (or ``codemode-mcp setup``) and answer a few
prompts: the upstream MCP URL (or stdio command), whether it needs auth and
any headers, and a server name. The wizard optionally verifies connectivity,
then prints the JSON entry to paste inside an MCP client's ``mcpServers``
object.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import re
import shlex
import shutil
import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from .gateway import CodeModeGateway

InputFn = Callable[[str], str]
SecretFn = Callable[[str], str]
PrintFn = Callable[[str], None]
ProbeFn = Callable[..., tuple[bool, str]]

_GENERIC_PATH_SEGMENTS = {
    "api",
    "doc",
    "docs",
    "http",
    "https",
    "mcp",
    "messages",
    "rpc",
    "sse",
    "v1",
}


class _Cancel(Exception):
    """Raised when the user cancels or closes stdin during the wizard."""


def resolve_gateway_command() -> tuple[str, list[str]]:
    """Return the command + prefix args that launch this codemode-mcp install."""
    executable = shutil.which("codemode-mcp")
    if executable:
        return executable, []
    return sys.executable, ["-m", "codemode_mcp"]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "server"


def _env_slug(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", text.upper()).strip("_") or "HEADER"


def default_name_from_url(url: str) -> str:
    """Derive a readable ``codemode-*`` config key from a URL."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    segments = [segment for segment in parsed.path.split("/") if segment]
    candidate = ""
    if segments and segments[-1].lower().removesuffix(".git") not in _GENERIC_PATH_SEGMENTS:
        candidate = segments[-1].removesuffix(".git")
    if not candidate and host:
        for label in host.split("."):
            if label not in {"api", "app", "gateway", "mcp", "server", "www"}:
                candidate = label
                break
        if not candidate:
            candidate = host.split(".")[0]
    return f"codemode-{_slug(candidate)}"


def default_name_from_command(command: list[str]) -> str:
    """Derive a readable ``codemode-*`` config key from a stdio command."""
    candidates = [
        token
        for token in command
        if token and not token.startswith("-") and token not in {".", ".."}
    ]
    candidate = candidates[-1] if candidates else (command[0] if command else "server")
    candidate = candidate.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    candidate = candidate.removesuffix(".py").removesuffix(".mjs").removesuffix(".js")
    return f"codemode-{_slug(candidate)}"


def header_env_var(server_name: str, header_name: str, used: set[str]) -> str:
    """Create a unique env var name for a header's secret value."""
    base_name = server_name.removeprefix("codemode-")
    base = f"MCP_{_env_slug(base_name)}_{_env_slug(header_name)}"
    candidate = base
    counter = 2
    while candidate in used:
        candidate = f"{base}_{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def build_config_entry(
    server_name: str,
    *,
    upstream_url: str | None = None,
    upstream_command: list[str] | None = None,
    headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
    gateway_command: tuple[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Build one ``mcpServers`` entry that launches the codemode gateway."""
    if bool(upstream_url) == bool(upstream_command):
        raise ValueError("Provide exactly one of upstream_url or upstream_command")
    gateway = gateway_command or resolve_gateway_command()
    executable, prefix_args = gateway
    args = list(prefix_args)
    config_env = dict(env or {})

    if upstream_url is not None:
        args.extend(["--upstream-url", upstream_url])
        used_env = set(config_env)
        for header_name, header_value in (headers or {}).items():
            var = header_env_var(server_name, header_name, used_env)
            args.extend(["--header-env", f"{header_name}={var}"])
            config_env[var] = header_value
    else:
        assert upstream_command is not None
        args.extend(["--upstream", *upstream_command])

    entry: dict[str, Any] = {"command": executable}
    if args:
        entry["args"] = args
    if config_env:
        entry["env"] = config_env
    return entry


async def _probe_upstream(
    *,
    upstream_url: str | None,
    upstream_command: list[str] | None,
    headers: dict[str, str],
) -> tuple[bool, str]:
    gateway = CodeModeGateway(
        upstream_command if upstream_url is None else None,
        upstream_url=upstream_url,
        upstream_headers=headers or None,
    )
    started = False
    try:
        await gateway.start()
        started = True
        tools = sorted(gateway.index.tool_names) if gateway.index else []
        preview = ", ".join(tools[:8])
        suffix = f" ... (+{len(tools) - 8} more)" if len(tools) > 8 else ""
        return True, f"Connected: {len(tools)} upstream tools indexed: {preview}{suffix}"
    except Exception as exc:  # noqa: BLE001 - report any connection failure
        return False, f"Connection failed: {type(exc).__name__}: {exc}"
    finally:
        if started:
            await gateway.aclose()


def probe_upstream(
    *,
    upstream_url: str | None,
    upstream_command: list[str] | None,
    headers: dict[str, str],
) -> tuple[bool, str]:
    """Synchronously test the upstream MCP connection."""
    try:
        return asyncio.run(
            asyncio.wait_for(
                _probe_upstream(
                    upstream_url=upstream_url,
                    upstream_command=upstream_command,
                    headers=headers,
                ),
                timeout=45.0,
            )
        )
    except Exception as exc:  # noqa: BLE001 - wizard reports failures
        return False, f"Connection failed: {type(exc).__name__}: {exc}"


def _default_secret_input(prompt: str) -> str:
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):
            raise
        except Exception:
            pass
    return input(prompt)


def _read(
    prompt: str,
    input_fn: InputFn,
    *,
    default: str | None = None,
) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input_fn(f"{prompt}{suffix}: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise _Cancel from exc
    value = raw.strip()
    if not value and default is not None:
        return default
    if value.lower() in {"q", "quit", "exit"}:
        raise _Cancel
    return value


def _read_secret(prompt: str, secret_fn: SecretFn) -> str:
    try:
        raw = secret_fn(prompt)
    except (EOFError, KeyboardInterrupt) as exc:
        raise _Cancel from exc
    return raw.strip()


def _confirm(question: str, input_fn: InputFn, *, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    answer = _read(f"{question} ({hint})", input_fn).lower()
    if not answer:
        return default
    return answer in {"y", "yes"}


def run_wizard(
    *,
    input_fn: InputFn | None = None,
    secret_fn: SecretFn | None = None,
    output: PrintFn = print,
    skip_test: bool = False,
    probe_fn: ProbeFn | None = None,
) -> dict[str, Any] | None:
    """Run the interactive wizard and return the paste-ready config snippet.

    Returns ``None`` if the user cancels. The returned mapping is shaped like
    ``{"codemode-<name>": {"command": ..., "args": [...], "env": {...}}}``.
    """
    ask = input_fn or input
    ask_secret = secret_fn or _default_secret_input
    probe = probe_fn or probe_upstream

    output("codemode-mcp setup wizard  (type 'q' at any prompt to cancel)")
    output("")
    try:
        raw_upstream = ""
        while not raw_upstream:
            raw_upstream = _read("Upstream MCP URL (or stdio command)", ask)
            if raw_upstream.lower() in {"q", "quit", "exit"}:
                return None

        headers: dict[str, str] = {}
        env: dict[str, str] = {}
        upstream_url: str | None = None
        upstream_command: list[str] | None = None

        is_url = raw_upstream.startswith(("http://", "https://"))
        if not is_url and " " not in raw_upstream and not raw_upstream.startswith(("/", "./", "~")):
            # A bare domain/path such as api.example.com/mcp: assume HTTPS.
            upstream_url = f"https://{raw_upstream}"
            output(f"Using URL: {upstream_url}")
        elif is_url:
            upstream_url = raw_upstream
        else:
            try:
                upstream_command = shlex.split(raw_upstream)
            except ValueError as exc:
                output(f"Could not parse command: {exc}")
                return None

        if upstream_url is not None:
            if _confirm("Does this server require authentication?", ask, default=False):
                while True:
                    header_name = _read("Header name", ask, default="Authorization")
                    if not header_name:
                        output("Header name cannot be empty; try again.")
                        continue
                    header_value = _read_secret(
                        f"Header value for {header_name} (hidden): ", ask_secret
                    )
                    if not header_value:
                        output("Header value cannot be empty; try again.")
                        continue
                    headers[header_name] = header_value
                    if not _confirm("Add another header?", ask, default=False):
                        break
            default_name = default_name_from_url(upstream_url)
        else:
            assert upstream_command
            if _confirm(
                "Does this server need environment variables (API keys, etc.)?",
                ask,
                default=False,
            ):
                while True:
                    pair = _read(
                        "Environment variable KEY=VALUE (blank to finish)",
                        ask,
                    )
                    if not pair:
                        break
                    if "=" not in pair:
                        output("Expected KEY=VALUE; try again.")
                        continue
                    key, value = pair.split("=", 1)
                    if not key.strip():
                        output("Environment variable name cannot be empty; try again.")
                        continue
                    env[key.strip()] = value
            default_name = default_name_from_command(upstream_command)

        server_name = _read("Config server name", ask, default=default_name) or default_name

        if not skip_test and _confirm("Test the connection now?", ask, default=True):
            ok, detail = probe(
                upstream_url=upstream_url,
                upstream_command=upstream_command,
                headers=headers,
            )
            output(("✓ " if ok else "✗ ") + detail)

        entry = build_config_entry(
            server_name,
            upstream_url=upstream_url,
            upstream_command=upstream_command,
            headers=headers,
            env=env,
        )
    except _Cancel:
        return None

    snippet = {server_name: entry}
    output("")
    output('Paste this entry inside the "mcpServers" object of your MCP client config:')
    output("")
    output(json.dumps(snippet, indent=2))
    output("")
    if headers:
        output(
            "Note: header values live in the env block; keep that config file private."
        )
    return snippet


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codemode-mcp wizard",
        description=(
            "Interactively build a codemode-mcp entry for your MCP client config "
            "from an upstream URL (or stdio command) and optional auth headers."
        ),
    )
    parser.add_argument(
        "--no-test",
        action="store_true",
        help="Skip the optional live connection test.",
    )
    return parser


def wizard_main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    snippet = run_wizard(skip_test=args.no_test)
    if snippet is None:
        print("Cancelled.")


__all__ = [
    "build_config_entry",
    "default_name_from_command",
    "default_name_from_url",
    "header_env_var",
    "probe_upstream",
    "resolve_gateway_command",
    "run_wizard",
    "wizard_main",
]
