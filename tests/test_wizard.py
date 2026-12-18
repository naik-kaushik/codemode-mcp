"""Tests for the interactive codemode-mcp setup wizard."""

from __future__ import annotations

import subprocess
import sys

import pytest

from codemode_mcp.wizard import (
    build_config_entry,
    default_name_from_command,
    default_name_from_url,
    header_env_var,
    run_wizard,
)


def test_default_names() -> None:
    assert default_name_from_url("https://gitmcp.io/langchain-ai/langgraph") == "codemode-langgraph"
    assert default_name_from_url("https://api.example.com/mcp") == "codemode-example"
    assert default_name_from_url("https://api.example.com/mcp/") == "codemode-example"
    assert default_name_from_url("https://example.com/repo.git") == "codemode-repo"
    assert default_name_from_command(
        [sys.executable, "bench/mock_mcp_server.py"]
    ) == "codemode-mock-mcp-server"
    assert default_name_from_command(
        ["npx", "-y", "@modelcontextprotocol/server-filesystem", "."]
    ) == "codemode-server-filesystem"
    assert default_name_from_command(["uvx", "mcp-server-git"]) == "codemode-mcp-server-git"


def test_header_env_var_is_unique_and_sanitized() -> None:
    used: set[str] = set()
    first = header_env_var("codemode-my-server", "Authorization", used)
    assert first == "MCP_MY_SERVER_AUTHORIZATION"
    second = header_env_var("codemode-my-server", "authorization", used)
    assert second == "MCP_MY_SERVER_AUTHORIZATION_2"


def test_build_config_entry_url_with_headers() -> None:
    entry = build_config_entry(
        "codemode-langgraph",
        upstream_url="https://gitmcp.io/langchain-ai/langgraph",
        headers={"Authorization": "Bearer secret"},
        gateway_command=("/opt/bin/codemode-mcp", []),
    )
    assert entry == {
        "command": "/opt/bin/codemode-mcp",
        "args": [
            "--upstream-url",
            "https://gitmcp.io/langchain-ai/langgraph",
            "--header-env",
            "Authorization=MCP_LANGGRAPH_AUTHORIZATION",
        ],
        "env": {"MCP_LANGGRAPH_AUTHORIZATION": "Bearer secret"},
    }


def test_build_config_entry_stdio_with_env() -> None:
    entry = build_config_entry(
        "codemode-local",
        upstream_command=["python", "bench/mock_mcp_server.py"],
        env={"MOCK_DB_PATH": "/tmp/mock.db"},
        gateway_command=("/usr/bin/python3", ["-m", "codemode_mcp"]),
    )
    assert entry == {
        "command": "/usr/bin/python3",
        "args": [
            "-m",
            "codemode_mcp",
            "--upstream",
            "python",
            "bench/mock_mcp_server.py",
        ],
        "env": {"MOCK_DB_PATH": "/tmp/mock.db"},
    }


def test_build_config_entry_requires_one_upstream() -> None:
    with pytest.raises(ValueError):
        build_config_entry("x")
    with pytest.raises(ValueError):
        build_config_entry(
            "x",
            upstream_url="https://example.test",
            upstream_command=["echo"],
        )


def test_run_wizard_url_with_auth_and_connection_test() -> None:
    answers = iter(
        ["https://gitmcp.io/langchain-ai/langgraph", "y", "", "n", "", "y"]
    )
    secrets = iter(["Bearer sk-test"])
    outputs: list[str] = []
    probes: list[dict] = []

    def fake_probe(**kwargs):
        probes.append(kwargs)
        return True, "Connected: 4 upstream tools indexed: a, b, c, d"

    snippet = run_wizard(
        input_fn=lambda _prompt: next(answers),
        secret_fn=lambda _prompt: next(secrets),
        output=outputs.append,
        probe_fn=fake_probe,
    )
    assert snippet is not None
    entry = snippet["codemode-langgraph"]
    assert entry["args"] == [
        "--upstream-url",
        "https://gitmcp.io/langchain-ai/langgraph",
        "--header-env",
        "Authorization=MCP_LANGGRAPH_AUTHORIZATION",
    ]
    assert entry["env"] == {"MCP_LANGGRAPH_AUTHORIZATION": "Bearer sk-test"}
    assert probes == [
        {
            "upstream_url": "https://gitmcp.io/langchain-ai/langgraph",
            "upstream_command": None,
            "headers": {"Authorization": "Bearer sk-test"},
        }
    ]
    text = "\n".join(outputs)
    assert "Connected: 4 upstream tools indexed" in text
    assert "Paste this entry" in text
    assert "MCP_LANGGRAPH_AUTHORIZATION" in text


def test_run_wizard_no_auth_skips_probe() -> None:
    answers = iter(["api.example.com/mcp", "n", ""])
    outputs: list[str] = []
    called = False

    def fake_probe(**_kwargs):
        nonlocal called
        called = True
        return True, "ok"

    snippet = run_wizard(
        input_fn=lambda _prompt: next(answers),
        output=outputs.append,
        skip_test=True,
        probe_fn=fake_probe,
    )
    assert snippet is not None
    entry = snippet["codemode-example"]
    assert entry["args"] == ["--upstream-url", "https://api.example.com/mcp"]
    assert "env" not in entry
    assert not called
    assert "Using URL: https://api.example.com/mcp" in "\n".join(outputs)


def test_run_wizard_stdio_command_with_env() -> None:
    answers = iter(
        [
            "python bench/mock_mcp_server.py",
            "y",
            "MOCK_DB_PATH=/tmp/mock.db",
            "",
            "",
        ]
    )
    snippet = run_wizard(
        input_fn=lambda _prompt: next(answers),
        output=lambda _line: None,
        skip_test=True,
    )
    assert snippet is not None
    entry = snippet["codemode-mock-mcp-server"]
    assert entry["args"] == [
        "--upstream",
        "python",
        "bench/mock_mcp_server.py",
    ]
    assert entry["env"] == {"MOCK_DB_PATH": "/tmp/mock.db"}


def test_run_wizard_cancels_with_q_at_any_prompt() -> None:
    outputs: list[str] = []
    assert (
        run_wizard(input_fn=lambda _p: "q", output=outputs.append, skip_test=True) is None
    )

    answers = iter(["https://example.test/mcp", "y", "q"])
    assert (
        run_wizard(
            input_fn=lambda _p: next(answers),
            secret_fn=lambda _p: (_ for _ in ()).throw(AssertionError("should not ask")),
            output=outputs.append,
            skip_test=True,
        )
        is None
    )


def test_wizard_cli_help() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "codemode_mcp", "wizard", "--help"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "--no-test" in completed.stdout
    assert "codemode-mcp wizard" in completed.stdout
