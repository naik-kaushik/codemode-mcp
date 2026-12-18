"""Tests for --env / --env-file support on stdio upstreams."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bench.seed import reset_db
from codemode_mcp.cli import _parse_env_file, _upstream_env
from tests.helpers import SERVER_SCRIPT


def test_parse_env_file_handles_comments_quotes_and_export(tmp_path: Path) -> None:
    env_file = tmp_path / "server.env"
    env_file.write_text(
        """
        # comment
        MOCK_DB_PATH=/tmp/mock.db

        export API_KEY="abc=123"
        QUOTED='single value'
        EMPTY=
        """,
        encoding="utf-8",
    )
    env = _parse_env_file(env_file)
    assert env == {
        "MOCK_DB_PATH": "/tmp/mock.db",
        "API_KEY": "abc=123",
        "QUOTED": "single value",
        "EMPTY": "",
    }


def test_parse_env_file_rejects_missing_and_bad_lines(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Env file not found"):
        _parse_env_file(tmp_path / "missing.env")

    bad = tmp_path / "bad.env"
    bad.write_text("NOT_A_PAIR\n", encoding="utf-8")
    with pytest.raises(ValueError, match="expected KEY=VALUE"):
        _parse_env_file(bad)

    empty_key = tmp_path / "empty_key.env"
    empty_key.write_text("=value\n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty key"):
        _parse_env_file(empty_key)


def test_upstream_env_precedence(tmp_path: Path) -> None:
    env_file = tmp_path / "server.env"
    env_file.write_text("A=from-file\nB=from-file\n", encoding="utf-8")
    args = argparse.Namespace(
        mock_db="/tmp/mock.db",
        env_file=str(env_file),
        env=["B=from-flag", "C=from-flag"],
    )
    env = _upstream_env(args)
    assert env == {
        "MOCK_DB_PATH": "/tmp/mock.db",
        "A": "from-file",
        "B": "from-flag",
        "C": "from-flag",
    }


def test_upstream_env_rejects_invalid_flag_pair() -> None:
    args = argparse.Namespace(mock_db=None, env_file=None, env=["NOPE"])
    with pytest.raises(ValueError, match="Invalid --env"):
        _upstream_env(args)


@pytest.mark.parametrize("use_file", [True, False])
def test_cli_check_passes_env_to_stdio_upstream(
    tmp_path: Path, use_file: bool
) -> None:
    db_path = tmp_path / "mock.db"
    reset_db(db_path)
    command = [sys.executable, "-m", "codemode_mcp"]
    if use_file:
        env_file = tmp_path / "upstream.env"
        env_file.write_text(
            f"MOCK_DB_PATH={db_path}\nFASTMCP_LOG_LEVEL=ERROR\n", encoding="utf-8"
        )
        command.extend(["--env-file", str(env_file)])
    else:
        command.extend(
            [
                "--env",
                f"MOCK_DB_PATH={db_path}",
                "--env",
                "FASTMCP_LOG_LEVEL=ERROR",
            ]
        )
    command.extend(
        ["--check", "--upstream", sys.executable, str(SERVER_SCRIPT)]
    )
    completed = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        env={key: value for key, value in os.environ.items() if key != "MOCK_DB_PATH"},
    )
    assert "Connected: 40 upstream tools indexed" in completed.stdout


def test_cli_rejects_env_flags_with_http_upstream() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "codemode_mcp",
            "--upstream-url",
            "https://example.test/mcp",
            "--env",
            "A=1",
            "--check",
        ],
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert "--env/--env-file are only valid with a stdio --upstream" in completed.stderr
