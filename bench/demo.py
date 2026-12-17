"""Deterministic Code-Mode gateway demo for the Tier-3 fan-out task T11.

Runs a real Docker sandboxed ``execute_code`` call through the gateway against
the mock upstream MCP server, then verifies the resulting database mutations
with the same deterministic verifier used by the benchmark. No LLM API key is
required, so this doubles as a reproducible smoke test for ``docs/demo.gif``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

from bench.seed import reset_db
from bench.tasks import TASKS_BY_ID
from codemode_mcp.gateway import CodeModeGateway

SERVER_SCRIPT = Path(__file__).with_name("mock_mcp_server.py")

FANOUT_CODE = """
import json

workspaces = mcp.call("list_workspaces", limit=100)
qualifying = [
    w for w in workspaces
    if w["credits_used"] * 10 > w["monthly_credit_limit"] * 9
]
qualifying.sort(key=lambda w: w["id"])

for ws in qualifying:
    pct = ws["credits_used"] / ws["monthly_credit_limit"] * 100
    mcp.call(
        "create_audit_log",
        workspace_id=ws["id"],
        actor="ops-bot",
        action="overage_warning",
        details=f"Workspace {ws['id']} at {pct:.1f}% credit usage requires renewal outreach.",
    )
    mcp.call(
        "add_note",
        entity_type="workspace",
        entity_id=ws["id"],
        author="ops-bot",
        body="High-priority renewal outreach required.",
    )

print(json.dumps({
    "flagged": [w["id"] for w in qualifying],
    "count": len(qualifying),
}, indent=2))
"""


async def run_demo() -> int:
    task = TASKS_BY_ID["T11_overage_workspace_fanout"]
    with tempfile.TemporaryDirectory(prefix="codemode-demo-") as tmp:
        db_path = Path(tmp) / "mock.db"
        reset_db(db_path)

        gateway = CodeModeGateway(
            [sys.executable, str(SERVER_SCRIPT)],
            upstream_env={"MOCK_DB_PATH": str(db_path), "FASTMCP_LOG_LEVEL": "ERROR"},
        )
        await gateway.start()
        try:
            print("codemode-mcp | deterministic Code-Mode demo")
            print(f"Task: {task.id} (tier: {task.tier})")
            print(f"Upstream MCP tools indexed: {len(gateway.index or [])}")
            print("Gateway tools exposed: 2 (search_tools, execute_code)")
            print()
            print('Turn 1 | search_tools("workspace credit usage audit log note")')
            stubs = gateway.search_tools("workspace credit usage audit log note", top_k=4)
            for line in stubs.splitlines():
                print(f"  {line}")
            print()
            print("Turn 2 | execute_code(<fan-out Python script in Docker sandbox>)")
            raw = await gateway.execute_code(FANOUT_CODE)
            payload = json.loads(raw)
            print(f"  exit_code={payload['exit_code']}  mcp_calls={payload['tool_calls_count']}  "
                  f"duration_ms={payload['duration_ms']}")
            for line in payload["stdout"].splitlines():
                print(f"  {line}")
            if payload["exit_code"] != 0:
                print(payload["stderr"], file=sys.stderr)
                return 1
            final_answer = payload["stdout"].strip()
        finally:
            await gateway.aclose()

        with sqlite3.connect(db_path) as conn:
            passed, detail = task.verify(conn, final_answer)
        print()
        print(f"Verifier: {'PASS' if passed else 'FAIL'} - {detail}")
        print(f"Result: solved in 2 gateway turns ({payload['tool_calls_count']} MCP calls "
              "inside one sandbox execution)")
        return 0 if passed else 1


def main() -> None:
    raise SystemExit(asyncio.run(run_demo()))


if __name__ == "__main__":
    main()
