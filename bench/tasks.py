"""20 deterministic multi-step benchmark tasks with SQLite ground-truth verifiers.

Tasks are split into four tiers of five:

* ``filter_agg`` — read-only filtering and aggregation (JSON final answer)
* ``chained_crud`` — multi-step writes verified directly against SQLite
* ``batch_fanout`` — bulk updates over every qualifying row, none non-qualifying
* ``cross_domain_error`` — cross-domain joins plus two tool-error recovery tasks
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

Tier = Literal["filter_agg", "chained_crud", "batch_fanout", "cross_domain_error"]


@dataclass(frozen=True)
class BenchmarkTask:
    id: str
    tier: Tier
    prompt: str
    verify: Callable[[sqlite3.Connection, str], tuple[bool, str]]


def _fail(detail: str) -> tuple[bool, str]:
    return False, detail


def _pass(detail: str) -> tuple[bool, str]:
    return True, detail


def parse_final_answer(final_answer: str) -> dict:
    """Parse a JSON object from a final answer, tolerating markdown fences."""
    if not isinstance(final_answer, str) or not final_answer.strip():
        raise ValueError("final_answer is empty")
    text = final_answer.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError("final_answer does not contain a JSON object") from None
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"final_answer is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("final_answer JSON must be an object")
    return data


def _require_json(final_answer: str) -> tuple[dict | None, str]:
    try:
        return parse_final_answer(final_answer), ""
    except ValueError as exc:
        return None, str(exc)


# ---------------------------------------------------------------------------
# Ground-truth constants for the seeded fixture
# ---------------------------------------------------------------------------

EXPECTED_T01 = {
    "count": 31,
    "total_value_usd": 1686500,
    "deal_ids": [
        "DL-001", "DL-004", "DL-005", "DL-007", "DL-011", "DL-012", "DL-014", "DL-015",
        "DL-016", "DL-017", "DL-019", "DL-021", "DL-022", "DL-025", "DL-029", "DL-032",
        "DL-036", "DL-043", "DL-045", "DL-049", "DL-055", "DL-057", "DL-058", "DL-059",
        "DL-062", "DL-065", "DL-067", "DL-070", "DL-071", "DL-072", "DL-075",
    ],
}
EXPECTED_T02 = {
    "ranking": [
        {"owner": "Priya Shah", "revenue_usd": 260000},
        {"owner": "Marcus Reed", "revenue_usd": 211000},
        {"owner": "Aisha Khan", "revenue_usd": 191000},
    ]
}
EXPECTED_T03 = {
    "repos": [
        {"repo": "payments-api", "additions": 3504, "deletions": 1598, "churn": 5102},
        {"repo": "web-console", "additions": 3525, "deletions": 1095, "churn": 4620},
        {"repo": "data-pipeline", "additions": 2846, "deletions": 1666, "churn": 4512},
        {"repo": "auth-service", "additions": 1768, "deletions": 257, "churn": 2025},
        {"repo": "mobile-app", "additions": 180, "deletions": 720, "churn": 900},
    ],
    "total_churn": 17159,
}
EXPECTED_T04 = {
    "total_overdue_usd": 163000,
    "overdue_count": 9,
    "by_workspace": [
        {"workspace_id": "WS-007", "name": "Wayne Analytics", "overdue_usd": 30000},
        {"workspace_id": "WS-014", "name": "Massive Dynamic", "overdue_usd": 28000},
        {"workspace_id": "WS-003", "name": "Globex Finance", "overdue_usd": 25000},
        {"workspace_id": "WS-005", "name": "Umbrella Health", "overdue_usd": 22000},
        {"workspace_id": "WS-001", "name": "Acme Robotics", "overdue_usd": 18000},
        {"workspace_id": "WS-009", "name": "Hooli Systems", "overdue_usd": 17000},
        {"workspace_id": "WS-006", "name": "Stark Logistics", "overdue_usd": 15000},
        {"workspace_id": "WS-010", "name": "Vandelay Imports", "overdue_usd": 5000},
        {"workspace_id": "WS-004", "name": "Initech Cloud", "overdue_usd": 3000},
    ],
}
EXPECTED_T05 = {
    "label_counts": {
        "auth": 13,
        "backend": 7,
        "billing": 10,
        "bug": 16,
        "customer-reported": 8,
        "data": 9,
        "enhancement": 9,
        "frontend": 11,
        "performance": 9,
        "security": 12,
        "ui": 13,
    }
}
EXPECTED_T11_WORKSPACES = {
    "WS-003": 96.5,
    "WS-005": 95.5,
    "WS-007": 105.0,
    "WS-009": 100.5,
    "WS-011": 92.0,
    "WS-014": 95.0,
    "WS-015": 95.0,
}
EXPECTED_T12_STALE_ISSUES = [
    "ISS-003", "ISS-004", "ISS-005", "ISS-006", "ISS-007", "ISS-013", "ISS-014", "ISS-022",
    "ISS-024", "ISS-025", "ISS-026", "ISS-027", "ISS-028", "ISS-032", "ISS-034", "ISS-036",
    "ISS-038", "ISS-039", "ISS-042", "ISS-045", "ISS-048", "ISS-052", "ISS-055", "ISS-057",
    "ISS-058", "ISS-059",
]
EXPECTED_T13_OPEN_DEALS = [
    "DL-003", "DL-004", "DL-005", "DL-015", "DL-037", "DL-039", "DL-041", "DL-054", "DL-055",
    "DL-062", "DL-065", "DL-075",
]
EXPECTED_T13_CLOSED_DEALS = ["DL-006", "DL-008", "DL-027", "DL-028", "DL-078"]
EXPECTED_T14_ISSUES = ["ISS-001", "ISS-006", "ISS-008", "ISS-013", "ISS-018"]
EXPECTED_T14_ASSIGNEES = {
    "ISS-001": None, "ISS-002": "Devon Lee", "ISS-003": None, "ISS-004": "Sasha Kim",
    "ISS-005": None, "ISS-006": None, "ISS-007": None, "ISS-008": None,
    "ISS-009": "Sasha Kim", "ISS-010": None, "ISS-011": "Devon Lee", "ISS-012": "Devon Lee",
    "ISS-013": None, "ISS-014": None, "ISS-015": "Sasha Kim", "ISS-016": None,
    "ISS-017": "Devon Lee", "ISS-018": None, "ISS-019": None, "ISS-020": "Devon Lee",
    "ISS-021": "Omar Haddad", "ISS-022": "Rina Patel", "ISS-023": None,
    "ISS-024": "Rina Patel", "ISS-025": None, "ISS-026": "Sasha Kim", "ISS-027": "Sasha Kim",
    "ISS-028": "Sasha Kim", "ISS-029": "Omar Haddad", "ISS-030": "Sasha Kim",
    "ISS-031": "Sasha Kim", "ISS-032": "Rina Patel", "ISS-033": "Omar Haddad",
    "ISS-034": "Rina Patel", "ISS-035": None, "ISS-036": "Sasha Kim", "ISS-037": None,
    "ISS-038": None, "ISS-039": "Rina Patel", "ISS-040": "Devon Lee",
    "ISS-041": "Rina Patel", "ISS-042": "Devon Lee", "ISS-043": "Devon Lee",
    "ISS-044": None, "ISS-045": "Sasha Kim", "ISS-046": None, "ISS-047": "Sasha Kim",
    "ISS-048": None, "ISS-049": "Sasha Kim", "ISS-050": "Sasha Kim",
    "ISS-051": "Devon Lee", "ISS-052": "Devon Lee", "ISS-053": None, "ISS-054": None,
    "ISS-055": "Rina Patel", "ISS-056": "Omar Haddad", "ISS-057": "Sasha Kim",
    "ISS-058": "Devon Lee", "ISS-059": "Omar Haddad", "ISS-060": "Devon Lee",
}
EXPECTED_T15_PRS = {
    "PR-002": "RP-02",
    "PR-003": "RP-03",
    "PR-004": "RP-04",
    "PR-012": "RP-01",
    "PR-022": "RP-04",
}
EXPECTED_T16 = {
    "workspaces": [
        {
            "workspace_id": "WS-001",
            "name": "Acme Robotics",
            "overdue_usd": 18000,
            "qualified_leads": 1,
            "high_priority_open_issues": 2,
        },
        {
            "workspace_id": "WS-003",
            "name": "Globex Finance",
            "overdue_usd": 25000,
            "qualified_leads": 4,
            "high_priority_open_issues": 6,
        },
        {
            "workspace_id": "WS-006",
            "name": "Stark Logistics",
            "overdue_usd": 15000,
            "qualified_leads": 1,
            "high_priority_open_issues": 0,
        },
        {
            "workspace_id": "WS-007",
            "name": "Wayne Analytics",
            "overdue_usd": 30000,
            "qualified_leads": 0,
            "high_priority_open_issues": 1,
        },
        {
            "workspace_id": "WS-014",
            "name": "Massive Dynamic",
            "overdue_usd": 28000,
            "qualified_leads": 0,
            "high_priority_open_issues": 0,
        },
    ]
}
EXPECTED_T17_PAIRS = [
    ["LD-001", "ISS-001"],
    ["LD-001", "ISS-054"],
    ["LD-002", "ISS-002"],
    ["LD-002", "ISS-013"],
    ["LD-003", "ISS-003"],
    ["LD-007", "ISS-008"],
    ["LD-009", "ISS-006"],
    ["LD-009", "ISS-014"],
    ["LD-015", "ISS-018"],
    ["LD-028", "ISS-057"],
    ["LD-059", "ISS-027"],
    ["LD-060", "ISS-027"],
]
EXPECTED_T17_LEAD_WORKSPACE = {
    "LD-001": "WS-001",
    "LD-002": "WS-002",
    "LD-003": "WS-003",
    "LD-007": "WS-007",
    "LD-009": "WS-009",
    "LD-015": "WS-003",
    "LD-028": "WS-008",
    "LD-059": "WS-002",
    "LD-060": "WS-002",
}
EXPECTED_T18 = {
    "workspaces": [
        {
            "workspace_id": "WS-003",
            "name": "Globex Finance",
            "open_deal_value_usd": 674500,
            "overdue_invoice_usd": 25000,
            "open_issue_count": 7,
        },
        {
            "workspace_id": "WS-008",
            "name": "Pied Piper",
            "open_deal_value_usd": 474500,
            "overdue_invoice_usd": 0,
            "open_issue_count": 10,
        },
        {
            "workspace_id": "WS-013",
            "name": "Aperture Science",
            "open_deal_value_usd": 438500,
            "overdue_invoice_usd": 0,
            "open_issue_count": 4,
        },
        {
            "workspace_id": "WS-002",
            "name": "Northwind Labs",
            "open_deal_value_usd": 208200,
            "overdue_invoice_usd": 0,
            "open_issue_count": 3,
        },
        {
            "workspace_id": "WS-006",
            "name": "Stark Logistics",
            "open_deal_value_usd": 162500,
            "overdue_invoice_usd": 15000,
            "open_issue_count": 1,
        },
    ]
}


# ---------------------------------------------------------------------------
# Verifiers
# ---------------------------------------------------------------------------


def verify_t01(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    for key in ("count", "total_value_usd", "deal_ids"):
        if data.get(key) != EXPECTED_T01[key]:
            return _fail(f"Mismatch for {key}: expected {EXPECTED_T01[key]!r}, got {data.get(key)!r}")
    return _pass("Exact count, total value, and deal ID list matched")


def verify_t02(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("ranking") != EXPECTED_T02["ranking"]:
        return _fail(f"Expected top-3 ranking {EXPECTED_T02['ranking']!r}, got {data.get('ranking')!r}")
    return _pass("Top-3 owner revenue ranking matched")


def verify_t03(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("total_churn") != EXPECTED_T03["total_churn"]:
        return _fail(
            f"Expected total_churn {EXPECTED_T03['total_churn']}, got {data.get('total_churn')!r}"
        )
    if data.get("repos") != EXPECTED_T03["repos"]:
        return _fail(f"Expected repos {EXPECTED_T03['repos']!r}, got {data.get('repos')!r}")
    return _pass("Per-repo merged PR churn aggregation matched")


def verify_t04(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    for key in ("total_overdue_usd", "overdue_count", "by_workspace"):
        if data.get(key) != EXPECTED_T04[key]:
            return _fail(f"Mismatch for {key}: expected {EXPECTED_T04[key]!r}, got {data.get(key)!r}")
    return _pass("Overdue invoice totals and workspace breakdown matched")


def verify_t05(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("label_counts") != EXPECTED_T05["label_counts"]:
        return _fail(
            f"Expected label_counts {EXPECTED_T05['label_counts']!r}, got {data.get('label_counts')!r}"
        )
    return _pass("Exact label distribution matched")


def verify_t06(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    notes = conn.execute(
        "SELECT body FROM notes WHERE entity_type = 'lead' AND entity_id = 'LD-001' "
        "AND author = 'support-ops'"
    ).fetchall()
    if not any(row[0] == "Escalation linked to issue ISS-001" for row in notes):
        return _fail("Missing support-ops note on lead LD-001 referencing ISS-001")
    stage = conn.execute("SELECT stage FROM deals WHERE id = 'DL-001'").fetchone()
    if stage is None or stage[0] != "negotiation":
        return _fail(f"Expected DL-001 stage negotiation, got {stage[0] if stage else None!r}")
    return _pass("Lead note referencing ISS-001 added and DL-001 advanced to negotiation")


def verify_t07(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    leads = conn.execute(
        "SELECT id, workspace_id, name, company, status, owner FROM leads "
        "WHERE LOWER(email) = LOWER('elena.fischer@nordwind.example')"
    ).fetchall()
    if len(leads) != 1:
        return _fail(f"Expected exactly 1 lead with Elena Fischer's email, found {len(leads)}")
    lead_id, workspace_id, name, company, status, owner = leads[0]
    if (workspace_id, name, company, status, owner) != (
        "WS-002", "Elena Fischer", "Nordwind GmbH", "qualified", "Priya Shah"
    ):
        return _fail(f"Lead fields incorrect: {leads[0]!r}")
    deals = conn.execute(
        "SELECT workspace_id, title, pipeline, stage, value_usd, owner FROM deals "
        "WHERE lead_id = ?",
        (lead_id,),
    ).fetchall()
    expected = ("WS-002", "Nordwind Annual License", "Enterprise Sales", "qualification", 42000, "Priya Shah")
    if len(deals) != 1 or tuple(deals[0]) != expected:
        return _fail(f"Expected one deal {expected!r}, found {[tuple(d) for d in deals]!r}")
    return _pass("Lead created, deal created, and lead status advanced to qualified")


def verify_t08(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    comments = conn.execute(
        "SELECT COUNT(*) FROM issue_comments WHERE issue_id = 'ISS-010' "
        "AND author = 'support-bot' AND body = 'Customer confirmed impact; escalating.'"
    ).fetchone()[0]
    if comments != 1:
        return _fail(f"Expected exactly 1 support-bot escalation comment on ISS-010, found {comments}")
    row = conn.execute(
        "SELECT priority, labels_json, assignee, status FROM issues WHERE id = 'ISS-010'"
    ).fetchone()
    if row is None:
        return _fail("ISS-010 is missing")
    priority, labels_json, assignee, status = row
    labels = json.loads(labels_json)
    if priority != "high":
        return _fail(f"Expected ISS-010 priority high, got {priority!r}")
    if "customer-reported" not in labels:
        return _fail(f"Expected label customer-reported on ISS-010, got {labels!r}")
    if assignee != "Devon Lee":
        return _fail(f"Expected ISS-010 assignee Devon Lee, got {assignee!r}")
    if status != "open":
        return _fail(f"ISS-010 status should remain open, got {status!r}")
    return _pass("ISS-010 commented, labeled, reassigned, and reprioritized")


def verify_t09(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    credits = conn.execute("SELECT credits_used FROM workspaces WHERE id = 'WS-010'").fetchone()[0]
    if credits != 4500:
        return _fail(f"Expected WS-010 credits_used 4500, got {credits}")
    audits = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE workspace_id = 'WS-010' AND actor = 'billing-bot' "
        "AND action = 'credit_adjustment' "
        "AND details = 'Adjusted credits for WS-010 by -500 (invoice INV-013).'"
    ).fetchone()[0]
    if audits != 1:
        return _fail(f"Expected exactly 1 matching credit_adjustment audit log, found {audits}")
    notes = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE entity_type = 'workspace' AND entity_id = 'WS-010' "
        "AND author = 'billing-bot' "
        "AND body = 'Credit refund of 500 applied for overdue invoice INV-013.'"
    ).fetchone()[0]
    if notes != 1:
        return _fail(f"Expected exactly 1 matching refund note on WS-010, found {notes}")
    return _pass("WS-010 credits adjusted, audit logged, and refund note added")


def verify_t10(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    duplicate_status = conn.execute("SELECT status FROM leads WHERE id = 'LD-060'").fetchone()[0]
    if duplicate_status != "merged":
        return _fail(f"Expected LD-060 status merged, got {duplicate_status!r}")
    remaining_duplicate_deals = conn.execute(
        "SELECT COUNT(*) FROM deals WHERE lead_id = 'LD-060'"
    ).fetchone()[0]
    if remaining_duplicate_deals != 0:
        return _fail(f"LD-060 still owns {remaining_duplicate_deals} deal(s)")
    moved = conn.execute(
        "SELECT lead_id FROM deals WHERE id IN ('DL-019', 'DL-060') ORDER BY id"
    ).fetchall()
    if [r[0] for r in moved] != ["LD-059", "LD-059"]:
        return _fail(f"Expected DL-019 and DL-060 moved to LD-059, got {[r[0] for r in moved]!r}")
    note_entity = conn.execute("SELECT entity_id FROM notes WHERE id = 'NOTE-001'").fetchone()[0]
    if note_entity != "LD-059":
        return _fail(f"Expected NOTE-001 moved to LD-059, found on {note_entity!r}")
    merge_notes = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE entity_type = 'lead' AND entity_id = 'LD-059' "
        "AND author = 'data-ops' AND body LIKE '%LD-060%'"
    ).fetchone()[0]
    if merge_notes < 1:
        return _fail("Missing data-ops merge note on primary lead LD-059 mentioning LD-060")
    stage = conn.execute("SELECT stage FROM deals WHERE id = 'DL-059'").fetchone()[0]
    if stage != "proposal":
        return _fail(f"Expected DL-059 stage proposal, got {stage!r}")
    return _pass("Duplicate merged into LD-059 and DL-059 advanced to proposal")


def verify_t11(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    for workspace_id, pct in EXPECTED_T11_WORKSPACES.items():
        expected_details = (
            f"Workspace {workspace_id} at {pct:.1f}% credit usage requires renewal outreach."
        )
        audit_count = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE workspace_id = ? AND actor = 'ops-bot' "
            "AND action = 'overage_warning' AND details = ?",
            (workspace_id, expected_details),
        ).fetchone()[0]
        if audit_count != 1:
            return _fail(
                f"Expected exactly 1 overage_warning audit log for {workspace_id} with exact details, "
                f"found {audit_count}"
            )
        note_count = conn.execute(
            "SELECT COUNT(*) FROM notes WHERE entity_type = 'workspace' AND entity_id = ? "
            "AND author = 'ops-bot' AND body = 'High-priority renewal outreach required.'",
            (workspace_id,),
        ).fetchone()[0]
        if note_count != 1:
            return _fail(
                f"Expected exactly 1 renewal note for {workspace_id}, found {note_count}"
            )
    total_audits = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE actor = 'ops-bot' AND action = 'overage_warning'"
    ).fetchone()[0]
    total_notes = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE entity_type = 'workspace' AND author = 'ops-bot' "
        "AND body = 'High-priority renewal outreach required.'"
    ).fetchone()[0]
    if total_audits != len(EXPECTED_T11_WORKSPACES) or total_notes != len(EXPECTED_T11_WORKSPACES):
        return _fail(
            f"Unexpected extra records: audits={total_audits}, notes={total_notes}, "
            f"expected {len(EXPECTED_T11_WORKSPACES)} each"
        )
    return _pass("All 7 >90%-usage workspaces flagged; no non-qualifying workspaces touched")


def verify_t12(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    stale_set = set(EXPECTED_T12_STALE_ISSUES)
    rows = conn.execute("SELECT id, labels_json FROM issues ORDER BY id").fetchall()
    for issue_id, labels_json in rows:
        labels = json.loads(labels_json)
        if issue_id in stale_set:
            if "stale" not in labels:
                return _fail(f"Stale issue {issue_id} is missing the 'stale' label")
            comment_count = conn.execute(
                "SELECT COUNT(*) FROM issue_comments WHERE issue_id = ? AND author = 'stale-bot' "
                "AND body = 'Marked stale by automation.'",
                (issue_id,),
            ).fetchone()[0]
            if comment_count != 1:
                return _fail(f"Stale issue {issue_id} has {comment_count} stale-bot comments (expected 1)")
        else:
            if "stale" in labels:
                return _fail(f"Non-stale issue {issue_id} was incorrectly labeled 'stale'")
    total_marker_comments = conn.execute(
        "SELECT COUNT(*) FROM issue_comments WHERE author = 'stale-bot' "
        "AND body = 'Marked stale by automation.'"
    ).fetchone()[0]
    if total_marker_comments != len(EXPECTED_T12_STALE_ISSUES):
        return _fail(
            f"Expected {len(EXPECTED_T12_STALE_ISSUES)} stale-bot comments, found {total_marker_comments}"
        )
    return _pass("All 26 stale issues labeled and commented; no non-stale issues modified")


def verify_t13(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    still_marcus_open = conn.execute(
        "SELECT COUNT(*) FROM deals WHERE owner = 'Marcus Reed' "
        "AND stage NOT IN ('closed_won', 'closed_lost')"
    ).fetchone()[0]
    if still_marcus_open != 0:
        return _fail(f"{still_marcus_open} open deal(s) still owned by Marcus Reed")
    for deal_id in EXPECTED_T13_OPEN_DEALS:
        owner = conn.execute("SELECT owner FROM deals WHERE id = ?", (deal_id,)).fetchone()[0]
        if owner != "Priya Shah":
            return _fail(f"Expected {deal_id} owned by Priya Shah, got {owner!r}")
    for deal_id in EXPECTED_T13_CLOSED_DEALS:
        owner = conn.execute("SELECT owner FROM deals WHERE id = ?", (deal_id,)).fetchone()[0]
        if owner != "Marcus Reed":
            return _fail(f"Closed deal {deal_id} should remain owned by Marcus Reed, got {owner!r}")
    priya_count = conn.execute(
        "SELECT COUNT(*) FROM deals WHERE owner = 'Priya Shah'"
    ).fetchone()[0]
    initial_priya_count = conn.execute(
        "SELECT COUNT(*) FROM deals WHERE id NOT IN ({}) AND owner = 'Priya Shah'".format(
            ",".join("?" for _ in EXPECTED_T13_OPEN_DEALS)
        ),
        EXPECTED_T13_OPEN_DEALS,
    ).fetchone()[0]
    if priya_count != initial_priya_count + len(EXPECTED_T13_OPEN_DEALS):
        return _fail(
            f"Unexpected number of deals owned by Priya Shah: {priya_count} "
            f"(expected {initial_priya_count + len(EXPECTED_T13_OPEN_DEALS)})"
        )
    return _pass("All 12 open Marcus Reed deals reassigned to Priya Shah; closed deals untouched")


def verify_t14(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    qualifiers = set(EXPECTED_T14_ISSUES)
    rows = conn.execute("SELECT id, assignee FROM issues ORDER BY id").fetchall()
    for issue_id, assignee in rows:
        if issue_id in qualifiers:
            if assignee != "Devon Lee":
                return _fail(f"Qualifying issue {issue_id} should be assigned to Devon Lee, got {assignee!r}")
            comment_count = conn.execute(
                "SELECT COUNT(*) FROM issue_comments WHERE issue_id = ? AND author = 'oncall-bot' "
                "AND body = 'Escalated to on-call.'",
                (issue_id,),
            ).fetchone()[0]
            if comment_count != 1:
                return _fail(f"Qualifying issue {issue_id} has {comment_count} escalation comments (expected 1)")
        else:
            expected_assignee = EXPECTED_T14_ASSIGNEES[issue_id]
            if assignee != expected_assignee:
                return _fail(
                    f"Non-qualifying issue {issue_id} assignee changed from "
                    f"{expected_assignee!r} to {assignee!r}"
                )
    total_comments = conn.execute(
        "SELECT COUNT(*) FROM issue_comments WHERE author = 'oncall-bot' "
        "AND body = 'Escalated to on-call.'"
    ).fetchone()[0]
    if total_comments != len(qualifiers):
        return _fail(f"Expected {len(qualifiers)} escalation comments, found {total_comments}")
    return _pass("All 5 qualifying issues assigned and commented; all other issues untouched")


def verify_t15(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    issues = conn.execute(
        "SELECT id, repo_id, title, reporter_email, status, priority, labels_json "
        "FROM issues WHERE title LIKE 'Large deletion review: %' ORDER BY id"
    ).fetchall()
    if len(issues) != len(EXPECTED_T15_PRS):
        return _fail(
            f"Expected {len(EXPECTED_T15_PRS)} 'Large deletion review' issues, found {len(issues)}"
        )
    seen_prs: set[str] = set()
    for issue_id, repo_id, title, reporter, status, priority, labels_json in issues:
        pr_id = title.removeprefix("Large deletion review: ")
        if pr_id not in EXPECTED_T15_PRS:
            return _fail(f"Unexpected review issue for PR {pr_id!r}")
        if repo_id != EXPECTED_T15_PRS[pr_id]:
            return _fail(f"Review issue for {pr_id} is in repo {repo_id}, expected {EXPECTED_T15_PRS[pr_id]}")
        if reporter != "release-bot@enterprise.example":
            return _fail(f"Review issue {issue_id} has wrong reporter {reporter!r}")
        if priority != "high" or status != "open":
            return _fail(f"Review issue {issue_id} has status={status!r}, priority={priority!r}")
        if "tech-debt" not in json.loads(labels_json):
            return _fail(f"Review issue {issue_id} is missing the 'tech-debt' label")
        comment_count = conn.execute(
            "SELECT COUNT(*) FROM issue_comments WHERE issue_id = ? AND author = 'release-bot' "
            "AND body = 'Automated post-merge review required.'",
            (issue_id,),
        ).fetchone()[0]
        if comment_count != 1:
            return _fail(f"Review issue {issue_id} has {comment_count} release-bot comments (expected 1)")
        seen_prs.add(pr_id)
    if seen_prs != set(EXPECTED_T15_PRS):
        return _fail(f"Missing review issues for PRs: {sorted(set(EXPECTED_T15_PRS) - seen_prs)}")
    total_comments = conn.execute(
        "SELECT COUNT(*) FROM issue_comments WHERE author = 'release-bot' "
        "AND body = 'Automated post-merge review required.'"
    ).fetchone()[0]
    if total_comments != len(EXPECTED_T15_PRS):
        return _fail(f"Expected {len(EXPECTED_T15_PRS)} release-bot comments, found {total_comments}")
    return _pass("All 5 large-deletion merged PRs got review issues and comments")


def verify_t16(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("workspaces") != EXPECTED_T16["workspaces"]:
        return _fail(f"Expected {EXPECTED_T16['workspaces']!r}, got {data.get('workspaces')!r}")
    return _pass("Enterprise overdue workspace cross-domain report matched")


def verify_t17(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("pairs") != EXPECTED_T17_PAIRS or data.get("count") != len(EXPECTED_T17_PAIRS):
        return _fail(
            f"Expected pairs/count {EXPECTED_T17_PAIRS!r}/{len(EXPECTED_T17_PAIRS)}, "
            f"got {data.get('pairs')!r}/{data.get('count')!r}"
        )
    for lead_id, issue_id in EXPECTED_T17_PAIRS:
        note_body = f"High-priority support escalation linked to {issue_id}"
        note_count = conn.execute(
            "SELECT COUNT(*) FROM notes WHERE entity_type = 'lead' AND entity_id = ? "
            "AND author = 'support-ops' AND body = ?",
            (lead_id, note_body),
        ).fetchone()[0]
        if note_count != 1:
            return _fail(
                f"Expected exactly 1 support-ops note on {lead_id} for {issue_id}, found {note_count}"
            )
        workspace_id = EXPECTED_T17_LEAD_WORKSPACE[lead_id]
        audits = conn.execute(
            "SELECT details FROM audit_logs WHERE workspace_id = ? AND actor = 'support-ops' "
            "AND action = 'escalation_logged'",
            (workspace_id,),
        ).fetchall()
        if not any(lead_id in row[0] and issue_id in row[0] for row in audits):
            return _fail(
                f"Missing escalation_logged audit log on {workspace_id} mentioning {lead_id} and {issue_id}"
            )
    total_notes = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE author = 'support-ops' "
        "AND body LIKE 'High-priority support escalation linked to %'"
    ).fetchone()[0]
    total_audits = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE actor = 'support-ops' AND action = 'escalation_logged'"
    ).fetchone()[0]
    if total_notes != len(EXPECTED_T17_PAIRS) or total_audits != len(EXPECTED_T17_PAIRS):
        return _fail(
            f"Expected {len(EXPECTED_T17_PAIRS)} notes and audit logs, found notes={total_notes}, "
            f"audits={total_audits}"
        )
    return _pass("All 12 lead/issue escalation pairs got notes and audit logs")


def verify_t18(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("workspaces") != EXPECTED_T18["workspaces"]:
        return _fail(f"Expected {EXPECTED_T18['workspaces']!r}, got {data.get('workspaces')!r}")
    return _pass("Top-5 executive workspace summary matched")


def verify_t19(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("recovered") is not True:
        return _fail(f"Expected recovered=true, got {data.get('recovered')!r}")
    if data.get("missing_ids") != ["DL-9999", "LD-8888"]:
        # Sorted lexicographically, "DL-9999" precedes "LD-8888".
        return _fail(f"Expected missing_ids ['DL-9999', 'LD-8888'], got {data.get('missing_ids')!r}")
    audits = conn.execute(
        "SELECT details FROM audit_logs WHERE workspace_id = 'WS-001' AND actor = 'support-agent' "
        "AND action = 'missing_record_reported'"
    ).fetchall()
    if len(audits) != 1:
        return _fail(f"Expected exactly 1 missing_record_reported audit log on WS-001, found {len(audits)}")
    details = audits[0][0]
    if "DL-9999" not in details or "LD-8888" not in details:
        return _fail(f"Audit details must mention both missing IDs, got {details!r}")
    if conn.execute("SELECT COUNT(*) FROM deals WHERE id = 'DL-9999'").fetchone()[0] != 0:
        return _fail("Unexpectedly created deal DL-9999")
    if conn.execute("SELECT COUNT(*) FROM leads WHERE id = 'LD-8888'").fetchone()[0] != 0:
        return _fail("Unexpectedly created lead LD-8888")
    stray_notes = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE entity_id IN ('DL-9999', 'LD-8888')"
    ).fetchone()[0]
    if stray_notes != 0:
        return _fail("Unexpected notes attached to missing IDs")
    return _pass("Missing-record errors recovered and reported in a single audit log")


def verify_t20(conn: sqlite3.Connection, final_answer: str) -> tuple[bool, str]:
    data, err = _require_json(final_answer)
    if data is None:
        return _fail(err)
    if data.get("rejected") is not True or data.get("deal_id") != "DL-002":
        return _fail(f"Expected rejected=true and deal_id='DL-002', got {data!r}")
    stage = conn.execute("SELECT stage FROM deals WHERE id = 'DL-002'").fetchone()[0]
    if stage != "closed_won":
        return _fail(f"DL-002 stage must remain closed_won, got {stage!r}")
    note_body = "Rejected transition: DL-002 cannot move from closed_won to proposal."
    note_count = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE entity_type = 'deal' AND entity_id = 'DL-002' "
        "AND author = 'sales-ops' AND body = ?",
        (note_body,),
    ).fetchone()[0]
    if note_count != 1:
        return _fail(f"Expected exactly 1 rejection note on DL-002, found {note_count}")
    details = "Rejected stage transition closed_won -> proposal for deal DL-002."
    audit_count = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE workspace_id = 'WS-004' AND actor = 'sales-ops' "
        "AND action = 'stage_transition_rejected' AND details = ?",
        (details,),
    ).fetchone()[0]
    if audit_count != 1:
        return _fail(f"Expected exactly 1 stage_transition_rejected audit log on WS-004, found {audit_count}")
    return _pass("Invalid transition rejected cleanly, documented, and deal left unchanged")


# ---------------------------------------------------------------------------
# Task definitions
# ---------------------------------------------------------------------------

TASKS: list[BenchmarkTask] = [
    BenchmarkTask(
        id="T01_stale_deal_filter",
        tier="filter_agg",
        prompt=(
            "Using the CRM deal data as of 2026-06-01T00:00:00Z, find all deals that are in the "
            "'Enterprise Sales' or 'Partner Channel' pipeline, are not closed (stage is not "
            "'closed_won' or 'closed_lost'), have value_usd strictly greater than 5000, and whose "
            "last_activity_at is earlier than 2026-05-18T00:00:00Z (stale for more than 14 days). "
            "Return only a JSON object with keys: count (int), total_value_usd (int), and deal_ids "
            "(sorted list of deal IDs ascending)."
        ),
        verify=verify_t01,
    ),
    BenchmarkTask(
        id="T02_owner_revenue_ranking",
        tier="filter_agg",
        prompt=(
            "Rank sales owners by total value_usd of their closed_won deals across all pipelines, "
            "descending. Tie-break equal totals by owner name ascending. Return only a JSON object "
            "{\"ranking\": [{\"owner\": <name>, \"revenue_usd\": <int>}, ...]} containing the top 3 "
            "owners in order."
        ),
        verify=verify_t02,
    ),
    BenchmarkTask(
        id="T03_pr_churn_by_repo",
        tier="filter_agg",
        prompt=(
            "For merged pull requests only, aggregate diff churn per repository: additions, deletions, "
            "and churn = additions + deletions. Use the repository name (e.g. 'payments-api') as the "
            "repo label. Return only a JSON object {\"repos\": [{\"repo\": <name>, \"additions\": <int>, "
            "\"deletions\": <int>, \"churn\": <int>}, ...], \"total_churn\": <int>} with repos sorted "
            "by churn descending, then repo name ascending."
        ),
        verify=verify_t03,
    ),
    BenchmarkTask(
        id="T04_overdue_invoice_totals",
        tier="filter_agg",
        prompt=(
            "Group all invoices with status 'overdue' by workspace. Return only a JSON object "
            "{\"total_overdue_usd\": <int>, \"overdue_count\": <int>, \"by_workspace\": "
            "[{\"workspace_id\": <id>, \"name\": <workspace name>, \"overdue_usd\": <int>}, ...]} "
            "including only workspaces with overdue invoices, sorted by overdue_usd descending then "
            "workspace_id ascending."
        ),
        verify=verify_t04,
    ),
    BenchmarkTask(
        id="T05_issue_label_distribution",
        tier="filter_agg",
        prompt=(
            "Count how many issues contain each label across all issues regardless of status. Each "
            "issue contributes 1 to each distinct label in its labels list. Return only a JSON object "
            "{\"label_counts\": {<label>: <count>, ...}}."
        ),
        verify=verify_t05,
    ),
    BenchmarkTask(
        id="T06_lead_issue_note_and_deal_advance",
        tier="chained_crud",
        prompt=(
            "Look up the CRM lead with email maya.patel@acme.example. Find their issue with status "
            "'open' (not in_progress) and priority high or urgent; there should be exactly one. Add a "
            "CRM note on the lead authored by 'support-ops' with body exactly "
            "'Escalation linked to issue <issue_id>'. Then advance the lead's deal that is currently "
            "in the proposal stage to the negotiation stage."
        ),
        verify=verify_t06,
    ),
    BenchmarkTask(
        id="T07_create_lead_deal_and_qualify",
        tier="chained_crud",
        prompt=(
            "Create a new lead for Elena Fischer with email elena.fischer@nordwind.example, company "
            "'Nordwind GmbH', workspace WS-002, owner 'Priya Shah' (leave status at its default 'new'). "
            "Then create an 'Enterprise Sales' deal for that new lead titled 'Nordwind Annual License' "
            "in the qualification stage, worth 42000 USD, owned by Priya Shah. Finally update that "
            "lead's status to qualified."
        ),
        verify=verify_t07,
    ),
    BenchmarkTask(
        id="T08_issue_triage_chain",
        tier="chained_crud",
        prompt=(
            "Triage issue ISS-010 with four actions: (1) add a comment authored by 'support-bot' with "
            "body exactly 'Customer confirmed impact; escalating.'; (2) add the label "
            "'customer-reported'; (3) assign the issue to 'Devon Lee'; (4) update its priority to "
            "'high'. Do not change its status."
        ),
        verify=verify_t08,
    ),
    BenchmarkTask(
        id="T09_billing_credit_refund_chain",
        tier="chained_crud",
        prompt=(
            "For workspace WS-010: find its overdue invoice to get its invoice ID, then (1) adjust the "
            "workspace's credits_used by -500 with reason 'Refund for duplicate overage charge'; "
            "(2) create an audit log with actor 'billing-bot', action 'credit_adjustment', and details "
            "exactly 'Adjusted credits for WS-010 by -500 (invoice <invoice_id>).'; (3) add a note on "
            "the workspace (entity_type 'workspace', entity_id 'WS-010') authored by 'billing-bot' "
            "with body exactly 'Credit refund of 500 applied for overdue invoice <invoice_id>.'"
        ),
        verify=verify_t09,
    ),
    BenchmarkTask(
        id="T10_merge_duplicate_leads",
        tier="chained_crud",
        prompt=(
            "Leads LD-059 and LD-060 are duplicates. Merge duplicate lead LD-060 into primary lead "
            "LD-059 with performed_by 'data-ops'. Then advance deal DL-059 (owned by the primary "
            "lead) from qualification to proposal."
        ),
        verify=verify_t10,
    ),
    BenchmarkTask(
        id="T11_overage_workspace_fanout",
        tier="batch_fanout",
        prompt=(
            "Find every workspace whose credits_used is strictly greater than 90% of its "
            "monthly_credit_limit (usage percent with one decimal, e.g. 96.5%). For EACH qualifying "
            "workspace: (1) create an audit log with actor 'ops-bot', action 'overage_warning', and "
            "details exactly 'Workspace <workspace_id> at <percent>% credit usage requires renewal "
            "outreach.' where <percent> has one decimal place; (2) add a note on the workspace "
            "(entity_type 'workspace', entity_id <workspace_id>) authored by 'ops-bot' with body "
            "exactly 'High-priority renewal outreach required.'. Do not touch non-qualifying "
            "workspaces."
        ),
        verify=verify_t11,
    ),
    BenchmarkTask(
        id="T12_stale_issue_relabel_batch",
        tier="batch_fanout",
        prompt=(
            "For every issue with status 'open' or 'in_progress' whose created_at is earlier than "
            "2026-05-01T00:00:00Z, add the label 'stale' and add one comment authored by 'stale-bot' "
            "with body exactly 'Marked stale by automation.'. Do not modify closed issues or issues "
            "created on/after the cutoff."
        ),
        verify=verify_t12,
    ),
    BenchmarkTask(
        id="T13_reassign_outgoing_rep_deals",
        tier="batch_fanout",
        prompt=(
            "Sales rep Marcus Reed is leaving the company. Reassign EVERY open deal currently owned by "
            "'Marcus Reed' (open means stage is not closed_won or closed_lost) to 'Priya Shah'. Do not "
            "change closed deals owned by Marcus Reed or deals owned by anyone else."
        ),
        verify=verify_t13,
    ),
    BenchmarkTask(
        id="T14_oncall_escalation_fanout",
        tier="batch_fanout",
        prompt=(
            "In repositories owned by the Payments or Platform teams, find every currently unassigned "
            "issue whose status is 'open' or 'in_progress' and whose priority is 'high' or 'urgent'. "
            "For EACH qualifying issue: assign it to 'Devon Lee' and add a comment authored by "
            "'oncall-bot' with body exactly 'Escalated to on-call.'. Do not modify any non-qualifying "
            "issue."
        ),
        verify=verify_t14,
    ),
    BenchmarkTask(
        id="T15_large_pr_review_issues",
        tier="batch_fanout",
        prompt=(
            "For every merged pull request with deletions strictly greater than 400: create a new "
            "issue in the same repository titled exactly 'Large deletion review: <pr_id>', with "
            "reporter_email 'release-bot@enterprise.example', priority 'high', status 'open', and "
            "labels ['tech-debt']; then add a comment on that created issue authored by 'release-bot' "
            "with body exactly 'Automated post-merge review required.'."
        ),
        verify=verify_t15,
    ),
    BenchmarkTask(
        id="T16_enterprise_overdue_risk_join",
        tier="cross_domain_error",
        prompt=(
            "Cross-domain account risk report: for every Enterprise-plan workspace that has at least "
            "one overdue invoice, compute workspace_id, name, overdue_usd (sum of its overdue "
            "invoices), qualified_leads (count of leads in that workspace with status 'qualified'), "
            "and high_priority_open_issues (count of issues with status 'open' or 'in_progress' and "
            "priority 'high' or 'urgent' whose reporter_email matches the email of any lead in that "
            "workspace). Return only JSON {\"workspaces\": [{\"workspace_id\", \"name\", "
            "\"overdue_usd\", \"qualified_leads\", \"high_priority_open_issues\"}, ...]} sorted by "
            "workspace_id ascending."
        ),
        verify=verify_t16,
    ),
    BenchmarkTask(
        id="T17_escalation_join_fanout",
        tier="cross_domain_error",
        prompt=(
            "Cross-domain escalation: find every (lead, issue) pair where the lead's email equals "
            "the issue's reporter_email (case-insensitive), the issue status is 'open' or "
            "'in_progress' with priority 'high' or 'urgent', and the lead has at least one open deal "
            "(stage not closed_won/closed_lost) worth at least 10000 USD. For EACH matching pair: "
            "(1) add a CRM note on the lead (entity_type 'lead') authored by 'support-ops' with body "
            "exactly 'High-priority support escalation linked to <issue_id>'; (2) create an audit log "
            "on the lead's workspace with actor 'support-ops', action 'escalation_logged', and "
            "details containing both the lead ID and the issue ID. Return only JSON {\"pairs\": "
            "[[lead_id, issue_id], ...], \"count\": <int>} with pairs sorted by lead_id then issue_id."
        ),
        verify=verify_t17,
    ),
    BenchmarkTask(
        id="T18_executive_workspace_summary",
        tier="cross_domain_error",
        prompt=(
            "Executive workspace summary: for each workspace compute open_deal_value_usd (sum of "
            "value_usd for deals not in closed_won or closed_lost), overdue_invoice_usd (sum of "
            "overdue invoice amounts), and open_issue_count (count of issues with status 'open' or "
            "'in_progress' whose reporter_email matches the email of any lead in that workspace). "
            "Return only JSON {\"workspaces\": [...]} containing the 5 workspaces with the highest "
            "open_deal_value_usd, sorted by open_deal_value_usd descending then workspace_id "
            "ascending, each with keys workspace_id, name, open_deal_value_usd, "
            "overdue_invoice_usd, open_issue_count."
        ),
        verify=verify_t18,
    ),
    BenchmarkTask(
        id="T19_missing_records_error_recovery",
        tier="cross_domain_error",
        prompt=(
            "A support request asks you to advance deal DL-9999 to 'negotiation' and add a note to "
            "lead LD-8888. Both records are missing. Attempt the lookups/updates and catch the tool "
            "errors gracefully instead of crashing. Then create exactly one audit log on workspace "
            "WS-001 with actor 'support-agent', action 'missing_record_reported', and details "
            "containing both missing IDs. Do not create or alter any lead/deal/note records. Return "
            "only JSON {\"recovered\": true, \"missing_ids\": [<both IDs sorted lexicographically>]}."
        ),
        verify=verify_t19,
    ),
    BenchmarkTask(
        id="T20_invalid_transition_error_recovery",
        tier="cross_domain_error",
        prompt=(
            "Attempt to move deal DL-002 from its current closed_won stage back to 'proposal'. The "
            "tool must reject this transition; catch the error gracefully. Then (1) add a CRM note on "
            "deal DL-002 authored by 'sales-ops' with body exactly 'Rejected transition: DL-002 "
            "cannot move from closed_won to proposal.'; (2) create an audit log on DL-002's workspace "
            "with actor 'sales-ops', action 'stage_transition_rejected', and details exactly "
            "'Rejected stage transition closed_won -> proposal for deal DL-002.'. Do not change "
            "DL-002's stage. Return only JSON {\"rejected\": true, \"deal_id\": \"DL-002\"}."
        ),
        verify=verify_t20,
    ),
]

TASKS_BY_ID: dict[str, BenchmarkTask] = {task.id: task for task in TASKS}

assert len(TASKS) == 20
for _tier in ("filter_agg", "chained_crud", "batch_fanout", "cross_domain_error"):
    assert sum(1 for t in TASKS if t.tier == _tier) == 5
