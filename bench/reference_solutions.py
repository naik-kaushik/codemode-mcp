"""Deterministic reference solutions for the 20 benchmark tasks.

Each solver receives an async ``call(tool_name, arguments)`` callback that
dispatches to the mock MCP server and raises on MCP tool errors. The solvers
use only MCP tools (never direct SQLite access) and return the final answer
string that the task verifier inspects.
"""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

CallTool = Callable[[str, dict[str, Any]], Awaitable[Any]]

CLOSED_STAGES = ("closed_won", "closed_lost")


def _json(data: dict) -> str:
    return json.dumps(data, sort_keys=True)


async def solve_t01(call: CallTool) -> str:
    deals: list[dict] = []
    for pipeline in ("Enterprise Sales", "Partner Channel"):
        deals.extend(await call("list_deals", {"pipeline": pipeline, "limit": 200}))
    stale = [
        d
        for d in deals
        if d["stage"] not in CLOSED_STAGES
        and d["value_usd"] > 5000
        and d["last_activity_at"] < "2026-05-18T00:00:00Z"
    ]
    stale.sort(key=lambda d: d["id"])
    return _json(
        {
            "count": len(stale),
            "total_value_usd": sum(d["value_usd"] for d in stale),
            "deal_ids": [d["id"] for d in stale],
        }
    )


async def solve_t02(call: CallTool) -> str:
    won = await call("list_deals", {"stage": "closed_won", "limit": 200})
    totals: dict[str, int] = {}
    for deal in won:
        totals[deal["owner"]] = totals.get(deal["owner"], 0) + deal["value_usd"]
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:3]
    return _json({"ranking": [{"owner": owner, "revenue_usd": rev} for owner, rev in ranked]})


async def solve_t03(call: CallTool) -> str:
    repos = await call("list_repos", {})
    repo_names = {r["id"]: r["name"] for r in repos}
    prs = await call("list_prs", {"status": "merged", "limit": 200})
    agg: dict[str, dict[str, int]] = {}
    for pr in prs:
        name = repo_names[pr["repo_id"]]
        entry = agg.setdefault(name, {"additions": 0, "deletions": 0})
        entry["additions"] += pr["additions"]
        entry["deletions"] += pr["deletions"]
    rows = [
        {
            "repo": name,
            "additions": vals["additions"],
            "deletions": vals["deletions"],
            "churn": vals["additions"] + vals["deletions"],
        }
        for name, vals in agg.items()
    ]
    rows.sort(key=lambda r: (-r["churn"], r["repo"]))
    return _json({"repos": rows, "total_churn": sum(r["churn"] for r in rows)})


async def solve_t04(call: CallTool) -> str:
    invoices = await call("get_overdue_invoices", {})
    workspaces = await call("list_workspaces", {"limit": 100})
    names = {w["id"]: w["name"] for w in workspaces}
    totals: dict[str, int] = {}
    for inv in invoices:
        totals[inv["workspace_id"]] = totals.get(inv["workspace_id"], 0) + inv["amount_usd"]
    rows = [
        {"workspace_id": ws_id, "name": names[ws_id], "overdue_usd": amount}
        for ws_id, amount in totals.items()
    ]
    rows.sort(key=lambda r: (-r["overdue_usd"], r["workspace_id"]))
    return _json(
        {
            "total_overdue_usd": sum(totals.values()),
            "overdue_count": len(invoices),
            "by_workspace": rows,
        }
    )


async def solve_t05(call: CallTool) -> str:
    issues = await call("list_issues", {"limit": 200})
    counts: Counter[str] = Counter()
    for issue in issues:
        for label in set(issue["labels"]):
            counts[label] += 1
    return _json({"label_counts": dict(counts)})


async def solve_t06(call: CallTool) -> str:
    leads = await call("list_leads", {"email": "maya.patel@acme.example", "limit": 10})
    lead = leads[0]
    issues = await call("search_issues_by_email", {"email": lead["email"], "status": "open"})
    matches = [i for i in issues if i["priority"] in ("high", "urgent")]
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one open high-priority issue, found {len(matches)}")
    issue_id = matches[0]["id"]
    deals = await call("list_deals", {"lead_id": lead["id"], "stage": "proposal", "limit": 100})
    if len(deals) != 1:
        raise RuntimeError(f"Expected exactly one proposal deal, found {len(deals)}")
    deal_id = deals[0]["id"]
    await call(
        "add_note",
        {
            "entity_type": "lead",
            "entity_id": lead["id"],
            "author": "support-ops",
            "body": f"Escalation linked to issue {issue_id}",
        },
    )
    await call(
        "update_deal_stage",
        {"deal_id": deal_id, "new_stage": "negotiation", "reason": "Escalated support issue"},
    )
    return _json({"lead_id": lead["id"], "issue_id": issue_id, "deal_id": deal_id})


async def solve_t07(call: CallTool) -> str:
    lead = await call(
        "create_lead",
        {
            "name": "Elena Fischer",
            "email": "elena.fischer@nordwind.example",
            "company": "Nordwind GmbH",
            "workspace_id": "WS-002",
            "owner": "Priya Shah",
        },
    )
    deal = await call(
        "create_deal",
        {
            "lead_id": lead["id"],
            "title": "Nordwind Annual License",
            "pipeline": "Enterprise Sales",
            "stage": "qualification",
            "value_usd": 42000,
            "owner": "Priya Shah",
        },
    )
    await call(
        "update_lead_status",
        {"lead_id": lead["id"], "new_status": "qualified", "reason": "Qualified after deal creation"},
    )
    return _json({"lead_id": lead["id"], "deal_id": deal["id"]})


async def solve_t08(call: CallTool) -> str:
    await call(
        "add_issue_comment",
        {"issue_id": "ISS-010", "author": "support-bot", "body": "Customer confirmed impact; escalating."},
    )
    await call("add_issue_label", {"issue_id": "ISS-010", "label": "customer-reported"})
    await call("assign_issue", {"issue_id": "ISS-010", "assignee": "Devon Lee"})
    await call("update_issue", {"issue_id": "ISS-010", "priority": "high"})
    return _json({"issue_id": "ISS-010", "triaged": True})


async def solve_t09(call: CallTool) -> str:
    overdue = await call("get_overdue_invoices", {"workspace_id": "WS-010"})
    invoice_id = overdue[0]["id"]
    await call(
        "adjust_workspace_credits",
        {"workspace_id": "WS-010", "delta": -500, "reason": "Refund for duplicate overage charge"},
    )
    await call(
        "create_audit_log",
        {
            "workspace_id": "WS-010",
            "actor": "billing-bot",
            "action": "credit_adjustment",
            "details": f"Adjusted credits for WS-010 by -500 (invoice {invoice_id}).",
        },
    )
    await call(
        "add_note",
        {
            "entity_type": "workspace",
            "entity_id": "WS-010",
            "author": "billing-bot",
            "body": f"Credit refund of 500 applied for overdue invoice {invoice_id}.",
        },
    )
    return _json({"workspace_id": "WS-010", "invoice_id": invoice_id, "credits_used": 4500})


async def solve_t10(call: CallTool) -> str:
    merged = await call(
        "merge_duplicate_leads",
        {"primary_lead_id": "LD-059", "duplicate_lead_id": "LD-060", "performed_by": "data-ops"},
    )
    await call(
        "update_deal_stage",
        {"deal_id": "DL-059", "new_stage": "proposal", "reason": "Primary lead upgrade"},
    )
    return _json({"merged": merged["deals_moved"], "deal_id": "DL-059"})


async def solve_t11(call: CallTool) -> str:
    workspaces = await call("list_workspaces", {"limit": 100})
    qualifying = [
        w for w in workspaces if w["credits_used"] * 10 > w["monthly_credit_limit"] * 9
    ]
    qualifying.sort(key=lambda w: w["id"])
    for ws in qualifying:
        pct = ws["credits_used"] / ws["monthly_credit_limit"] * 100
        await call(
            "create_audit_log",
            {
                "workspace_id": ws["id"],
                "actor": "ops-bot",
                "action": "overage_warning",
                "details": (
                    f"Workspace {ws['id']} at {pct:.1f}% credit usage requires renewal outreach."
                ),
            },
        )
        await call(
            "add_note",
            {
                "entity_type": "workspace",
                "entity_id": ws["id"],
                "author": "ops-bot",
                "body": "High-priority renewal outreach required.",
            },
        )
    return _json({"flagged": [w["id"] for w in qualifying], "count": len(qualifying)})


async def solve_t12(call: CallTool) -> str:
    issues = await call("list_issues", {"status": "open", "limit": 200})
    issues += await call("list_issues", {"status": "in_progress", "limit": 200})
    stale = [
        i for i in issues if i["created_at"] < "2026-05-01T00:00:00Z"
    ]
    stale.sort(key=lambda i: i["id"])
    for issue in stale:
        await call("add_issue_label", {"issue_id": issue["id"], "label": "stale"})
        await call(
            "add_issue_comment",
            {
                "issue_id": issue["id"],
                "author": "stale-bot",
                "body": "Marked stale by automation.",
            },
        )
    return _json({"stale_issues": [i["id"] for i in stale], "count": len(stale)})


async def solve_t13(call: CallTool) -> str:
    deals = await call("list_deals", {"owner": "Marcus Reed", "limit": 200})
    open_deals = [d for d in deals if d["stage"] not in CLOSED_STAGES]
    open_deals.sort(key=lambda d: d["id"])
    for deal in open_deals:
        await call(
            "assign_deal_owner",
            {"deal_id": deal["id"], "new_owner": "Priya Shah", "reason": "Territory reassignment"},
        )
    return _json(
        {
            "assigned_to_priya": [d["id"] for d in open_deals],
            "count": len(open_deals),
        }
    )


async def solve_t14(call: CallTool) -> str:
    repos = await call("list_repos", {})
    target_repos = [r["id"] for r in repos if r["owner_team"] in ("Payments", "Platform")]
    qualifying: list[dict] = []
    for repo_id in target_repos:
        issues = await call("list_issues", {"repo_id": repo_id, "limit": 200})
        for issue in issues:
            if (
                not issue.get("assignee")
                and issue["status"] in ("open", "in_progress")
                and issue["priority"] in ("high", "urgent")
            ):
                qualifying.append(issue)
    qualifying.sort(key=lambda i: i["id"])
    for issue in qualifying:
        await call("assign_issue", {"issue_id": issue["id"], "assignee": "Devon Lee"})
        await call(
            "add_issue_comment",
            {"issue_id": issue["id"], "author": "oncall-bot", "body": "Escalated to on-call."},
        )
    return _json({"escalated": [i["id"] for i in qualifying], "count": len(qualifying)})


async def solve_t15(call: CallTool) -> str:
    prs = await call("list_prs", {"status": "merged", "limit": 200})
    large = [p for p in prs if p["deletions"] > 400]
    large.sort(key=lambda p: p["id"])
    created_ids: list[str] = []
    for pr in large:
        issue = await call(
            "create_issue",
            {
                "repo_id": pr["repo_id"],
                "title": f"Large deletion review: {pr['id']}",
                "reporter_email": "release-bot@enterprise.example",
                "priority": "high",
                "labels": ["tech-debt"],
                "status": "open",
            },
        )
        created_ids.append(issue["id"])
        await call(
            "add_issue_comment",
            {
                "issue_id": issue["id"],
                "author": "release-bot",
                "body": "Automated post-merge review required.",
            },
        )
    return _json({"created_issues": created_ids, "count": len(created_ids)})


async def solve_t16(call: CallTool) -> str:
    workspaces = await call("list_workspaces", {"plan": "Enterprise", "limit": 100})
    invoices = await call("get_overdue_invoices", {})
    leads = await call("list_leads", {"limit": 200})
    issues = await call("list_issues", {"limit": 200})
    rows: list[dict] = []
    for ws in sorted(workspaces, key=lambda w: w["id"]):
        overdue = sum(
            inv["amount_usd"] for inv in invoices if inv["workspace_id"] == ws["id"]
        )
        if overdue <= 0:
            continue
        ws_leads = [lead for lead in leads if lead["workspace_id"] == ws["id"]]
        emails = {lead["email"].lower() for lead in ws_leads}
        qualified = sum(1 for lead in ws_leads if lead["status"] == "qualified")
        high_issues = sum(
            1
            for issue in issues
            if issue["status"] in ("open", "in_progress")
            and issue["priority"] in ("high", "urgent")
            and issue["reporter_email"].lower() in emails
        )
        rows.append(
            {
                "workspace_id": ws["id"],
                "name": ws["name"],
                "overdue_usd": overdue,
                "qualified_leads": qualified,
                "high_priority_open_issues": high_issues,
            }
        )
    return _json({"workspaces": rows})


async def solve_t17(call: CallTool) -> str:
    leads = await call("list_leads", {"limit": 200})
    issues = await call("list_issues", {"limit": 200})
    deals = await call("list_deals", {"limit": 200})
    pairs: list[list[str]] = []
    for lead in leads:
        open_deals = [
            d
            for d in deals
            if d["lead_id"] == lead["id"]
            and d["stage"] not in CLOSED_STAGES
            and d["value_usd"] >= 10000
        ]
        if not open_deals:
            continue
        for issue in issues:
            if (
                issue["reporter_email"].lower() == lead["email"].lower()
                and issue["status"] in ("open", "in_progress")
                and issue["priority"] in ("high", "urgent")
            ):
                pairs.append([lead["id"], issue["id"]])
    pairs.sort(key=lambda p: (p[0], p[1]))
    lead_ws = {lead["id"]: lead["workspace_id"] for lead in leads}
    for lead_id, issue_id in pairs:
        await call(
            "add_note",
            {
                "entity_type": "lead",
                "entity_id": lead_id,
                "author": "support-ops",
                "body": f"High-priority support escalation linked to {issue_id}",
            },
        )
        await call(
            "create_audit_log",
            {
                "workspace_id": lead_ws[lead_id],
                "actor": "support-ops",
                "action": "escalation_logged",
                "details": f"Lead {lead_id} escalation linked to issue {issue_id}.",
            },
        )
    return _json({"pairs": pairs, "count": len(pairs)})


async def solve_t18(call: CallTool) -> str:
    workspaces = await call("list_workspaces", {"limit": 100})
    deals = await call("list_deals", {"limit": 200})
    overdue_invoices = await call("get_overdue_invoices", {})
    leads = await call("list_leads", {"limit": 200})
    issues = await call("list_issues", {"limit": 200})
    rows: list[dict] = []
    for ws in workspaces:
        open_deal_value = sum(
            d["value_usd"]
            for d in deals
            if d["workspace_id"] == ws["id"] and d["stage"] not in CLOSED_STAGES
        )
        overdue = sum(
            inv["amount_usd"] for inv in overdue_invoices if inv["workspace_id"] == ws["id"]
        )
        emails = {
            lead["email"].lower() for lead in leads if lead["workspace_id"] == ws["id"]
        }
        open_issues = sum(
            1
            for issue in issues
            if issue["status"] in ("open", "in_progress")
            and issue["reporter_email"].lower() in emails
        )
        rows.append(
            {
                "workspace_id": ws["id"],
                "name": ws["name"],
                "open_deal_value_usd": open_deal_value,
                "overdue_invoice_usd": overdue,
                "open_issue_count": open_issues,
            }
        )
    rows.sort(key=lambda r: (-r["open_deal_value_usd"], r["workspace_id"]))
    return _json({"workspaces": rows[:5]})


async def solve_t19(call: CallTool) -> str:
    missing_ids = ["DL-9999", "LD-8888"]
    attempts = [
        ("get_deal", {"deal_id": "DL-9999"}),
        ("update_deal_stage", {"deal_id": "DL-9999", "new_stage": "negotiation"}),
        ("get_lead", {"lead_id": "LD-8888"}),
        (
            "add_note",
            {
                "entity_type": "lead",
                "entity_id": "LD-8888",
                "author": "support-agent",
                "body": "Follow-up requested.",
            },
        ),
    ]
    for tool, args in attempts:
        with contextlib.suppress(Exception):
            await call(tool, args)
    await call(
        "create_audit_log",
        {
            "workspace_id": "WS-001",
            "actor": "support-agent",
            "action": "missing_record_reported",
            "details": "Missing records encountered: deal DL-9999 and lead LD-8888.",
        },
    )
    return _json({"recovered": True, "missing_ids": sorted(missing_ids)})


async def solve_t20(call: CallTool) -> str:
    with contextlib.suppress(Exception):
        await call("update_deal_stage", {"deal_id": "DL-002", "new_stage": "proposal"})
    await call(
        "add_note",
        {
            "entity_type": "deal",
            "entity_id": "DL-002",
            "author": "sales-ops",
            "body": "Rejected transition: DL-002 cannot move from closed_won to proposal.",
        },
    )
    deal = await call("get_deal", {"deal_id": "DL-002"})
    await call(
        "create_audit_log",
        {
            "workspace_id": deal["workspace_id"],
            "actor": "sales-ops",
            "action": "stage_transition_rejected",
            "details": "Rejected stage transition closed_won -> proposal for deal DL-002.",
        },
    )
    return _json({"rejected": True, "deal_id": "DL-002"})


REFERENCE_SOLUTIONS: dict[str, Callable[[CallTool], Awaitable[str]]] = {
    "T01_stale_deal_filter": solve_t01,
    "T02_owner_revenue_ranking": solve_t02,
    "T03_pr_churn_by_repo": solve_t03,
    "T04_overdue_invoice_totals": solve_t04,
    "T05_issue_label_distribution": solve_t05,
    "T06_lead_issue_note_and_deal_advance": solve_t06,
    "T07_create_lead_deal_and_qualify": solve_t07,
    "T08_issue_triage_chain": solve_t08,
    "T09_billing_credit_refund_chain": solve_t09,
    "T10_merge_duplicate_leads": solve_t10,
    "T11_overage_workspace_fanout": solve_t11,
    "T12_stale_issue_relabel_batch": solve_t12,
    "T13_reassign_outgoing_rep_deals": solve_t13,
    "T14_oncall_escalation_fanout": solve_t14,
    "T15_large_pr_review_issues": solve_t15,
    "T16_enterprise_overdue_risk_join": solve_t16,
    "T17_escalation_join_fanout": solve_t17,
    "T18_executive_workspace_summary": solve_t18,
    "T19_missing_records_error_recovery": solve_t19,
    "T20_invalid_transition_error_recovery": solve_t20,
}
