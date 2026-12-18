"""Phase 2 schema discovery, bridge, and end-to-end gateway tests."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import random
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent

from bench.seed import reset_db
from bench.tasks import TASKS, TASKS_BY_ID
from codemode_mcp.bridge import BridgeServer, parse_tool_result, socket_workdir_parent
from codemode_mcp.gateway import CodeModeGateway, create_proxy_server
from codemode_mcp.schema_index import estimate_tokens
from tests.helpers import (
    ROOT,
    SERVER_SCRIPT,
    leftover_sandbox_containers,
    make_gateway,
)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    db = tmp_path / "mock.db"
    reset_db(db)
    return db


async def test_schema_discovery_returns_compact_billing_stubs(db_path: Path) -> None:
    gateway = make_gateway(db_path)
    await gateway.start()
    try:
        assert len(gateway.index) == 40
        output = gateway.search_tools("credit quota")
        stale_output = gateway.search_tools("stale deals")
    finally:
        await gateway.aclose()

    assert estimate_tokens(output) < 500
    assert len(output) < 2000
    assert "def get_credit_usage(workspace_id: str)" in output
    assert "def flag_overage_workspaces(" in output
    assert "def list_workspaces(" in output
    assert "def get_billing_summary(workspace_id: str)" in output
    # Compact stubs, not raw JSON Schema blobs.
    assert "anyOf" not in output
    assert '"properties"' not in output
    assert "properties" not in output

    assert "def list_deals(" in stale_output
    assert "def close_stale_issues(" in stale_output
    assert "pipeline:" in stale_output


async def test_gateway_proxy_exposes_exactly_two_tools(db_path: Path) -> None:
    gateway = make_gateway(db_path)
    await gateway.start()
    try:
        server = create_proxy_server(gateway)
        listed = server.list_tools()
        if inspect.isawaitable(listed):
            listed = await listed
        names = {tool.name for tool in listed}
    finally:
        await gateway.aclose()

    assert names == {"search_tools", "execute_code"}


async def test_execute_code_multi_step_loop_mutates_db_via_bridge(db_path: Path) -> None:
    gateway = make_gateway(db_path)
    await gateway.start()
    try:
        code = """
import json
deals = mcp.call("list_deals", stage="proposal", limit=200)
targets = deals[:3]
notes = []
for deal in targets:
    note = mcp.call(
        "add_note",
        entity_type="deal",
        entity_id=deal["id"],
        author="codemode-bot",
        body="Automated follow-up for " + deal["title"],
    )
    notes.append(note["id"])
print(json.dumps({"processed": len(targets), "deal_ids": [d["id"] for d in targets], "note_ids": notes}))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    summary = json.loads(payload["stdout"])
    assert summary["processed"] == 3
    assert len(summary["deal_ids"]) == 3
    assert payload["tool_calls_count"] == 4
    assert payload["duration_ms"] > 0

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT entity_type, entity_id, author, body FROM notes WHERE author = ?",
            ("codemode-bot",),
        ).fetchall()
    assert len(rows) == 3
    assert {row["entity_id"] for row in rows} == set(summary["deal_ids"])
    assert all(row["entity_type"] == "deal" for row in rows)


async def test_execute_code_solves_t06_in_single_script(db_path: Path) -> None:
    task = TASKS_BY_ID["T06_lead_issue_note_and_deal_advance"]
    gateway = make_gateway(db_path)
    await gateway.start()
    try:
        code = """
import json
leads = mcp.list_leads(email="maya.patel@acme.example", limit=10)
lead = leads[0]
issues = mcp.search_issues_by_email(email=lead["email"], status="open")
matches = [i for i in issues if i["priority"] in ("high", "urgent")]
if len(matches) != 1:
    raise RuntimeError(f"Expected exactly one open high-priority issue, found {len(matches)}")
issue_id = matches[0]["id"]
deals = mcp.list_deals(lead_id=lead["id"], stage="proposal", limit=100)
if len(deals) != 1:
    raise RuntimeError(f"Expected exactly one proposal deal, found {len(deals)}")
deal_id = deals[0]["id"]
mcp.call(
    "add_note",
    entity_type="lead",
    entity_id=lead["id"],
    author="support-ops",
    body=f"Escalation linked to issue {issue_id}",
)
mcp.call(
    "update_deal_stage",
    deal_id=deal_id,
    new_stage="negotiation",
    reason="Escalated support issue",
)
print(json.dumps({"lead_id": lead["id"], "issue_id": issue_id, "deal_id": deal_id}))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    assert payload["stderr"] == ""
    assert payload["tool_calls_count"] == 5
    final_answer = payload["stdout"].strip()
    with sqlite3.connect(db_path) as conn:
        ok, detail = task.verify(conn, final_answer)
    assert ok, detail


async def test_execute_code_handles_tool_error_gracefully_t20(db_path: Path) -> None:
    task = TASKS_BY_ID["T20_invalid_transition_error_recovery"]
    gateway = make_gateway(db_path)
    await gateway.start()
    try:
        code = """
import json
caught = None
try:
    mcp.call("update_deal_stage", deal_id="DL-002", new_stage="proposal")
except Exception as exc:
    caught = str(exc)
if caught is None:
    raise RuntimeError("Expected invalid stage transition to fail")
mcp.call(
    "add_note",
    entity_type="deal",
    entity_id="DL-002",
    author="sales-ops",
    body="Rejected transition: DL-002 cannot move from closed_won to proposal.",
)
deal = mcp.call("get_deal", deal_id="DL-002")
mcp.call(
    "create_audit_log",
    workspace_id=deal["workspace_id"],
    actor="sales-ops",
    action="stage_transition_rejected",
    details="Rejected stage transition closed_won -> proposal for deal DL-002.",
)
print(json.dumps({"rejected": True, "deal_id": "DL-002"}))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    assert payload["stderr"] == ""
    final_answer = payload["stdout"].strip()
    with sqlite3.connect(db_path) as conn:
        ok, detail = task.verify(conn, final_answer)
    assert ok, detail


class _FakeSession:
    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        if name == "explode":
            raise RuntimeError("upstream exploded")
        if name == "error_result":
            return CallToolResult(
                content=[TextContent(type="text", text="structured upstream failure")],
                isError=True,
            )
        if name == "structured":
            return CallToolResult(
                content=[TextContent(type="text", text="ignored")],
                structuredContent={"result": {"ok": True}},
            )
        if name == "plain_text":
            return CallToolResult(content=[TextContent(type="text", text="plain body")])
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps({"echo": arguments}))]
        )


class _SlowSession:
    async def call_tool(self, name: str, arguments: dict):
        await asyncio.sleep(1.0)
        return None


def test_parse_tool_result_handles_structured_text_and_error_results() -> None:
    assert parse_tool_result(
        CallToolResult(
            content=[],
            structuredContent={"result": [{"id": "X-1"}]},
        )
    ) == [{"id": "X-1"}]
    assert parse_tool_result(
        CallToolResult(content=[TextContent(type="text", text='{"a": 1}')])
    ) == {"a": 1}
    assert parse_tool_result(
        CallToolResult(content=[TextContent(type="text", text="plain body")])
    ) == "plain body"
    with pytest.raises(Exception, match="bad upstream"):
        parse_tool_result(
            CallToolResult(
                content=[TextContent(type="text", text="bad upstream")],
                isError=True,
            )
        )


async def test_bridge_handles_malformed_requests_upstream_errors_and_connection_reuse() -> None:
    session = _FakeSession()
    bridge = BridgeServer(
        session,
        allowed_tools={"echo", "structured", "plain_text", "explode", "error_result"},
        schemas={"echo": {"properties": {"value": {"type": "string"}}}},
        max_tool_calls=20,
    )
    await bridge.start()
    path = bridge.socket_path
    try:
        reader, writer = await asyncio.open_unix_connection(str(path))
        # 1) malformed JSON
        writer.write(b"{not json\n")
        await writer.drain()
        malformed = json.loads(await reader.readline())
        # 2) non-object JSON
        writer.write(b"[1, 2, 3]\n")
        await writer.drain()
        not_object = json.loads(await reader.readline())
        # 3) bad tool field type
        writer.write((json.dumps({"id": 3, "tool": 42, "args": {}}) + "\n").encode())
        await writer.drain()
        bad_tool_field = json.loads(await reader.readline())
        # 4) non-object args
        writer.write((json.dumps({"id": 4, "tool": "echo", "args": []}) + "\n").encode())
        await writer.drain()
        bad_args = json.loads(await reader.readline())
        # 5) successful request on the same persistent connection
        writer.write((json.dumps({"id": 5, "tool": "echo", "args": {"value": "hi"}}) + "\n").encode())
        await writer.drain()
        echo = json.loads(await reader.readline())
        # 6) second request reusing the same connection
        writer.write((json.dumps({"id": 6, "tool": "structured", "args": {}}) + "\n").encode())
        await writer.drain()
        structured = json.loads(await reader.readline())
        writer.write((json.dumps({"id": 7, "tool": "plain_text", "args": {}}) + "\n").encode())
        await writer.drain()
        plain = json.loads(await reader.readline())
        writer.write((json.dumps({"id": 8, "tool": "explode", "args": {}}) + "\n").encode())
        await writer.drain()
        exploded = json.loads(await reader.readline())
        writer.write((json.dumps({"id": 9, "tool": "error_result", "args": {}}) + "\n").encode())
        await writer.drain()
        tool_error = json.loads(await reader.readline())
        writer.close()
        await writer.wait_closed()

        # Concurrent independent connections are also served.
        first, second = await asyncio.gather(
            _bridge_request(path, {"id": 10, "tool": "echo", "args": {"value": "a"}}),
            _bridge_request(path, {"id": 11, "tool": "echo", "args": {"value": "b"}}),
        )
    finally:
        await bridge.close()

    assert malformed["ok"] is False and malformed["code"] == "bad_request"
    assert not_object["ok"] is False and not_object["code"] == "bad_request"
    assert bad_tool_field["ok"] is False and bad_tool_field["code"] == "bad_request"
    assert bad_args["ok"] is False and bad_args["code"] == "bad_request"
    assert echo == {"id": 5, "ok": True, "result": {"echo": {"value": "hi"}}}
    assert structured == {"id": 6, "ok": True, "result": {"ok": True}}
    assert plain == {"id": 7, "ok": True, "result": "plain body"}
    assert exploded["ok"] is False and exploded["id"] == 8
    assert "upstream exploded" in exploded["error"]
    assert tool_error["ok"] is False and tool_error["id"] == 9
    assert "structured upstream failure" in tool_error["error"]
    assert first["ok"] is True and first["result"] == {"echo": {"value": "a"}}
    assert second["ok"] is True and second["result"] == {"echo": {"value": "b"}}
    # Every validated call sent upstream counts (including error results and raised
    # exceptions); malformed/rejected requests never reach MCP or the counter.
    assert bridge.tool_calls_count == 7
    assert len(session.calls) == 7
    assert not path.exists()


async def test_bridge_owned_tempdir_is_removed_on_close() -> None:
    bridge = BridgeServer(_FakeSession(), allowed_tools={"echo"})
    await bridge.start()
    directory = bridge.socket_path.parent
    assert bridge.socket_path.exists()
    assert directory.exists()
    await bridge.close()
    assert not bridge.socket_path.exists()
    assert not directory.exists()


async def test_gateway_not_started_errors_and_search_edge_cases(db_path: Path) -> None:
    gateway = make_gateway(db_path)
    with pytest.raises(RuntimeError):
        gateway.search_tools("credit quota")
    with pytest.raises(RuntimeError):
        await gateway.execute_code("print(1)")

    await gateway.start()
    await gateway.start()  # idempotent
    try:
        with pytest.raises(TypeError):
            await gateway.execute_code(None)  # type: ignore[arg-type]

        no_match = gateway.search_tools("zzzzunknownterm")
        assert "No tools matched" in no_match
        assert "zzzzunknownterm" in no_match

        clamped = gateway.search_tools("credit quota", top_k=0)
        assert clamped.count("def ") == 1

        full = gateway.search_tools("credit quota", detail_level="full")
        assert "Workspace ID whose credit consumption" in full
        brief = gateway.search_tools("credit quota", detail_level="brief")
        assert "Workspace ID whose credit consumption" not in brief
        assert estimate_tokens(brief) < estimate_tokens(full)
    finally:
        await gateway.aclose()
        await gateway.aclose()  # idempotent close


async def test_execute_code_cleans_workdir_when_bridge_start_fails(
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = make_gateway(db_path)
    await gateway.start()
    before = set(socket_workdir_parent().glob("codemode-exec-*"))

    async def failing_start(self):
        raise RuntimeError("socket start boom")

    monkeypatch.setattr(BridgeServer, "start", failing_start)
    try:
        with pytest.raises(RuntimeError, match="socket start boom"):
            await gateway.execute_code("print(1)")
    finally:
        await gateway.aclose()

    after = set(socket_workdir_parent().glob("codemode-exec-*"))
    assert after == before


async def test_concurrent_execute_code_calls_share_upstream_safely(db_path: Path) -> None:
    gateway = make_gateway(db_path, exec_timeout=15.0)
    await gateway.start()

    def script(note_body: str) -> str:
        escaped = json.dumps(note_body)
        return f"""
import json
deals = mcp.list_deals(limit=1)
deal_id = deals[0]["id"]
note = mcp.call(
    "add_note",
    entity_type="deal",
    entity_id=deal_id,
    author="concurrent-bot",
    body={escaped},
)
print(json.dumps({{"deal_id": deal_id, "note_id": note["id"]}}))
"""

    try:
        first_raw, second_raw = await asyncio.gather(
            gateway.execute_code(script("concurrent note one")),
            gateway.execute_code(script("concurrent note two")),
        )
    finally:
        await gateway.aclose()

    first = json.loads(first_raw)
    second = json.loads(second_raw)
    for payload in (first, second):
        assert payload["exit_code"] == 0, payload
        assert payload["tool_calls_count"] == 2
        assert json.loads(payload["stdout"])["deal_id"]

    with sqlite3.connect(db_path) as conn:
        bodies = {
            row[0]
            for row in conn.execute("SELECT body FROM notes WHERE author = 'concurrent-bot'")
        }
    assert bodies == {"concurrent note one", "concurrent note two"}


async def _raw_request(socket_path: Path, raw: bytes) -> dict:
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    try:
        writer.write(raw)
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=5)
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()
    return json.loads(line)


async def test_bridge_survives_oversized_lines_partial_disconnects_and_fuzz() -> None:
    session = _FakeSession()
    bridge = BridgeServer(
        session,
        allowed_tools={"echo"},
        schemas={"echo": {"properties": {"value": {"type": "string"}}}},
        max_tool_calls=100,
    )
    await bridge.start()
    path = bridge.socket_path
    try:
        # >4MB request line must be rejected cleanly without dispatching.
        big_reader, big_writer = await asyncio.open_unix_connection(str(path))

        async def _write_oversized() -> None:
            try:
                chunk = b"x" * (256 * 1024)
                for _ in range(17):  # 4.25MB, no newline until the end
                    big_writer.write(chunk)
                    await big_writer.drain()
                big_writer.write(b"\n")
                await big_writer.drain()
            except (ConnectionError, OSError):
                pass

        writer_task = asyncio.create_task(_write_oversized())
        oversized_line = await asyncio.wait_for(big_reader.readline(), timeout=5)
        oversized = json.loads(oversized_line)
        await writer_task
        big_writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await big_writer.wait_closed()
        assert oversized["ok"] is False
        assert oversized["code"] == "bad_request"

        # Partial line followed by disconnect must not wedge or crash the server.
        partial_writer = (await asyncio.open_unix_connection(str(path)))[1]
        partial_writer.write(b'{"id": 99, "tool": "echo", "args": {"value": "partial')
        await partial_writer.drain()
        partial_writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await partial_writer.wait_closed()
        await asyncio.sleep(0.05)

        # Malformed / random payload fuzzing always yields a bad_request response.
        malformed: list[bytes] = [
            b"\xff\xfe\n",
            b"\n",
            b"   \n",
            b"null\n",
            b"[]\n",
            b"123\n",
            b'"str"\n',
            b"{}\n",
            b'{"id":1}\n',
            b'{"id":1,"tool":""}\n',
            b'{"id":1,"tool":"echo","args":[]}\n',
        ]
        rng = random.Random(1234)
        alphabet = b'{}[]",:abc123truefalsn\x01\xff'
        for _ in range(25):
            body = bytes(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
            malformed.append(b"<<" + body + b">>\n")
        for raw in malformed:
            response = await _raw_request(path, raw)
            assert response["ok"] is False, (raw, response)
            assert response["code"] == "bad_request", (raw, response)

        # Server is still healthy after all abuse and handles concurrent clients.
        requests = [
            _bridge_request(
                path,
                {"id": 100 + index, "tool": "echo", "args": {"value": f"v{index}"}},
            )
            for index in range(20)
        ]
        responses = await asyncio.gather(*requests)
    finally:
        await bridge.close()

    for index, response in enumerate(responses):
        assert response["ok"] is True
        assert response["id"] == 100 + index
        assert response["result"] == {"echo": {"value": f"v{index}"}}
    assert bridge.tool_calls_count == 20
    assert len(session.calls) == 20
    assert not path.exists()


async def test_gateway_works_with_different_upstream_server_and_per_call_timeout() -> None:
    generic_server = ROOT / "tests" / "fixtures" / "generic_mcp_server.py"
    gateway = CodeModeGateway(
        [sys.executable, str(generic_server)],
        call_timeout=0.3,
        exec_timeout=10.0,
    )
    await gateway.start()
    try:
        assert len(gateway.index) == 3
        stub = gateway.index.get("zebra_lookup")
        assert stub is not None
        assert stub.signature == (
            "def zebra_lookup("
            'kind: Literal["alpha", "beta"], '
            "flag: bool = False, "
            "tags: list[str] | None = None, "
            "count: int = 2"
            ") -> Any:"
        )
        assert stub.docstring == ""
        search = gateway.search_tools("zebra kind flag tags")
        assert "def zebra_lookup(" in search
        assert "flag: bool = False" in search
        assert "flag: bool = false" not in search
        assert "list_deals" not in search

        code = """
import json
out = {}
try:
    mcp.call("slow_echo", text="too slow", delay=1.0)
    out["slow"] = "RETURNED"
except Exception as exc:
    out["slow"] = str(exc)
try:
    mcp.call("explode", reason="boom")
    out["explode"] = "RETURNED"
except Exception as exc:
    out["explode"] = str(exc)
out["zebra"] = mcp.zebra_lookup(kind="alpha", flag=True, tags=["x"])
print(json.dumps(out))
"""
        payload = json.loads(await gateway.execute_code(code))
    finally:
        await gateway.aclose()

    assert payload["exit_code"] == 0, payload
    assert payload["stderr"] == ""
    assert payload["tool_calls_count"] == 3
    result = json.loads(payload["stdout"])
    assert "timed out" in result["slow"].lower()
    assert "intentional failure: boom" in result["explode"]
    assert result["zebra"] == {
        "kind": "alpha",
        "flag": True,
        "tags": ["x"],
        "count": 2,
    }


async def _run_reference_task_worker(
    worker_index: int,
    task_ids: list[str],
    tmp_path: Path,
    reference_source: str,
) -> list[tuple[str, str]]:
    db = tmp_path / f"reference_worker_{worker_index}.db"
    reset_db(db)
    gateway = make_gateway(db, max_tool_calls=300, exec_timeout=20.0)
    await gateway.start()
    failures: list[tuple[str, str]] = []
    try:
        for task_id in task_ids:
            reset_db(db)
            code = (
                reference_source
                + "\n\nimport asyncio as _aio\n"
                + "async def _bridge_call(tool, args=None):\n"
                + "    return mcp.call(tool, **(args or {}))\n"
                + f"print(_aio.run(REFERENCE_SOLUTIONS[{task_id!r}](_bridge_call)))\n"
            )
            payload = json.loads(await gateway.execute_code(code))
            if payload["exit_code"] != 0:
                failures.append(
                    (task_id, f"execute_code failed: {payload.get('stderr', '')[:400]}")
                )
                continue
            if payload["tool_calls_count"] < 1:
                failures.append((task_id, "expected at least one tool call"))
                continue
            conn = sqlite3.connect(db)
            try:
                ok, detail = TASKS_BY_ID[task_id].verify(conn, payload["stdout"].strip())
            finally:
                conn.close()
            if not ok:
                failures.append((task_id, f"verify failed: {detail}"))
    finally:
        await gateway.aclose()
    return failures


async def test_all_20_reference_tasks_succeed_through_execute_code_scripts(
    tmp_path: Path,
) -> None:
    reference_source = (ROOT / "bench" / "reference_solutions.py").read_text()
    task_ids = [task.id for task in TASKS]
    worker_results = await asyncio.gather(
        *(
            _run_reference_task_worker(
                worker_index,
                task_ids[worker_index::4],
                tmp_path,
                reference_source,
            )
            for worker_index in range(4)
        )
    )
    failures = [failure for result in worker_results for failure in result]
    assert failures == []


async def test_repeated_concurrent_executions_leave_no_leaks_and_upstream_healthy(
    tmp_path: Path,
) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    temp_root = socket_workdir_parent()
    before_dirs = set(temp_root.glob("codemode-*"))
    gateway = make_gateway(db, exec_timeout=15.0)
    await gateway.start()
    payloads: list[dict] = []
    try:
        code = (
            'pipelines = mcp.list_pipelines()\n'
            'workspaces = mcp.list_workspaces(limit=100)\n'
            'print(len(pipelines), len(workspaces))\n'
        )
        for _ in range(4):
            batch = await asyncio.gather(
                *(gateway.execute_code(code) for _ in range(5))
            )
            payloads.extend(json.loads(raw) for raw in batch)
        final = json.loads(
            await gateway.execute_code('print("alive", len(mcp.list_pipelines()))')
        )
    finally:
        await gateway.aclose()

    assert len(payloads) == 20
    for payload in payloads:
        assert payload["exit_code"] == 0, payload
        assert payload["tool_calls_count"] == 2
        pipeline_count, workspace_count = payload["stdout"].split()
        assert int(pipeline_count) >= 1
        assert int(workspace_count) == 15

    assert final["exit_code"] == 0, final
    assert final["stdout"].startswith("alive ")
    assert final["tool_calls_count"] == 1

    after_dirs = set(temp_root.glob("codemode-*"))
    assert after_dirs - before_dirs == set()
    assert leftover_sandbox_containers() == []


async def test_cli_proxy_serves_exactly_two_tools_over_mcp_stdio(db_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "codemode_mcp",
            "--mock-db",
            str(db_path),
            "--exec-timeout",
            "10",
            "--upstream",
            sys.executable,
            str(SERVER_SCRIPT),
        ],
        env={**os.environ},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert {tool.name for tool in tools} == {"search_tools", "execute_code"}

        search_result = await session.call_tool("search_tools", {"query": "credit quota"})
        assert not search_result.isError
        search_text = "".join(
            getattr(content, "text", "") for content in search_result.content
        )
        assert "def get_credit_usage(" in search_text
        assert estimate_tokens(search_text) < 500

        exec_result = await session.call_tool(
            "execute_code",
            {
                "code": (
                    'rows = mcp.list_workspaces(limit=100)\n'
                    'print("workspace_count=" + str(len(rows)))\n'
                )
            },
        )
        assert not exec_result.isError
        exec_text = "".join(
            getattr(content, "text", "") for content in exec_result.content
        )
        payload = json.loads(exec_text)
        assert payload["exit_code"] == 0, payload
        assert "workspace_count=15" in payload["stdout"]
        assert payload["tool_calls_count"] == 1


def test_cli_check_connects_and_searches_without_mcp_client(db_path: Path) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "codemode_mcp",
            "--mock-db",
            str(db_path),
            "--check",
            "--check-query",
            "credit quota",
            "--upstream",
            sys.executable,
            str(SERVER_SCRIPT),
        ],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "FASTMCP_LOG_LEVEL": "ERROR"},
    )
    assert "Connected: 40 upstream tools indexed" in completed.stdout
    assert "search_tools('credit quota', top_k=5):" in completed.stdout
    assert "def get_credit_usage(workspace_id: str)" in completed.stdout


async def _bridge_request(socket_path: Path, payload: dict) -> dict:
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    writer.write((json.dumps(payload) + "\n").encode("utf-8"))
    await writer.drain()
    line = await reader.readline()
    writer.close()
    await writer.wait_closed()
    return json.loads(line)


async def test_bridge_validates_allowlist_args_and_per_call_timeout() -> None:
    bridge = BridgeServer(
        _SlowSession(),
        allowed_tools={"slow_tool"},
        schemas={
            "slow_tool": {
                "properties": {"x": {"type": "string"}},
                "required": ["x"],
            }
        },
        max_tool_calls=5,
        per_call_timeout=0.1,
    )
    await bridge.start()
    try:
        blocked = await _bridge_request(
            bridge.socket_path,
            {"id": 1, "tool": "list_deals", "args": {}},
        )
        missing_arg = await _bridge_request(
            bridge.socket_path,
            {"id": 2, "tool": "slow_tool", "args": {}},
        )
        unknown_arg = await _bridge_request(
            bridge.socket_path,
            {"id": 3, "tool": "slow_tool", "args": {"x": "a", "bogus": 1}},
        )
        timed_out = await _bridge_request(
            bridge.socket_path,
            {"id": 4, "tool": "slow_tool", "args": {"x": "a"}},
        )
    finally:
        await bridge.close()

    assert blocked["ok"] is False and blocked["id"] == 1
    assert blocked["code"] == "tool_not_allowed"
    assert missing_arg["ok"] is False and missing_arg["code"] == "invalid_arguments"
    assert unknown_arg["ok"] is False and unknown_arg["code"] == "invalid_arguments"
    assert timed_out["ok"] is False and timed_out["id"] == 4
    assert timed_out["code"] == "tool_timeout"
    assert bridge.tool_calls_count == 1
    assert bridge.call_log == [{"tool": "slow_tool", "args": {"x": "a"}}]
    assert not bridge.socket_path.exists()
