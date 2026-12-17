"""Hardened ephemeral Docker sandbox for executing LLM-generated Python.

Each call launches a fresh ``python:3.12-slim`` container with no network, a
read-only root filesystem, resource limits, dropped capabilities, a non-root
user, and only the host Unix socket plus ``mcp_runtime.py`` mounted.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
import uuid
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_IMAGE = "python:3.12-slim"
RUNTIME_PATH = Path(__file__).with_name("mcp_runtime.py")
RESULT_MARKER = "__CODEMODE_RESULT__"
DEFAULT_MAX_OUTPUT_CHARS = 4000
DEFAULT_TIMEOUT_SECONDS = 15.0

# Docker Desktop on macOS sporadically fails to forward bind-mounted Unix
# sockets when several containers start at once (runc mount errors,
# ECONNREFUSED, or dropped connections). Serializing container launches per
# event loop on darwin avoids that platform bug; Linux Docker runs concurrently.
_DARWIN_EXEC_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _sandbox_execution_lock() -> asyncio.Lock | None:
    if sys.platform != "darwin":
        return None
    loop = asyncio.get_running_loop()
    lock = _DARWIN_EXEC_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _DARWIN_EXEC_LOCKS[loop] = lock
    return lock


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
        }
        if self.timed_out:
            data["timed_out"] = True
        if self.error:
            data["error"] = self.error
        return data


def truncate_output(
    stdout: str,
    stderr: str,
    max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> tuple[str, str]:
    """Cap combined stdout+stderr length with an explicit truncation marker."""
    total = len(stdout) + len(stderr)
    if total <= max_chars:
        return stdout, stderr
    if max_chars <= 0:
        return "", ""

    # Solve for a marker whose length keeps kept-content + marker <= max_chars.
    marker = f"...[truncated {total} chars]"
    kept_out = stdout
    kept_err = stderr
    for _ in range(10):
        budget = max(0, max_chars - len(marker))
        if stderr:
            out_cap = min(len(stdout), budget * 3 // 5)
            kept_out = stdout[:out_cap]
            err_cap = max(0, budget - len(kept_out))
            kept_err = stderr[:err_cap]
        else:
            kept_out = stdout[:budget]
            kept_err = ""
        omitted = total - (len(kept_out) + len(kept_err))
        new_marker = f"...[truncated {omitted} chars]"
        if len(new_marker) == len(marker):
            break
        marker = new_marker

    if len(kept_out) < len(stdout):
        kept_out = kept_out + marker
    elif len(kept_err) < len(stderr):
        kept_err = kept_err + marker
    else:  # pragma: no cover - budget exhausted
        kept_out = marker[:max_chars]
    if len(kept_out) + len(kept_err) > max_chars:
        # Tiny limits smaller than the marker itself: hard-clamp to the budget.
        combined = (kept_out + kept_err)[:max_chars]
        return combined, ""
    return kept_out, kept_err


def parse_result_envelope(raw_stdout: str) -> dict[str, Any] | None:
    """Extract the runtime's JSON result envelope from container stdout."""
    index = raw_stdout.rfind(RESULT_MARKER)
    if index == -1:
        return None
    rest = raw_stdout[index + len(RESULT_MARKER) :]
    line = rest.splitlines()[0] if rest else ""
    if not line.strip():
        return None
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


class DockerSandbox:
    """Runs sandboxed Python code in a fresh, locked-down Docker container."""

    def __init__(
        self,
        *,
        image: str = DEFAULT_IMAGE,
        runtime_path: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
        docker_binary: str = "docker",
    ) -> None:
        self.image = image
        self.runtime_path = Path(runtime_path) if runtime_path else RUNTIME_PATH
        self.timeout = timeout
        self.max_output_chars = max_output_chars
        self.docker_binary = docker_binary

    def build_command(
        self,
        *,
        socket_path: Path,
        container_name: str,
    ) -> list[str]:
        """Build the hardened ``docker run`` command line."""
        cmd = [
            self.docker_binary,
            "run",
            "--rm",
            "-i",
            "--name",
            container_name,
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=16m",
            "--memory=128m",
            "--memory-swap=128m",
            "--cpus=0.5",
            "--pids-limit=32",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            "65534:65534",
        ]
        # Docker Desktop on macOS mounts host Unix sockets as 0660 root:root
        # inside the container regardless of host permissions; adding group 0
        # to the non-root user allows connecting without changing the UID.
        if sys.platform == "darwin":
            cmd.extend(["--group-add", "0"])
        cmd.extend(
            [
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "PYTHONUNBUFFERED=1",
                "-e",
                "HOME=/tmp",
                "-v",
                f"{socket_path}:/run/mcp.sock",
                "-v",
                f"{self.runtime_path}:/app/mcp_runtime.py:ro",
                self.image,
                "python",
                "/app/mcp_runtime.py",
            ]
        )
        return cmd

    async def run(
        self,
        code: str,
        *,
        socket_path: Path,
        timeout: float | None = None,
        max_output_chars: int | None = None,
    ) -> SandboxResult:
        """Execute ``code`` in a fresh container and return captured output."""
        lock = _sandbox_execution_lock()
        if lock is None:
            return await self._run_sandbox(
                code,
                socket_path=socket_path,
                timeout=timeout,
                max_output_chars=max_output_chars,
            )
        async with lock:
            return await self._run_sandbox(
                code,
                socket_path=socket_path,
                timeout=timeout,
                max_output_chars=max_output_chars,
            )

    async def _run_sandbox(
        self,
        code: str,
        *,
        socket_path: Path,
        timeout: float | None = None,
        max_output_chars: int | None = None,
    ) -> SandboxResult:
        effective_timeout = self.timeout if timeout is None else timeout
        output_limit = self.max_output_chars if max_output_chars is None else max_output_chars
        container_name = f"codemode-{uuid.uuid4().hex[:12]}"
        cmd = self.build_command(
            socket_path=socket_path,
            container_name=container_name,
        )
        started = time.perf_counter()

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            return SandboxResult(
                exit_code=127,
                stdout="",
                stderr="",
                duration_ms=elapsed,
                error=f"Failed to launch Docker sandbox: {exc}",
            )

        timed_out = False
        raw_out = b""
        raw_err = b""
        returncode = -1

        try:
            raw_out, raw_err = await asyncio.wait_for(
                proc.communicate(code.encode("utf-8")),
                timeout=effective_timeout,
            )
            returncode = proc.returncode if proc.returncode is not None else -1
        except TimeoutError:
            timed_out = True
            await self._kill_container(container_name, proc)
            returncode = 124
            # Capture whatever the container already emitted, if anything.
            raw_out, raw_err = await self._drain_process(proc)

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        decoded_out = raw_out.decode("utf-8", errors="replace")
        decoded_err = raw_err.decode("utf-8", errors="replace")

        if timed_out:
            message = f"Execution timed out after {effective_timeout:g}s; container killed"
            return SandboxResult(
                exit_code=124,
                stdout="",
                stderr=truncate_output("", message, output_limit)[1],
                duration_ms=elapsed_ms,
                timed_out=True,
                error=message,
            )

        envelope = parse_result_envelope(decoded_out)
        if envelope is not None:
            exit_code = int(envelope.get("exit_code", 0))
            stdout = str(envelope.get("stdout", ""))
            stderr = str(envelope.get("stderr", ""))
            stdout, stderr = truncate_output(stdout, stderr, output_limit)
            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_ms=elapsed_ms,
            )

        # No envelope: the container failed before the runtime could report.
        error: str | None
        if returncode == 137 or returncode == 139:
            error = f"Sandbox container terminated abnormally (exit code {returncode}); possible OOM"
        elif returncode == 125:
            error = "Docker failed to run the sandbox container"
        elif returncode != 0:
            error = f"Sandbox container exited with code {returncode} before reporting results"
        else:
            error = "Sandbox runtime produced no result envelope"
        stdout, stderr = truncate_output(decoded_out, decoded_err or error, output_limit)
        return SandboxResult(
            exit_code=returncode,
            stdout=stdout,
            stderr=stderr,
            duration_ms=elapsed_ms,
            error=error,
        )

    async def _kill_container(self, container_name: str, proc: asyncio.subprocess.Process) -> None:
        try:
            killer = await asyncio.create_subprocess_exec(
                self.docker_binary,
                "kill",
                container_name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=3.0)
        except (OSError, TimeoutError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=2.0)

    async def _drain_process(
        self, proc: asyncio.subprocess.Process
    ) -> tuple[bytes, bytes]:
        """Read any buffered output left on pipes without blocking long."""
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []

        async def _read(stream: asyncio.StreamReader | None, sink: list[bytes]) -> None:
            if stream is None:
                return
            while True:
                try:
                    chunk = await asyncio.wait_for(stream.read(65536), timeout=0.2)
                except (TimeoutError, asyncio.IncompleteReadError, OSError):
                    break
                if not chunk:
                    break
                sink.append(chunk)

        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                asyncio.gather(_read(proc.stdout, out_chunks), _read(proc.stderr, err_chunks)),
                timeout=1.0,
            )
        return b"".join(out_chunks), b"".join(err_chunks)
