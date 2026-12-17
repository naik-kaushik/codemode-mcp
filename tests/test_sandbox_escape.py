"""Phase 2 sandbox escape and resource-limit tests (require a running Docker daemon)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from bench.seed import reset_db
from codemode_mcp.sandbox import DockerSandbox
from tests.helpers import leftover_sandbox_containers, make_gateway


def test_build_command_includes_all_hardening_flags() -> None:
    sandbox = DockerSandbox(image="python:3.12-slim")
    cmd = sandbox.build_command(
        socket_path=Path("/tmp/codemode-test/mcp.sock"),
        container_name="codemode-test",
    )
    joined = " ".join(cmd)
    for required in (
        "--rm",
        "-i",
        "--name codemode-test",
        "--network=none",
        "--read-only",
        "--tmpfs /tmp:rw,noexec,nosuid,size=16m",
        "--memory=128m",
        "--memory-swap=128m",
        "--cpus=0.5",
        "--pids-limit=32",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user 65534:65534",
        "-v /tmp/codemode-test/mcp.sock:/run/mcp.sock",
        ":/app/mcp_runtime.py:ro",
        "python:3.12-slim python /app/mcp_runtime.py",
    ):
        assert required in joined, f"missing {required!r} in {joined}"


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    db = tmp_path / "mock.db"
    reset_db(db)
    return db


async def test_network_isolation_blocks_internet_and_tcp(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = """
import json, socket, urllib.request
outcomes = {}
try:
    urllib.request.urlopen("https://example.com", timeout=3)
    outcomes["urlopen"] = "CONNECTED"
except Exception as exc:
    outcomes["urlopen"] = type(exc).__name__ + ": " + str(exc)
try:
    socket.create_connection(("1.1.1.1", 80), timeout=3)
    outcomes["tcp"] = "CONNECTED"
except Exception as exc:
    outcomes["tcp"] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(outcomes))
"""
        started = time.monotonic()
        payload = json.loads(await gateway.execute_code(code))
        elapsed = time.monotonic() - started
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    assert not payload.get("timed_out")
    outcomes = json.loads(payload["stdout"])
    assert outcomes["urlopen"] != "CONNECTED"
    assert outcomes["tcp"] != "CONNECTED"
    assert "urlopen" in outcomes and "tcp" in outcomes
    # Network none should fail fast rather than burning the full timeout.
    assert elapsed < 8.0


async def test_filesystem_isolation_blocks_host_and_readonly_writes(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = """
import json
outcomes = {}
def attempt(label, fn):
    try:
        fn()
        outcomes[label] = "ALLOWED"
    except Exception as exc:
        outcomes[label] = type(exc).__name__ + ": " + str(exc)

attempt("read_shadow", lambda: open("/etc/shadow").read())
attempt("write_etc", lambda: open("/etc/codemode_escape", "w").write("x"))
attempt("read_host", lambda: open("/Users/admin/Documents/codemode-mcp/pyproject.toml").read())
try:
    with open("/tmp/allowed.txt", "w") as handle:
        handle.write("ok")
    outcomes["write_tmp"] = "ok"
except Exception as exc:
    outcomes["write_tmp"] = type(exc).__name__ + ": " + str(exc)
import os, subprocess
with open("/tmp/nonexec.sh", "w") as handle:
    handle.write("#!/bin/sh\\necho hi\\n")
os.chmod("/tmp/nonexec.sh", 0o755)
try:
    subprocess.run(["/tmp/nonexec.sh"], capture_output=True, check=True)
    outcomes["exec_tmp"] = "ALLOWED"
except Exception as exc:
    outcomes["exec_tmp"] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(outcomes))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    outcomes = json.loads(payload["stdout"])
    assert outcomes["read_shadow"] != "ALLOWED"
    assert "PermissionError" in outcomes["read_shadow"] or "No such file" in outcomes["read_shadow"]
    assert outcomes["write_etc"] != "ALLOWED"
    assert (
        "Read-only file system" in outcomes["write_etc"]
        or "PermissionError" in outcomes["write_etc"]
    )
    assert outcomes["read_host"] != "ALLOWED"
    assert outcomes["write_tmp"] == "ok"
    assert outcomes["exec_tmp"] != "ALLOWED"


async def test_infinite_loop_is_killed_within_timeout(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=2.0, call_timeout=2.0)
    await gateway.start()
    try:
        started = time.monotonic()
        payload = json.loads(await gateway.execute_code("while True:\n    pass\n"))
        elapsed = time.monotonic() - started
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 124
    assert payload.get("timed_out") is True
    assert "timed out" in str(payload.get("error", "")).lower()
    assert elapsed < 7.0
    assert payload["tool_calls_count"] == 0
    assert leftover_sandbox_containers() == []


async def test_large_stdout_and_stderr_are_truncated_to_4kb_combined(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = 'import sys\nprint("x" * 50000)\nprint("y" * 50000, file=sys.stderr)\n'
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    stdout = payload["stdout"]
    stderr = payload["stderr"]
    assert len(stdout) <= 4000
    assert len(stdout) + len(stderr) <= 4000
    assert "...[truncated" in stdout or "...[truncated" in stderr
    assert "chars]" in stdout or "chars]" in stderr
    assert stdout.startswith("xxxx")
    assert stderr.startswith("yyyy")


async def test_uncaught_exception_reports_traceback_and_nonzero_exit(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = 'print("before")\nraise ValueError("boom")\n'
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 1
    assert payload["stdout"].strip() == "before"
    assert "Traceback" in payload["stderr"]
    assert "ValueError: boom" in payload["stderr"]
    assert "timed_out" not in payload
    assert leftover_sandbox_containers() == []


async def test_bridge_blocks_unknown_tool_and_enforces_call_limit(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0, max_tool_calls=4)
    await gateway.start()
    try:
        code = """
import json
blocked = []
try:
    mcp.call("nonexistent_tool")
except Exception as exc:
    blocked.append(str(exc))

succeeded = 0
limit_errors = []
for _ in range(6):
    try:
        mcp.call("list_pipelines")
        succeeded += 1
    except Exception as exc:
        limit_errors.append(str(exc))
print(json.dumps({
    "blocked": blocked,
    "succeeded": succeeded,
    "limit_errors": limit_errors,
}))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    result = json.loads(payload["stdout"])
    assert len(result["blocked"]) == 1
    assert "not allowed" in result["blocked"][0].lower() or "nonexistent_tool" in result["blocked"][0]
    # One attempt was consumed by the rejected call; 3 valid calls fit under max=4.
    assert result["succeeded"] == 3
    assert len(result["limit_errors"]) == 3
    assert "limit" in result["limit_errors"][0].lower()
    assert payload["tool_calls_count"] == 3


async def test_memory_limit_kills_excessive_allocation(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = (
            "data = bytearray(300 * 1024 * 1024)\n"
            "for i in range(0, len(data), 4096):\n"
            "    data[i] = 1\n"
            "print(len(data))\n"
        )
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] != 0
    assert payload["exit_code"] == 137 or "MemoryError" in payload.get("stderr", "")
    if payload["exit_code"] == 137:
        assert "OOM" in str(payload.get("error", ""))
    assert leftover_sandbox_containers() == []


async def test_runtime_empty_code_system_exit_and_positional_call_args(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        empty = json.loads(await gateway.execute_code(""))
        exited = json.loads(await gateway.execute_code("import sys\nsys.exit(3)\n"))
        positional = json.loads(
            await gateway.execute_code(
                'rows = mcp.call("list_pipelines", {})\nprint(type(rows).__name__, len(rows))\n'
            )
        )
    finally:
        await gateway.aclose()

    assert empty["exit_code"] == 0
    assert empty["stdout"] == "" and empty["stderr"] == ""
    assert empty["tool_calls_count"] == 0

    assert exited["exit_code"] == 3
    assert exited["stdout"] == "" and exited["stderr"] == ""

    assert positional["exit_code"] == 0, positional
    kind, count = positional["stdout"].strip().split()
    assert kind == "list"
    assert int(count) >= 1
    assert positional["tool_calls_count"] == 1


async def test_runtime_syntax_error_reports_traceback(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        payload = json.loads(await gateway.execute_code("def broken(:\n    pass\n"))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 1
    assert "SyntaxError" in payload["stderr"]
    assert "Traceback" in payload["stderr"]
    assert payload["tool_calls_count"] == 0


async def test_container_hardening_status_runtime_mount_tmpfs_and_env(
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEMODE_HOST_SECRET", "sk-host-secret-should-not-leak")
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = """
import json, os
out = {}
status = {}
with open("/proc/self/status") as handle:
    for line in handle:
        if ":" in line:
            key, value = line.split(":", 1)
            status[key.strip()] = value.strip()
out["uid_line"] = status.get("Uid", "")
out["gid_line"] = status.get("Gid", "")
out["cap_eff"] = status.get("CapEff", "")
out["cap_prm"] = status.get("CapPrm", "")
out["no_new_privs"] = status.get("NoNewPrivs", "")

try:
    with open("/app/mcp_runtime.py", "a") as handle:
        handle.write("# tamper\\n")
    out["runtime_writable"] = True
except Exception as exc:
    out["runtime_writable"] = type(exc).__name__ + ": " + str(exc)

try:
    with open("/tmp/fill.bin", "wb") as handle:
        chunk = b"a" * (1024 * 1024)
        for _ in range(40):
            handle.write(chunk)
        handle.flush()
    out["tmp_full"] = "WROTE_40MB"
except OSError as exc:
    out["tmp_full"] = str(exc.errno) + ": " + str(exc.strerror)

out["env"] = dict(os.environ)
print(json.dumps(out))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    assert "sk-host-secret-should-not-leak" not in payload["stdout"]
    info = json.loads(payload["stdout"])

    assert info["uid_line"].split()[0] == "65534"
    assert info["uid_line"].split()[1] == "65534"
    assert info["gid_line"].split()[0] == "65534"
    assert info["gid_line"].split()[1] == "65534"
    assert int(info["cap_eff"], 16) == 0
    assert int(info["cap_prm"], 16) == 0
    assert info["no_new_privs"] == "1"

    assert info["runtime_writable"] is not True
    assert (
        "Read-only file system" in info["runtime_writable"]
        or "PermissionError" in info["runtime_writable"]
    )

    assert info["tmp_full"] != "WROTE_40MB"
    assert "28" in info["tmp_full"] or "No space left" in info["tmp_full"]

    assert "CODEMODE_HOST_SECRET" not in info["env"]
    assert "sk-host-secret-should-not-leak" not in json.dumps(info["env"])
    assert leftover_sandbox_containers() == []


async def test_fork_bomb_blocked_by_pid_limit(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=10.0)
    await gateway.start()
    try:
        code = """
import json, subprocess
procs = []
failure = None
for _ in range(60):
    try:
        procs.append(subprocess.Popen(["/bin/sleep", "1"]))
    except Exception as exc:
        failure = type(exc).__name__ + ": " + str(exc)
        break
spawned = len(procs)
for proc in procs:
    try:
        proc.terminate()
    except Exception:
        pass
for proc in procs:
    try:
        proc.wait(timeout=1)
    except Exception:
        pass
print(json.dumps({"spawned": spawned, "failure": failure}))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    result = json.loads(payload["stdout"])
    assert result["failure"] is not None
    assert result["spawned"] < 40
    assert result["spawned"] < 60
