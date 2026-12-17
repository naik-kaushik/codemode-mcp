"""Phase 1 mock server tests: tool schemas, deterministic seed, reads, writes, errors."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from bench.seed import reset_db, snapshot_db
from tests.helpers import make_caller, mock_session


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_reset_db_is_byte_deterministic_and_restores_state(tmp_path: Path) -> None:
    db1 = tmp_path / "one.db"
    db2 = tmp_path / "two.db"
    reset_db(db1)
    reset_db(db2)
    assert _sha(db1) == _sha(db2)

    with sqlite3.connect(db1) as conn:
        baseline = snapshot_db(conn)
        counts = {table: len(rows) for table, rows in baseline.items()}
    assert counts == {
        "workspaces": 15,
        "leads": 60,
        "deals": 80,
        "notes": 5,
        "repos": 5,
        "issues": 60,
        "issue_comments": 61,
        "pull_requests": 25,
        "invoices": 20,
        "audit_logs": 8,
    }
    assert len(json.dumps(baseline["deals"])) > 8000
    assert len(json.dumps(baseline["leads"])) > 6000

    with sqlite3.connect(db1) as conn:
        conn.execute("UPDATE deals SET stage = 'closed_lost' WHERE id = 'DL-001'")
        conn.execute("DELETE FROM leads WHERE id = 'LD-060'")
        conn.commit()
    reset_db(db1)
    assert _sha(db1) == _sha(db2)
    with sqlite3.connect(db1) as conn:
        assert snapshot_db(conn) == baseline


async def test_tools_list_exposes_40_rich_schemas(tmp_path: Path) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    async with mock_session(db) as session:
        result = await session.list_tools()
    tools = result.tools
    assert len(tools) == 40
    names = {t.name for t in tools}
    assert {"list_leads", "update_deal_stage", "merge_duplicate_leads", "get_repo_health",
            "flag_overage_workspaces", "get_billing_summary"} <= names

    serialized = json.dumps([t.model_dump() for t in tools])
    # Rich Field descriptions make the 40-tool schema payload intentionally heavy.
    assert len(serialized) > 20_000

    by_name = {t.name: t for t in tools}
    list_deals = by_name["list_deals"]
    assert list_deals.description and "deal" in list_deals.description.lower()
    props = list_deals.inputSchema["properties"]
    for param in ("pipeline", "stage", "owner", "limit"):
        assert param in props
        assert props[param].get("description")
    assert by_name["adjust_workspace_credits"].inputSchema["properties"]["delta"]["description"]
    assert "entity_type" in by_name["add_note"].inputSchema["properties"]


async def test_read_tools_return_full_records(tmp_path: Path) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    async with mock_session(db) as session:
        call = make_caller(session)
        leads = await call("list_leads", {"limit": 5})
        assert len(leads) == 5
        assert leads[0]["id"] == "LD-001"
        assert set(leads[0]) >= {"email", "company", "status", "owner", "created_at"}

        maya = await call("search_leads", {"query": "maya.patel@acme.example"})
        assert [lead["id"] for lead in maya] == ["LD-001"]

        proposal = await call("list_deals", {"stage": "proposal", "pipeline": "Enterprise Sales"})
        assert any(d["id"] == "DL-001" for d in proposal)
        deal = await call("get_deal", {"deal_id": "DL-001"})
        assert deal["value_usd"] == 48000

        issues = await call("list_issues", {"repo_id": "RP-01", "priority": "urgent"})
        assert any(i["id"] == "ISS-001" and "billing" in i["labels"] for i in issues)

        overdue = await call("get_overdue_invoices", {})
        assert len(overdue) == 9 and sum(i["amount_usd"] for i in overdue) == 163000

        usage = await call("get_credit_usage", {"workspace_id": "WS-004"})
        assert usage["percent_used"] == 90.0 and usage["over_limit"] is False

        summary = await call("get_billing_summary", {"workspace_id": "WS-007"})
        assert summary["over_limit"] is True
        assert summary["overdue_balance_usd"] == 30000

        health = await call("get_repo_health", {"repo_id": "RP-01"})
        assert health["name"] == "payments-api" and health["merged_pr_count"] >= 1

        pipelines = await call("list_pipelines", {})
        assert [p["name"] for p in pipelines] == [
            "Enterprise Sales", "SMB Self-Serve", "Partner Channel"
        ]


async def test_write_tools_mutate_database(tmp_path: Path) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    async with mock_session(db) as session:
        call = make_caller(session)

        lead = await call("create_lead", {
            "name": "Elena Fischer",
            "email": "elena.fischer@nordwind.example",
            "company": "Nordwind GmbH",
            "workspace_id": "WS-002",
            "owner": "Priya Shah",
        })
        assert lead["id"] == "LD-061" and lead["status"] == "new"

        updated = await call("update_lead_status", {
            "lead_id": lead["id"], "new_status": "qualified", "reason": "Budget confirmed"
        })
        assert updated["status"] == "qualified" and updated["previous_status"] == "new"

        deal = await call("create_deal", {
            "lead_id": lead["id"],
            "title": "Nordwind Annual License",
            "pipeline": "Enterprise Sales",
            "stage": "qualification",
            "value_usd": 42000,
            "owner": "Priya Shah",
        })
        assert deal["id"] == "DL-081" and deal["workspace_id"] == "WS-002"
        advanced = await call("update_deal_stage", {
            "deal_id": deal["id"], "new_stage": "proposal"
        })
        assert advanced["stage"] == "proposal" and advanced["previous_stage"] == "qualification"
        reassigned = await call("assign_deal_owner", {
            "deal_id": deal["id"], "new_owner": "Marcus Reed"
        })
        assert reassigned["owner"] == "Marcus Reed" and reassigned["previous_owner"] == "Priya Shah"

        note = await call("add_note", {
            "entity_type": "deal",
            "entity_id": deal["id"],
            "author": "support-ops",
            "body": "Follow-up scheduled.",
        })
        assert note["id"] == "NOTE-006"
        notes = await call("list_notes", {"entity_type": "deal", "entity_id": deal["id"]})
        assert len(notes) == 1

        issue = await call("create_issue", {
            "repo_id": "RP-02",
            "title": "Export button freezes",
            "reporter_email": "support@enterprise.example",
            "priority": "high",
            "labels": ["bug", "tech-debt"],
            "status": "open",
        })
        assert issue["id"] == "ISS-061" and issue["labels"] == ["bug", "tech-debt"]
        comment = await call("add_issue_comment", {
            "issue_id": issue["id"], "author": "support-bot", "body": "Investigating."
        })
        assert comment["id"].startswith("CMT-")
        labeled = await call("add_issue_label", {"issue_id": issue["id"], "label": "customer-reported"})
        assert labeled["added"] is True
        again = await call("add_issue_label", {"issue_id": issue["id"], "label": "customer-reported"})
        assert again["added"] is False
        assigned = await call("assign_issue", {"issue_id": issue["id"], "assignee": "Devon Lee"})
        assert assigned["assignee"] == "Devon Lee"
        reprioritized = await call("update_issue", {"issue_id": issue["id"], "priority": "urgent"})
        assert reprioritized["priority"] == "urgent"
        issue_comments = await call("list_issue_comments", {"issue_id": issue["id"]})
        assert [c["body"] for c in issue_comments] == ["Investigating."]

        adjusted = await call("adjust_workspace_credits", {
            "workspace_id": "WS-010", "delta": -500, "reason": "Refund"
        })
        assert adjusted["credits_used"] == 4500 and adjusted["previous_credits_used"] == 5000
        audit = await call("create_audit_log", {
            "workspace_id": "WS-010",
            "actor": "billing-bot",
            "action": "credit_adjustment",
            "details": "Adjusted credits for WS-010 by -500.",
        })
        assert audit["id"].startswith("AUD-")
        logs = await call("list_audit_logs", {"workspace_id": "WS-010"})
        assert any(log["action"] == "credit_adjustment" for log in logs)

        merged = await call("merge_duplicate_leads", {
            "primary_lead_id": "LD-059",
            "duplicate_lead_id": "LD-060",
            "performed_by": "data-ops",
        })
        assert merged["duplicate_lead"]["status"] == "merged"
        assert "DL-019" in merged["deals_moved"]
        assert merged["notes_moved"] == 1

        flagged = await call("flag_overage_workspaces", {"actor": "billing-bot"})
        assert sorted(item["workspace_id"] for item in flagged) == ["WS-007", "WS-009"]
        overage_logs = await call("list_audit_logs", {"action": "overage_flagged"})
        assert len(overage_logs) == 2

        owner_summary = await call("get_owner_summary", {"owner": "Priya Shah"})
        assert owner_summary["owner"] == "Priya Shah"
        assert owner_summary["closed_won_revenue_usd"] == 260000


async def test_all_40_tools_are_callable(tmp_path: Path) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    async with mock_session(db) as session:
        call = make_caller(session)
        calls: list[tuple[str, dict]] = [
            ("list_leads", {"limit": 2}),
            ("get_lead", {"lead_id": "LD-001"}),
            ("search_leads", {"query": "Maya"}),
            (
                "create_lead",
                {
                    "name": "Smoke Lead",
                    "email": "smoke.lead@example.com",
                    "company": "Smoke Co",
                    "workspace_id": "WS-001",
                    "owner": "Priya Shah",
                },
            ),
            ("update_lead_status", {"lead_id": "LD-005", "new_status": "disqualified"}),
            ("list_deals", {"limit": 2}),
            ("get_deal", {"deal_id": "DL-001"}),
            (
                "create_deal",
                {
                    "lead_id": "LD-001",
                    "title": "Smoke Deal",
                    "pipeline": "Enterprise Sales",
                    "stage": "qualification",
                    "value_usd": 5000,
                    "owner": "Priya Shah",
                },
            ),
            ("update_deal_stage", {"deal_id": "DL-081", "new_stage": "proposal"}),
            ("assign_deal_owner", {"deal_id": "DL-081", "new_owner": "Marcus Reed"}),
            ("list_pipelines", {}),
            (
                "add_note",
                {
                    "entity_type": "deal",
                    "entity_id": "DL-081",
                    "author": "smoke-bot",
                    "body": "Smoke note.",
                },
            ),
            ("list_notes", {"entity_id": "DL-081"}),
            (
                "merge_duplicate_leads",
                {"primary_lead_id": "LD-059", "duplicate_lead_id": "LD-060"},
            ),
            ("get_owner_summary", {"owner": "Priya Shah"}),
            ("list_repos", {}),
            ("list_issues", {"limit": 2}),
            ("get_issue", {"issue_id": "ISS-010"}),
            (
                "create_issue",
                {
                    "repo_id": "RP-02",
                    "title": "Smoke issue",
                    "reporter_email": "smoke@example.com",
                    "priority": "medium",
                    "labels": ["smoke"],
                },
            ),
            ("update_issue", {"issue_id": "ISS-061", "priority": "high"}),
            (
                "add_issue_comment",
                {"issue_id": "ISS-061", "author": "smoke-bot", "body": "Smoke comment."},
            ),
            ("list_issue_comments", {"issue_id": "ISS-061"}),
            ("add_issue_label", {"issue_id": "ISS-061", "label": "triaged"}),
            ("assign_issue", {"issue_id": "ISS-061", "assignee": "Devon Lee"}),
            ("list_prs", {"limit": 2}),
            ("get_pr", {"pr_id": "PR-002"}),
            ("get_pr_stats", {"repo_id": "RP-02", "status": "merged"}),
            (
                "close_stale_issues",
                {"cutoff_date": "2026-04-20", "repo_id": "RP-05", "dry_run": True},
            ),
            ("search_issues_by_email", {"email": "maya.patel@acme.example"}),
            ("get_repo_health", {"repo_id": "RP-01"}),
            ("list_workspaces", {}),
            ("get_workspace", {"workspace_id": "WS-001"}),
            ("get_credit_usage", {"workspace_id": "WS-001"}),
            (
                "adjust_workspace_credits",
                {"workspace_id": "WS-010", "delta": -500, "reason": "Smoke refund"},
            ),
            ("list_invoices", {"status": "overdue"}),
            ("get_overdue_invoices", {}),
            (
                "create_audit_log",
                {
                    "workspace_id": "WS-001",
                    "actor": "smoke-bot",
                    "action": "smoke_test",
                    "details": "Smoke audit entry.",
                },
            ),
            ("list_audit_logs", {"workspace_id": "WS-001"}),
            ("flag_overage_workspaces", {"actor": "billing-bot"}),
            ("get_billing_summary", {"workspace_id": "WS-007"}),
        ]
        called: list[str] = []
        for name, args in calls:
            result = await call(name, args)
            assert result is not None, f"{name} returned None"
            called.append(name)
        tools = await session.list_tools()
        assert len(called) == 40
        assert len(set(called)) == 40
        assert set(called) == {tool.name for tool in tools.tools}

        stats = await call("get_pr_stats", {"repo_id": "RP-02", "status": "merged"})
        assert stats["total_churn"] == 4620
        dry = await call(
            "close_stale_issues",
            {"cutoff_date": "2026-04-20", "repo_id": "RP-05", "dry_run": True},
        )
        assert dry["dry_run"] is True
        assert "ISS-006" in dry["would_close"]
        pr = await call("get_pr", {"pr_id": "PR-002"})
        assert pr["deletions"] == 640


async def test_tool_errors_are_structured(tmp_path: Path) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    async with mock_session(db) as session:
        call = make_caller(session)
        for tool, args, expected in [
            ("get_deal", {"deal_id": "DL-9999"}, "Deal not found"),
            ("get_lead", {"lead_id": "LD-9999"}, "Lead not found"),
            ("get_workspace", {"workspace_id": "WS-999"}, "Workspace not found"),
            ("get_issue", {"issue_id": "ISS-999"}, "Issue not found"),
            (
                "update_deal_stage",
                {"deal_id": "DL-002", "new_stage": "proposal"},
                "Invalid stage transition",
            ),
            (
                "create_lead",
                {
                    "name": "Dup",
                    "email": "maya.patel@acme.example",
                    "company": "Acme",
                    "workspace_id": "WS-001",
                    "owner": "Priya Shah",
                },
                "already exists",
            ),
            (
                "adjust_workspace_credits",
                {"workspace_id": "WS-010", "delta": -999999},
                "negative credits_used",
            ),
            (
                "add_note",
                {
                    "entity_type": "lead",
                    "entity_id": "LD-8888",
                    "author": "bot",
                    "body": "hello",
                },
                "Lead not found",
            ),
        ]:
            try:
                await call(tool, args)
            except RuntimeError as exc:
                assert expected in str(exc), f"{tool}: {exc}"
            else:
                raise AssertionError(f"{tool} was expected to fail with {expected!r}")


async def test_reset_restores_initial_state_after_server_writes(tmp_path: Path) -> None:
    db = tmp_path / "mock.db"
    reset_db(db)
    with sqlite3.connect(db) as conn:
        baseline = snapshot_db(conn)

    async with mock_session(db) as session:
        call = make_caller(session)
        await call("update_lead_status", {"lead_id": "LD-002", "new_status": "contacted"})
        await call("assign_deal_owner", {"deal_id": "DL-001", "new_owner": "Marcus Reed"})
        await call("create_audit_log", {
            "workspace_id": "WS-001", "actor": "tester", "action": "test_event", "details": "x"
        })
        with sqlite3.connect(db) as conn:
            assert snapshot_db(conn) != baseline

    reset_db(db)
    with sqlite3.connect(db) as conn:
        assert snapshot_db(conn) == baseline
