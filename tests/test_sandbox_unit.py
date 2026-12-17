"""Fast unit tests for sandbox output handling and failure paths (no Docker run)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from codemode_mcp.sandbox import (
    RESULT_MARKER,
    DockerSandbox,
    parse_result_envelope,
    truncate_output,
)


def _fake_docker(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / name
    script.write_text("#!/bin/sh\n" + body)
    os.chmod(script, 0o755)
    return script


def test_truncate_output_preserves_short_output() -> None:
    assert truncate_output("hello", "world", 100) == ("hello", "world")
    assert truncate_output("", "", 0) == ("", "")


@pytest.mark.parametrize("limit", [1, 10, 20, 50, 100, 4000])
def test_truncate_output_never_exceeds_limit(limit: int) -> None:
    cases = [
        ("x" * 50000, ""),
        ("", "y" * 50000),
        ("x" * 50000, "y" * 50000),
        ("short", "e" * 10000),
    ]
    for stdout, stderr in cases:
        out, err = truncate_output(stdout, stderr, limit)
        assert len(out) + len(err) <= limit
        if limit >= 30 and len(stdout) + len(stderr) > limit:
            assert "...[truncated" in out or "...[truncated" in err


def test_truncate_output_stdout_only_and_stderr_only() -> None:
    out, err = truncate_output("x" * 50000, "", 4000)
    assert err == ""
    assert len(out) <= 4000
    assert out.startswith("xxxx")
    assert "...[truncated" in out and "chars]" in out

    out, err = truncate_output("", "y" * 50000, 4000)
    assert out == ""
    assert len(err) <= 4000
    assert err.startswith("yyyy")
    assert "...[truncated" in err and "chars]" in err


def test_truncate_output_exact_boundary_is_untouched() -> None:
    text = "a" * 100
    assert truncate_output(text, "", 100) == (text, "")
    assert truncate_output("", text, 100) == ("", text)


def test_parse_result_envelope_handles_invalid_and_multiple_markers() -> None:
    assert parse_result_envelope("plain output only") is None
    assert parse_result_envelope(RESULT_MARKER + "{not json") is None
    assert parse_result_envelope(RESULT_MARKER + "[1, 2]") is None
    assert parse_result_envelope(RESULT_MARKER + "\n") is None

    marker_a = RESULT_MARKER + '{"exit_code": 0, "stdout": "old", "stderr": ""}'
    marker_b = RESULT_MARKER + '{"exit_code": 2, "stdout": "new", "stderr": "e"}'
    raw = f"user noise\n{marker_a}\nmore noise\n{marker_b}\ntrailing\n"
    assert parse_result_envelope(raw) == {"exit_code": 2, "stdout": "new", "stderr": "e"}


async def test_missing_docker_binary_returns_clean_launch_error(tmp_path: Path) -> None:
    sandbox = DockerSandbox(docker_binary="codemode-no-such-docker-binary")
    result = await sandbox.run("print('never runs')", socket_path=tmp_path / "mcp.sock")
    assert result.exit_code == 127
    assert result.error is not None and "Failed to launch Docker sandbox" in result.error
    assert result.stdout == ""
    assert result.timed_out is False


async def test_docker_run_exit_125_returns_clean_daemon_error(tmp_path: Path) -> None:
    fake = _fake_docker(
        tmp_path,
        "docker-125",
        'cat >/dev/null\n'
        'echo "Error response from daemon: Cannot connect to the Docker daemon" >&2\n'
        "exit 125\n",
    )
    sandbox = DockerSandbox(docker_binary=str(fake))
    result = await sandbox.run("print(1)", socket_path=tmp_path / "mcp.sock")
    assert result.exit_code == 125
    assert result.error == "Docker failed to run the sandbox container"
    assert "Cannot connect to the Docker daemon" in result.stderr
    assert result.stdout == ""
    assert result.timed_out is False


async def test_docker_run_missing_image_returns_clean_daemon_error(tmp_path: Path) -> None:
    fake = _fake_docker(
        tmp_path,
        "docker-missing-image",
        'cat >/dev/null\n'
        'echo "Unable to find image \'codemode-missing:latest\' locally" >&2\n'
        'echo "docker: Error response from daemon: pull access denied" >&2\n'
        "exit 125\n",
    )
    sandbox = DockerSandbox(docker_binary=str(fake), image="codemode-missing:latest")
    result = await sandbox.run("print(1)", socket_path=tmp_path / "mcp.sock")
    assert result.exit_code == 125
    assert result.error == "Docker failed to run the sandbox container"
    assert "Unable to find image" in result.stderr
    assert "pull access denied" in result.stderr
    assert result.stdout == ""
    assert result.timed_out is False


async def test_clean_container_exit_without_envelope_is_reported(tmp_path: Path) -> None:
    fake = _fake_docker(
        tmp_path,
        "docker-no-envelope",
        'cat >/dev/null\necho "container output"\nexit 0\n',
    )
    sandbox = DockerSandbox(docker_binary=str(fake))
    result = await sandbox.run("print(1)", socket_path=tmp_path / "mcp.sock")
    assert result.exit_code == 0
    assert result.error == "Sandbox runtime produced no result envelope"
    assert "container output" in result.stdout
    assert result.timed_out is False


async def test_timeout_uses_docker_kill_when_it_succeeds(tmp_path: Path) -> None:
    pid_file = tmp_path / "fake-docker.pid"
    log = tmp_path / "fake-docker.log"
    fake = _fake_docker(
        tmp_path,
        "docker-kill-ok",
        f'echo "$@" >> "{log}"\n'
        'if [ "$1" = "kill" ]; then\n'
        f'  kill "$(cat "{pid_file}")" 2>/dev/null\n'
        "  exit 0\n"
        "fi\n"
        f'echo $$ > "{pid_file}"\n'
        "cat >/dev/null\n"
        "exec /bin/sleep 30\n",
    )
    sandbox = DockerSandbox(docker_binary=str(fake), timeout=1.0)
    started = time.monotonic()
    result = await sandbox.run("print(1)", socket_path=tmp_path / "mcp.sock")
    elapsed = time.monotonic() - started

    assert result.exit_code == 124
    assert result.timed_out is True
    assert "timed out" in (result.error or "").lower()
    # docker kill succeeds -> no 3s wait fallback and no proc.kill after timeout.
    assert elapsed < 2.5
    recorded = log.read_text()
    assert "run" in recorded
    assert "kill" in recorded


async def test_timeout_falls_back_to_process_kill_when_docker_kill_fails(
    tmp_path: Path,
) -> None:
    log = tmp_path / "fake-docker.log"
    fake = _fake_docker(
        tmp_path,
        "docker-hang",
        f'echo "$@" >> "{log}"\n'
        'if [ "$1" = "kill" ]; then\n'
        '  echo "docker kill failed" >&2\n'
        "  exit 1\n"
        "fi\n"
        "cat >/dev/null\n"
        "exec /bin/sleep 30\n",
    )
    sandbox = DockerSandbox(docker_binary=str(fake), timeout=0.3)
    started = time.monotonic()
    result = await sandbox.run("print(1)", socket_path=tmp_path / "mcp.sock")
    elapsed = time.monotonic() - started

    assert result.exit_code == 124
    assert result.timed_out is True
    assert "timed out" in (result.error or "").lower()
    # docker kill failed -> wait 3s fallback -> proc.kill.
    assert 2.5 <= elapsed < 8.0
    recorded = log.read_text()
    assert "run" in recorded
    assert "kill" in recorded
