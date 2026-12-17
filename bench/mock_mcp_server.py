"""Deterministic 40-tool enterprise mock MCP server backed by SQLite.

Run over stdio with ``MOCK_DB_PATH`` pointing at a database created by
:func:`bench.seed.reset_db`. The server covers three domains:

* CRM: leads, deals, notes (15 tools)
* Issue tracker (GitHub-like): repos, issues, comments, PRs (15 tools)
* Billing & audit: workspaces, credits, invoices, audit logs (10 tools)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

DB_PATH = Path(os.environ.get("MOCK_DB_PATH", str(Path(__file__).with_name("mock.db"))))

mcp = FastMCP("enterprise-mock")

OWNERS = ["Priya Shah", "Marcus Reed", "Elena Rossi", "Tom Becker", "Aisha Khan"]
LEAD_STATUSES = ["new", "contacted", "qualified", "converted", "disqualified", "merged"]
PIPELINES = ["Enterprise Sales", "SMB Self-Serve", "Partner Channel"]
STAGES = ["prospecting", "qualification", "proposal", "negotiation", "closed_won", "closed_lost"]
OPEN_STAGES = ["prospecting", "qualification", "proposal", "negotiation"]
CLOSED_STAGES = ["closed_won", "closed_lost"]
STAGE_TRANSITIONS: dict[str, list[str]] = {
    "prospecting": ["qualification", "closed_lost"],
    "qualification": ["proposal", "closed_lost"],
    "proposal": ["negotiation", "closed_lost"],
    "negotiation": ["closed_won", "closed_lost"],
    "closed_won": [],
    "closed_lost": [],
}
ISSUE_STATUSES = ["open", "in_progress", "closed"]
PRIORITIES = ["low", "medium", "high", "urgent"]
PR_STATUSES = ["open", "merged", "closed"]
INVOICE_STATUSES = ["open", "paid", "overdue", "void"]
PLANS = ["Starter", "Growth", "Enterprise"]
NOTE_ENTITY_TABLES = {
    "lead": ("leads", "Lead"),
    "deal": ("deals", "Deal"),
    "workspace": ("workspaces", "Workspace"),
    "issue": ("issues", "Issue"),
    "pr": ("pull_requests", "Pull request"),
    "invoice": ("invoices", "Invoice"),
}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _connect() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise RuntimeError(
            f"Mock database not found at {DB_PATH}. Run bench.seed.reset_db() or set MOCK_DB_PATH."
        )
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_id(conn: sqlite3.Connection, table: str, prefix: str, width: int) -> str:
    rows = conn.execute(f"SELECT id FROM {table} WHERE id LIKE ?", (f"{prefix}%",)).fetchall()
    max_num = 0
    for row in rows:
        suffix = str(row["id"])[len(prefix):]
        if suffix.isdigit():
            max_num = max(max_num, int(suffix))
    return f"{prefix}{max_num + 1:0{width}d}"


def _row(row: sqlite3.Row | None, what: str = "Record") -> dict:
    if row is None:
        raise ValueError(f"{what} not found")
    return dict(row)


def _issue_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    raw_labels = data.pop("labels_json", "[]")
    try:
        data["labels"] = json.loads(raw_labels)
    except (TypeError, json.JSONDecodeError):
        data["labels"] = []
    return data


def _validate_choice(value: str | None, allowed: list[str], field_name: str) -> None:
    if value is not None and value not in allowed:
        raise ValueError(f"Invalid {field_name} '{value}'. Must be one of: {', '.join(allowed)}")


def _require_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _workspace_exists(conn: sqlite3.Connection, workspace_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    if row is None:
        raise ValueError(f"Workspace not found: {workspace_id}")
    return row


def _lead_exists(conn: sqlite3.Connection, lead_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        raise ValueError(f"Lead not found: {lead_id}")
    return row


def _deal_exists(conn: sqlite3.Connection, deal_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
    if row is None:
        raise ValueError(f"Deal not found: {deal_id}")
    return row


def _repo_exists(conn: sqlite3.Connection, repo_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM repos WHERE id = ?", (repo_id,)).fetchone()
    if row is None:
        raise ValueError(f"Repository not found: {repo_id}")
    return row


def _issue_exists(conn: sqlite3.Connection, issue_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if row is None:
        raise ValueError(f"Issue not found: {issue_id}")
    return row


def _parse_cutoff(cutoff_date: str) -> str:
    text = cutoff_date.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return f"{text}T00:00:00Z"
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"Invalid cutoff_date '{cutoff_date}'. Use YYYY-MM-DD or ISO-8601 timestamp."
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# CRM tools (15)
# ---------------------------------------------------------------------------


@mcp.tool()
def list_leads(
    status: Annotated[
        Literal["new", "contacted", "qualified", "converted", "disqualified", "merged"] | None,
        Field(description="Filter by CRM lead lifecycle status; omit to return all statuses."),
    ] = None,
    owner: Annotated[
        str | None,
        Field(description="Filter by the full name of the assigned sales owner, e.g. 'Priya Shah'."),
    ] = None,
    workspace_id: Annotated[
        str | None,
        Field(description="Filter by billing workspace identifier, e.g. 'WS-001'."),
    ] = None,
    email: Annotated[
        str | None,
        Field(description="Exact, case-insensitive email address filter for a specific lead."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of lead records to return in one page (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching leads to skip, for simple pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full CRM lead records (id, workspace, contact, company, status, owner, created_at), optionally filtered by status, owner, workspace, or email. Returns raw rows ordered by lead ID; aggregation should be done by the caller."""
    _validate_choice(status, LEAD_STATUSES, "status")
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if owner is not None:
        clauses.append("owner = ?")
        params.append(owner)
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    if email is not None:
        clauses.append("LOWER(email) = LOWER(?)")
        params.append(email.strip())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM leads {where} ORDER BY id LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def get_lead(
    lead_id: Annotated[
        str,
        Field(description="Unique CRM lead identifier, e.g. 'LD-001'.", min_length=1),
    ],
) -> dict:
    """Fetch a single CRM lead by its exact lead ID, including all contact, owner, and workspace fields. Raises a tool error when the lead does not exist."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if row is None:
            raise ValueError(f"Lead not found: {lead_id}")
        return dict(row)


@mcp.tool()
def search_leads(
    query: Annotated[
        str,
        Field(description="Case-insensitive substring to match against lead name, email, or company.", min_length=1),
    ],
    status: Annotated[
        Literal["new", "contacted", "qualified", "converted", "disqualified", "merged"] | None,
        Field(description="Optional lead status filter applied after text matching."),
    ] = None,
    owner: Annotated[
        str | None,
        Field(description="Optional sales owner full-name filter."),
    ] = None,
    workspace_id: Annotated[
        str | None,
        Field(description="Optional billing workspace ID filter."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of matching leads to return (1-200).", ge=1, le=200),
    ] = 50,
) -> list[dict]:
    """Search CRM leads by a free-text substring across name, email, and company, with optional status, owner, and workspace filters. Returns full lead records ordered by lead ID."""
    _require_text(query, "query")
    _validate_choice(status, LEAD_STATUSES, "status")
    pattern = f"%{query.strip().lower()}%"
    clauses = [
        "(LOWER(name) LIKE ? OR LOWER(email) LIKE ? OR LOWER(company) LIKE ?)",
    ]
    params: list[object] = [pattern, pattern, pattern]
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if owner is not None:
        clauses.append("owner = ?")
        params.append(owner)
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    sql = f"SELECT * FROM leads WHERE {' AND '.join(clauses)} ORDER BY id LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def create_lead(
    name: Annotated[
        str,
        Field(description="Full name of the primary contact at the prospect company.", min_length=1),
    ],
    email: Annotated[
        str,
        Field(description="Unique business email address for the lead; duplicates of active leads are rejected.", min_length=3),
    ],
    company: Annotated[
        str,
        Field(description="Prospect company name used for routing and reporting.", min_length=1),
    ],
    workspace_id: Annotated[
        str,
        Field(description="Owning billing workspace ID that must already exist, e.g. 'WS-002'."),
    ],
    owner: Annotated[
        str,
        Field(description="Full name of the assigned sales owner, e.g. 'Priya Shah'.", min_length=1),
    ],
    status: Annotated[
        Literal["new", "contacted", "qualified", "converted", "disqualified"] | None,
        Field(description="Initial lifecycle status; defaults to 'new' when omitted."),
    ] = None,
) -> dict:
    """Create a new CRM lead in the given workspace with a unique email and optional initial status (defaults to 'new'). Returns the newly created lead record including its generated lead ID."""
    name = _require_text(name, "name")
    email = _require_text(email, "email")
    company = _require_text(company, "company")
    owner = _require_text(owner, "owner")
    if not EMAIL_RE.match(email):
        raise ValueError(f"Invalid email address: {email}")
    chosen_status = status or "new"
    _validate_choice(chosen_status, LEAD_STATUSES, "status")
    with _connect() as conn:
        _workspace_exists(conn, workspace_id)
        existing = conn.execute(
            "SELECT id FROM leads WHERE LOWER(email) = LOWER(?) AND status != 'merged'",
            (email,),
        ).fetchone()
        if existing is not None:
            raise ValueError(f"Lead with email {email} already exists as {existing['id']}")
        lead_id = _next_id(conn, "leads", "LD-", 3)
        created_at = _now()
        conn.execute(
            "INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (lead_id, workspace_id, name, email, company, chosen_status, owner, created_at),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return _row(row, "Lead")


@mcp.tool()
def update_lead_status(
    lead_id: Annotated[
        str,
        Field(description="Lead ID whose lifecycle status should be changed, e.g. 'LD-007'."),
    ],
    new_status: Annotated[
        Literal["new", "contacted", "qualified", "converted", "disqualified"],
        Field(description="Target lifecycle status. 'merged' is reserved for merge_duplicate_leads."),
    ],
    reason: Annotated[
        str | None,
        Field(description="Optional human-readable note explaining why the status changed."),
    ] = None,
) -> dict:
    """Update a CRM lead's lifecycle status to one of new/contacted/qualified/converted/disqualified. Rejects unknown leads, merged leads, and no-op status changes; returns the updated lead record."""
    _validate_choice(new_status, ["new", "contacted", "qualified", "converted", "disqualified"], "new_status")
    with _connect() as conn:
        lead = _lead_exists(conn, lead_id)
        if lead["status"] == "merged":
            raise ValueError(f"Cannot update status of merged lead {lead_id}")
        if lead["status"] == new_status:
            raise ValueError(f"Lead {lead_id} is already in status '{new_status}'")
        conn.execute("UPDATE leads SET status = ? WHERE id = ?", (new_status, lead_id))
        conn.commit()
        updated = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        result = dict(updated)
        result["previous_status"] = lead["status"]
        if reason:
            result["reason"] = reason
        return result


@mcp.tool()
def list_deals(
    pipeline: Annotated[
        Literal["Enterprise Sales", "SMB Self-Serve", "Partner Channel"] | None,
        Field(description="Filter by sales pipeline name; omit to include every pipeline."),
    ] = None,
    stage: Annotated[
        Literal["prospecting", "qualification", "proposal", "negotiation", "closed_won", "closed_lost"] | None,
        Field(description="Filter by exact deal stage; closed stages are 'closed_won' and 'closed_lost'."),
    ] = None,
    owner: Annotated[
        str | None,
        Field(description="Filter by deal owner's full name, e.g. 'Marcus Reed'."),
    ] = None,
    lead_id: Annotated[
        str | None,
        Field(description="Filter deals linked to a specific CRM lead ID."),
    ] = None,
    workspace_id: Annotated[
        str | None,
        Field(description="Filter deals belonging to a specific workspace ID."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of deal records to return (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching deals to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full CRM deal records (id, workspace, lead, title, pipeline, stage, value_usd, owner, last_activity_at), optionally filtered by pipeline, stage, owner, lead, or workspace. Returns raw rows ordered by deal ID; no aggregation is performed."""
    _validate_choice(pipeline, PIPELINES, "pipeline")
    _validate_choice(stage, STAGES, "stage")
    clauses: list[str] = []
    params: list[object] = []
    for column, value in (
        ("pipeline", pipeline),
        ("stage", stage),
        ("owner", owner),
        ("lead_id", lead_id),
        ("workspace_id", workspace_id),
    ):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM deals {where} ORDER BY id LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def get_deal(
    deal_id: Annotated[
        str,
        Field(description="Unique CRM deal identifier, e.g. 'DL-001'.", min_length=1),
    ],
) -> dict:
    """Fetch a single CRM deal by exact deal ID with all pipeline, stage, value, owner, and last-activity fields. Raises a tool error if the deal ID does not exist."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        if row is None:
            raise ValueError(f"Deal not found: {deal_id}")
        return dict(row)


@mcp.tool()
def create_deal(
    lead_id: Annotated[
        str,
        Field(description="Existing CRM lead ID that owns this opportunity; determines the workspace."),
    ],
    title: Annotated[
        str,
        Field(description="Human-readable deal/opportunity title shown on the pipeline board.", min_length=1),
    ],
    pipeline: Annotated[
        Literal["Enterprise Sales", "SMB Self-Serve", "Partner Channel"],
        Field(description="Sales pipeline the deal belongs to."),
    ],
    stage: Annotated[
        Literal["prospecting", "qualification", "proposal", "negotiation", "closed_won", "closed_lost"],
        Field(description="Initial stage of the deal; must be a valid pipeline stage."),
    ],
    value_usd: Annotated[
        int,
        Field(description="Whole-dollar annual contract value in USD; must be greater than zero.", gt=0),
    ],
    owner: Annotated[
        str,
        Field(description="Full name of the sales rep who owns the deal.", min_length=1),
    ],
) -> dict:
    """Create a new CRM deal linked to an existing lead, inheriting the lead's workspace. Returns the created deal record with its generated deal ID."""
    title = _require_text(title, "title")
    owner = _require_text(owner, "owner")
    _validate_choice(pipeline, PIPELINES, "pipeline")
    _validate_choice(stage, STAGES, "stage")
    if value_usd <= 0:
        raise ValueError("value_usd must be greater than zero")
    with _connect() as conn:
        lead = _lead_exists(conn, lead_id)
        if lead["status"] == "merged":
            raise ValueError(f"Cannot create deal for merged lead {lead_id}")
        deal_id = _next_id(conn, "deals", "DL-", 3)
        now = _now()
        conn.execute(
            "INSERT INTO deals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (deal_id, lead["workspace_id"], lead_id, title, pipeline, stage, value_usd, owner, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        return _row(row, "Deal")


@mcp.tool()
def update_deal_stage(
    deal_id: Annotated[
        str,
        Field(description="Deal ID whose pipeline stage should be advanced.", min_length=1),
    ],
    new_stage: Annotated[
        Literal["prospecting", "qualification", "proposal", "negotiation", "closed_won", "closed_lost"],
        Field(description="Target stage. Transitions must follow pipeline order; closed deals are terminal."),
    ],
    reason: Annotated[
        str | None,
        Field(description="Optional audit reason or note describing why the deal moved."),
    ] = None,
) -> dict:
    """Advance a deal to an allowed next pipeline stage and refresh its last_activity_at timestamp. Enforces stage order (prospecting→qualification→proposal→negotiation→closed_won/closed_lost); invalid or backward transitions raise a structured tool error."""
    _validate_choice(new_stage, STAGES, "new_stage")
    with _connect() as conn:
        deal = _deal_exists(conn, deal_id)
        current = deal["stage"]
        allowed = STAGE_TRANSITIONS.get(current, [])
        if new_stage not in allowed:
            allowed_text = ", ".join(allowed) if allowed else "none (terminal stage)"
            raise ValueError(
                f"Invalid stage transition for {deal_id}: cannot move from '{current}' to "
                f"'{new_stage}'. Allowed next stages: {allowed_text}."
            )
        now = _now()
        conn.execute(
            "UPDATE deals SET stage = ?, last_activity_at = ? WHERE id = ?",
            (new_stage, now, deal_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        result = dict(updated)
        result["previous_stage"] = current
        if reason:
            result["reason"] = reason
        return result


@mcp.tool()
def assign_deal_owner(
    deal_id: Annotated[
        str,
        Field(description="Deal ID that should be reassigned to a different sales owner.", min_length=1),
    ],
    new_owner: Annotated[
        str,
        Field(description="Full name of the new sales owner, e.g. 'Priya Shah'.", min_length=1),
    ],
    reason: Annotated[
        str | None,
        Field(description="Optional reason for reassignment (e.g. territory change)."),
    ] = None,
) -> dict:
    """Reassign a deal to another sales owner and refresh last_activity_at. Validates that the deal exists and the owner name is non-empty; returns the updated deal record with previous_owner."""
    new_owner = _require_text(new_owner, "new_owner")
    with _connect() as conn:
        deal = _deal_exists(conn, deal_id)
        previous = deal["owner"]
        conn.execute(
            "UPDATE deals SET owner = ?, last_activity_at = ? WHERE id = ?",
            (new_owner, _now(), deal_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        result = dict(updated)
        result["previous_owner"] = previous
        if reason:
            result["reason"] = reason
        return result


@mcp.tool()
def list_pipelines() -> list[dict]:
    """List the configured CRM sales pipelines with their ordered stages, active deal counts, and open pipeline value in USD. Useful for discovering valid pipeline and stage values before filtering deals."""
    with _connect() as conn:
        results: list[dict] = []
        for pipeline in PIPELINES:
            deals = conn.execute(
                "SELECT stage, value_usd FROM deals WHERE pipeline = ?", (pipeline,)
            ).fetchall()
            stage_counts = {stage: 0 for stage in STAGES}
            open_count = 0
            open_value = 0
            for deal in deals:
                stage_counts[deal["stage"]] += 1
                if deal["stage"] in OPEN_STAGES:
                    open_count += 1
                    open_value += deal["value_usd"]
            results.append(
                {
                    "name": pipeline,
                    "stages": STAGES,
                    "deal_count": len(deals),
                    "stage_counts": stage_counts,
                    "open_deal_count": open_count,
                    "open_value_usd": open_value,
                }
            )
        return results


@mcp.tool()
def add_note(
    entity_type: Annotated[
        Literal["lead", "deal", "workspace", "issue", "pr", "invoice"],
        Field(description="Type of CRM/tracker record the note attaches to."),
    ],
    entity_id: Annotated[
        str,
        Field(description="ID of the entity to attach the note to; must exist in the database.", min_length=1),
    ],
    author: Annotated[
        str,
        Field(description="Name or agent identifier of the note author, e.g. 'support-ops'.", min_length=1),
    ],
    body: Annotated[
        str,
        Field(description="Full text body of the note; stored verbatim with a runtime timestamp.", min_length=1),
    ],
) -> dict:
    """Append a CRM note to an existing lead, deal, workspace, issue, pull request, or invoice. Validates the target entity exists and returns the created note record with its generated ID."""
    _validate_choice(entity_type, list(NOTE_ENTITY_TABLES), "entity_type")
    entity_id = _require_text(entity_id, "entity_id")
    author = _require_text(author, "author")
    body = _require_text(body, "body")
    table, label = NOTE_ENTITY_TABLES[entity_type]
    with _connect() as conn:
        exists = conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (entity_id,)).fetchone()
        if exists is None:
            raise ValueError(f"{label} not found: {entity_id}")
        note_id = _next_id(conn, "notes", "NOTE-", 3)
        created_at = _now()
        conn.execute(
            "INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?)",
            (note_id, entity_type, entity_id, author, body, created_at),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return _row(row, "Note")


@mcp.tool()
def list_notes(
    entity_type: Annotated[
        Literal["lead", "deal", "workspace", "issue", "pr", "invoice"] | None,
        Field(description="Filter notes by attached entity type; omit to search all entity types."),
    ] = None,
    entity_id: Annotated[
        str | None,
        Field(description="Filter notes attached to a specific entity ID, e.g. 'LD-001' or 'WS-003'."),
    ] = None,
    author: Annotated[
        str | None,
        Field(description="Filter notes written by a specific author identifier."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of notes to return (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching notes to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full CRM note records (id, entity_type, entity_id, author, body, created_at), optionally filtered by entity type, entity ID, or author. Returns raw records ordered by creation time then note ID."""
    _validate_choice(entity_type, list(NOTE_ENTITY_TABLES), "entity_type")
    clauses: list[str] = []
    params: list[object] = []
    if entity_type is not None:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    if entity_id is not None:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    if author is not None:
        clauses.append("author = ?")
        params.append(author)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM notes {where} ORDER BY created_at, id LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def merge_duplicate_leads(
    primary_lead_id: Annotated[
        str,
        Field(description="Lead ID of the surviving canonical record that will absorb the duplicate."),
    ],
    duplicate_lead_id: Annotated[
        str,
        Field(description="Lead ID of the duplicate record to merge into the primary and mark as 'merged'."),
    ],
    performed_by: Annotated[
        str,
        Field(description="Name or agent identifier performing the merge, recorded on the primary lead's note.", min_length=1),
    ] = "data-ops",
) -> dict:
    """Merge a duplicate CRM lead into a primary lead: moves all deals and notes from duplicate to primary, marks the duplicate lead status as 'merged', and appends an audit note on the primary lead. Rejects identical IDs, missing leads, or already-merged duplicates."""
    performed_by = _require_text(performed_by, "performed_by")
    if primary_lead_id == duplicate_lead_id:
        raise ValueError("primary_lead_id and duplicate_lead_id must be different")
    with _connect() as conn:
        primary = _lead_exists(conn, primary_lead_id)
        duplicate = _lead_exists(conn, duplicate_lead_id)
        if duplicate["status"] == "merged":
            raise ValueError(f"Lead {duplicate_lead_id} has already been merged")
        if primary["status"] == "merged":
            raise ValueError(f"Primary lead {primary_lead_id} is marked as merged and cannot absorb records")
        deal_ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM deals WHERE lead_id = ? ORDER BY id", (duplicate_lead_id,)
            ).fetchall()
        ]
        conn.execute(
            "UPDATE deals SET lead_id = ? WHERE lead_id = ?",
            (primary_lead_id, duplicate_lead_id),
        )
        notes_moved = conn.execute(
            "SELECT COUNT(*) AS c FROM notes WHERE entity_type = 'lead' AND entity_id = ?",
            (duplicate_lead_id,),
        ).fetchone()["c"]
        conn.execute(
            "UPDATE notes SET entity_id = ? WHERE entity_type = 'lead' AND entity_id = ?",
            (primary_lead_id, duplicate_lead_id),
        )
        conn.execute(
            "UPDATE leads SET status = 'merged' WHERE id = ?",
            (duplicate_lead_id,),
        )
        note_id = _next_id(conn, "notes", "NOTE-", 3)
        body = (
            f"Merged duplicate lead {duplicate_lead_id} into {primary_lead_id} "
            f"(performed by {performed_by}); moved {len(deal_ids)} deal(s) and {notes_moved} note(s)."
        )
        conn.execute(
            "INSERT INTO notes VALUES (?, 'lead', ?, ?, ?, ?)",
            (note_id, primary_lead_id, performed_by, body, _now()),
        )
        conn.commit()
        updated_primary = conn.execute(
            "SELECT * FROM leads WHERE id = ?", (primary_lead_id,)
        ).fetchone()
        updated_duplicate = conn.execute(
            "SELECT * FROM leads WHERE id = ?", (duplicate_lead_id,)
        ).fetchone()
        return {
            "primary_lead": dict(updated_primary),
            "duplicate_lead": dict(updated_duplicate),
            "deals_moved": deal_ids,
            "notes_moved": notes_moved,
            "merge_note_id": note_id,
        }


@mcp.tool()
def get_owner_summary(
    owner: Annotated[
        str,
        Field(description="Full name of the sales rep to summarize, e.g. 'Priya Shah'.", min_length=1),
    ],
) -> dict:
    """Compute a full CRM summary for one sales rep: lead count, open/won/lost deal counts, open pipeline value, closed-won revenue, and the list of their open deal IDs. Returns structured metrics for a single owner."""
    owner = _require_text(owner, "owner")
    with _connect() as conn:
        leads = conn.execute(
            "SELECT COUNT(*) AS c FROM leads WHERE owner = ?", (owner,)
        ).fetchone()["c"]
        deals = conn.execute("SELECT * FROM deals WHERE owner = ? ORDER BY id", (owner,)).fetchall()
        open_deals = [d for d in deals if d["stage"] in OPEN_STAGES]
        won_deals = [d for d in deals if d["stage"] == "closed_won"]
        lost_deals = [d for d in deals if d["stage"] == "closed_lost"]
        return {
            "owner": owner,
            "lead_count": leads,
            "deal_count": len(deals),
            "open_deal_count": len(open_deals),
            "won_deal_count": len(won_deals),
            "lost_deal_count": len(lost_deals),
            "open_pipeline_value_usd": sum(d["value_usd"] for d in open_deals),
            "closed_won_revenue_usd": sum(d["value_usd"] for d in won_deals),
            "open_deal_ids": [d["id"] for d in open_deals],
        }


# ---------------------------------------------------------------------------
# Issue tracker tools (15)
# ---------------------------------------------------------------------------


@mcp.tool()
def list_repos() -> list[dict]:
    """List all code repositories tracked by the issue tracker with their IDs, names, and owning engineering teams. Returns full repository records ordered by repo ID."""
    with _connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM repos ORDER BY id").fetchall()]


@mcp.tool()
def list_issues(
    repo_id: Annotated[
        str | None,
        Field(description="Filter by repository ID, e.g. 'RP-01' (payments-api)."),
    ] = None,
    status: Annotated[
        Literal["open", "in_progress", "closed"] | None,
        Field(description="Filter by issue workflow status."),
    ] = None,
    priority: Annotated[
        Literal["low", "medium", "high", "urgent"] | None,
        Field(description="Filter by issue priority level."),
    ] = None,
    assignee: Annotated[
        str | None,
        Field(description="Filter by assignee full name; use '' to find unassigned issues."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of issues to return (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching issues to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full issue records (id, repo_id, title, reporter_email, status, priority, labels list, assignee, created_at), optionally filtered by repo, status, priority, or assignee. Returns raw rows ordered by issue ID; perform counting/filtering at the caller."""
    _validate_choice(status, ISSUE_STATUSES, "status")
    _validate_choice(priority, PRIORITIES, "priority")
    clauses: list[str] = []
    params: list[object] = []
    if repo_id is not None:
        clauses.append("repo_id = ?")
        params.append(repo_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if priority is not None:
        clauses.append("priority = ?")
        params.append(priority)
    if assignee is not None:
        if assignee == "":
            clauses.append("(assignee IS NULL OR assignee = '')")
        else:
            clauses.append("assignee = ?")
            params.append(assignee)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM issues {where} ORDER BY id LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _connect() as conn:
        return [_issue_dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def get_issue(
    issue_id: Annotated[
        str,
        Field(description="Unique issue identifier, e.g. 'ISS-010'.", min_length=1),
    ],
) -> dict:
    """Fetch a single issue by exact issue ID with parsed labels, reporter, assignee, priority, and status. Raises a structured tool error when the issue does not exist."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        if row is None:
            raise ValueError(f"Issue not found: {issue_id}")
        return _issue_dict(row)


@mcp.tool()
def create_issue(
    repo_id: Annotated[
        str,
        Field(description="Repository ID where the issue should be filed; must exist, e.g. 'RP-02'."),
    ],
    title: Annotated[
        str,
        Field(description="Short descriptive issue title shown in lists and search.", min_length=1),
    ],
    reporter_email: Annotated[
        str,
        Field(description="Email address of the person who reported the issue.", min_length=3),
    ],
    priority: Annotated[
        Literal["low", "medium", "high", "urgent"],
        Field(description="Issue priority used for triage and SLA tracking."),
    ] = "medium",
    labels: Annotated[
        list[str] | None,
        Field(description="Optional list of initial labels, e.g. ['bug', 'tech-debt']."),
    ] = None,
    assignee: Annotated[
        str | None,
        Field(description="Optional full name of the engineer initially assigned to the issue."),
    ] = None,
    status: Annotated[
        Literal["open", "in_progress", "closed"],
        Field(description="Initial workflow status of the issue."),
    ] = "open",
) -> dict:
    """Create a new issue in an existing repository with title, reporter email, priority, optional labels, assignee, and status. Returns the created issue with its generated ID."""
    title = _require_text(title, "title")
    reporter_email = _require_text(reporter_email, "reporter_email")
    _validate_choice(priority, PRIORITIES, "priority")
    _validate_choice(status, ISSUE_STATUSES, "status")
    if not EMAIL_RE.match(reporter_email):
        raise ValueError(f"Invalid reporter_email: {reporter_email}")
    clean_labels: list[str] = []
    for label in labels or []:
        clean = _require_text(label, "label")
        if clean not in clean_labels:
            clean_labels.append(clean)
    with _connect() as conn:
        _repo_exists(conn, repo_id)
        issue_id = _next_id(conn, "issues", "ISS-", 3)
        conn.execute(
            "INSERT INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                issue_id,
                repo_id,
                title,
                reporter_email,
                status,
                priority,
                json.dumps(clean_labels),
                assignee,
                _now(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        return _issue_dict(row)


@mcp.tool()
def update_issue(
    issue_id: Annotated[
        str,
        Field(description="Issue ID to modify, e.g. 'ISS-010'.", min_length=1),
    ],
    status: Annotated[
        Literal["open", "in_progress", "closed"] | None,
        Field(description="New workflow status, if changing."),
    ] = None,
    priority: Annotated[
        Literal["low", "medium", "high", "urgent"] | None,
        Field(description="New priority level, if changing."),
    ] = None,
    title: Annotated[
        str | None,
        Field(description="Replacement issue title, if changing."),
    ] = None,
) -> dict:
    """Update one or more editable fields (status, priority, title) on an existing issue and return the updated issue. Rejects calls with no fields provided."""
    _validate_choice(status, ISSUE_STATUSES, "status")
    _validate_choice(priority, PRIORITIES, "priority")
    if status is None and priority is None and title is None:
        raise ValueError("At least one of status, priority, or title must be provided")
    with _connect() as conn:
        _issue_exists(conn, issue_id)
        updates: list[str] = []
        params: list[object] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if priority is not None:
            updates.append("priority = ?")
            params.append(priority)
        if title is not None:
            updates.append("title = ?")
            params.append(_require_text(title, "title"))
        params.append(issue_id)
        conn.execute(f"UPDATE issues SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        return _issue_dict(row)


@mcp.tool()
def add_issue_comment(
    issue_id: Annotated[
        str,
        Field(description="Issue ID to comment on, e.g. 'ISS-010'.", min_length=1),
    ],
    author: Annotated[
        str,
        Field(description="Name or bot identifier of the comment author.", min_length=1),
    ],
    body: Annotated[
        str,
        Field(description="Comment text to append to the issue discussion.", min_length=1),
    ],
) -> dict:
    """Append a timestamped comment to an existing issue and return the created comment record with its generated comment ID. Raises if the issue does not exist."""
    author = _require_text(author, "author")
    body = _require_text(body, "body")
    with _connect() as conn:
        _issue_exists(conn, issue_id)
        comment_id = _next_id(conn, "issue_comments", "CMT-", 4)
        created_at = _now()
        conn.execute(
            "INSERT INTO issue_comments VALUES (?, ?, ?, ?, ?)",
            (comment_id, issue_id, author, body, created_at),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM issue_comments WHERE id = ?", (comment_id,)).fetchone()
        return _row(row, "Comment")


@mcp.tool()
def list_issue_comments(
    issue_id: Annotated[
        str,
        Field(description="Issue ID whose comment thread should be returned.", min_length=1),
    ],
) -> list[dict]:
    """List all comments for a given issue ordered chronologically. Returns full comment records (id, issue_id, author, body, created_at) and raises if the issue is missing."""
    with _connect() as conn:
        _issue_exists(conn, issue_id)
        rows = conn.execute(
            "SELECT * FROM issue_comments WHERE issue_id = ? ORDER BY created_at, id",
            (issue_id,),
        ).fetchall()
        return [dict(r) for r in rows]


@mcp.tool()
def add_issue_label(
    issue_id: Annotated[
        str,
        Field(description="Issue ID to label, e.g. 'ISS-003'.", min_length=1),
    ],
    label: Annotated[
        str,
        Field(description="Label text to add, e.g. 'stale'; idempotent if already present.", min_length=1),
    ],
) -> dict:
    """Add a label to an existing issue's label list (without duplicates) and return the updated issue with an 'added' flag. Raises if the issue does not exist or label is blank."""
    label = _require_text(label, "label")
    with _connect() as conn:
        issue = _issue_exists(conn, issue_id)
        data = _issue_dict(issue)
        labels = list(data["labels"])
        added = label not in labels
        if added:
            labels.append(label)
            conn.execute(
                "UPDATE issues SET labels_json = ? WHERE id = ?",
                (json.dumps(labels), issue_id),
            )
            conn.commit()
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        result = _issue_dict(row)
        result["added"] = added
        return result


@mcp.tool()
def assign_issue(
    issue_id: Annotated[
        str,
        Field(description="Issue ID to assign, e.g. 'ISS-006'.", min_length=1),
    ],
    assignee: Annotated[
        str,
        Field(description="Full name of the engineer assuming ownership of the issue.", min_length=1),
    ],
) -> dict:
    """Assign an existing issue to an engineer, replacing any previous assignee, and return the updated issue record."""
    assignee = _require_text(assignee, "assignee")
    with _connect() as conn:
        _issue_exists(conn, issue_id)
        conn.execute("UPDATE issues SET assignee = ? WHERE id = ?", (assignee, issue_id))
        conn.commit()
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        return _issue_dict(row)


@mcp.tool()
def list_prs(
    repo_id: Annotated[
        str | None,
        Field(description="Filter pull requests by repository ID, e.g. 'RP-04'."),
    ] = None,
    status: Annotated[
        Literal["open", "merged", "closed"] | None,
        Field(description="Filter by pull request lifecycle status."),
    ] = None,
    author: Annotated[
        str | None,
        Field(description="Filter by pull request author's full name."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of pull requests to return (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching pull requests to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full pull request records (id, repo_id, title, author, status, files_changed, additions, deletions), optionally filtered by repo, status, or author. Returns raw rows ordered by PR ID; perform churn aggregation at the caller."""
    _validate_choice(status, PR_STATUSES, "status")
    clauses: list[str] = []
    params: list[object] = []
    if repo_id is not None:
        clauses.append("repo_id = ?")
        params.append(repo_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if author is not None:
        clauses.append("author = ?")
        params.append(author)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM pull_requests {where} ORDER BY id LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def get_pr(
    pr_id: Annotated[
        str,
        Field(description="Unique pull request identifier, e.g. 'PR-002'.", min_length=1),
    ],
) -> dict:
    """Fetch a single pull request by exact PR ID, including diff size statistics (files changed, additions, deletions). Raises a structured error if the PR does not exist."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
        if row is None:
            raise ValueError(f"Pull request not found: {pr_id}")
        return dict(row)


@mcp.tool()
def get_pr_stats(
    repo_id: Annotated[
        str,
        Field(description="Repository ID to compute pull request statistics for, e.g. 'RP-01'.", min_length=1),
    ],
    status: Annotated[
        Literal["open", "merged", "closed"] | None,
        Field(description="Optional PR status filter; omit to aggregate all statuses."),
    ] = None,
) -> dict:
    """Aggregate pull request diff statistics for ONE repository (optionally filtered by status): PR count, total files changed, additions, deletions, total churn, and averages. Loop over list_repos() to compare repositories."""
    _validate_choice(status, PR_STATUSES, "status")
    with _connect() as conn:
        _repo_exists(conn, repo_id)
        if status is None:
            rows = conn.execute(
                "SELECT * FROM pull_requests WHERE repo_id = ?", (repo_id,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM pull_requests WHERE repo_id = ? AND status = ?",
                (repo_id, status),
            ).fetchall()
        count = len(rows)
        additions = sum(r["additions"] for r in rows)
        deletions = sum(r["deletions"] for r in rows)
        files = sum(r["files_changed"] for r in rows)
        return {
            "repo_id": repo_id,
            "status_filter": status,
            "pr_count": count,
            "total_files_changed": files,
            "total_additions": additions,
            "total_deletions": deletions,
            "total_churn": additions + deletions,
            "avg_additions": round(additions / count, 2) if count else 0.0,
            "avg_deletions": round(deletions / count, 2) if count else 0.0,
        }


@mcp.tool()
def close_stale_issues(
    cutoff_date: Annotated[
        str,
        Field(description="Cutoff date/timestamp (YYYY-MM-DD or ISO-8601); issues created before it are stale.", min_length=8),
    ],
    repo_id: Annotated[
        str | None,
        Field(description="Optional repository ID to limit the cleanup to a single repo."),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(description="When true, only report which issues would be closed without mutating data."),
    ] = False,
) -> dict:
    """Close open/in-progress issues created before a cutoff date, optionally limited to one repository. Adds an auto-close comment to each closed issue unless dry_run is true. Returns the list of affected issue IDs."""
    cutoff = _parse_cutoff(cutoff_date)
    with _connect() as conn:
        if repo_id is not None:
            _repo_exists(conn, repo_id)
        clauses = ["status IN ('open', 'in_progress')", "created_at < ?"]
        params: list[object] = [cutoff]
        if repo_id is not None:
            clauses.append("repo_id = ?")
            params.append(repo_id)
        rows = conn.execute(
            f"SELECT id FROM issues WHERE {' AND '.join(clauses)} ORDER BY id", params
        ).fetchall()
        issue_ids = [r["id"] for r in rows]
        if dry_run:
            return {"cutoff": cutoff, "repo_id": repo_id, "dry_run": True, "closed": [], "would_close": issue_ids, "count": len(issue_ids)}
        if not issue_ids:
            return {"cutoff": cutoff, "repo_id": repo_id, "dry_run": False, "closed": [], "would_close": [], "count": 0}
        now = _now()
        for issue_id in issue_ids:
            conn.execute("UPDATE issues SET status = 'closed' WHERE id = ?", (issue_id,))
            comment_id = _next_id(conn, "issue_comments", "CMT-", 4)
            conn.execute(
                "INSERT INTO issue_comments VALUES (?, ?, ?, ?, ?)",
                (comment_id, issue_id, "stale-bot", "Closed automatically as stale.", now),
            )
        conn.commit()
        return {"cutoff": cutoff, "repo_id": repo_id, "dry_run": False, "closed": issue_ids, "count": len(issue_ids)}


@mcp.tool()
def search_issues_by_email(
    email: Annotated[
        str,
        Field(description="Reporter email address to match case-insensitively.", min_length=3),
    ],
    status: Annotated[
        Literal["open", "in_progress", "closed"] | None,
        Field(description="Optional workflow status filter applied after email matching."),
    ] = None,
) -> list[dict]:
    """Find all issues reported by a specific email address (case-insensitive), optionally filtered by status. Returns full issue records ordered by issue ID; useful for linking CRM leads to support issues."""
    email = _require_text(email, "email")
    _validate_choice(status, ISSUE_STATUSES, "status")
    clauses = ["LOWER(reporter_email) = LOWER(?)"]
    params: list[object] = [email]
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM issues WHERE {' AND '.join(clauses)} ORDER BY id", params
        ).fetchall()
        return [_issue_dict(r) for r in rows]


@mcp.tool()
def get_repo_health(
    repo_id: Annotated[
        str,
        Field(description="Repository ID to summarize health metrics for, e.g. 'RP-01'.", min_length=1),
    ],
) -> dict:
    """Compute a health snapshot for one repository: issue counts by status, open high/urgent priority issue count, PR counts by status, and merged PR churn. Returns aggregated metrics for a single repo."""
    with _connect() as conn:
        repo = _repo_exists(conn, repo_id)
        issues = conn.execute("SELECT * FROM issues WHERE repo_id = ?", (repo_id,)).fetchall()
        prs = conn.execute("SELECT * FROM pull_requests WHERE repo_id = ?", (repo_id,)).fetchall()
        merged = [p for p in prs if p["status"] == "merged"]
        return {
            "repo_id": repo["id"],
            "name": repo["name"],
            "owner_team": repo["owner_team"],
            "issue_count": len(issues),
            "open_issue_count": sum(1 for i in issues if i["status"] in ("open", "in_progress")),
            "high_priority_open_issue_count": sum(
                1
                for i in issues
                if i["status"] in ("open", "in_progress") and i["priority"] in ("high", "urgent")
            ),
            "pr_count": len(prs),
            "open_pr_count": sum(1 for p in prs if p["status"] == "open"),
            "merged_pr_count": len(merged),
            "merged_additions": sum(p["additions"] for p in merged),
            "merged_deletions": sum(p["deletions"] for p in merged),
        }


# ---------------------------------------------------------------------------
# Billing & audit tools (10)
# ---------------------------------------------------------------------------


@mcp.tool()
def list_workspaces(
    plan: Annotated[
        Literal["Starter", "Growth", "Enterprise"] | None,
        Field(description="Filter by subscription plan tier; omit to return all workspaces."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of workspaces to return (1-100).", ge=1, le=100),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of workspaces to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full billing workspace records (id, name, plan, monthly_credit_limit, credits_used), optionally filtered by plan. Returns raw rows ordered by workspace ID; compute usage ratios and overages at the caller."""
    _validate_choice(plan, PLANS, "plan")
    clauses: list[str] = []
    params: list[object] = []
    if plan is not None:
        clauses.append("plan = ?")
        params.append(plan)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM workspaces {where} ORDER BY id LIMIT ? OFFSET ?", params
        ).fetchall()
        return [dict(r) for r in rows]


@mcp.tool()
def get_workspace(
    workspace_id: Annotated[
        str,
        Field(description="Unique billing workspace identifier, e.g. 'WS-006'.", min_length=1),
    ],
) -> dict:
    """Fetch a single workspace record with plan, monthly credit limit, and credits used. Raises a structured tool error if the workspace ID does not exist."""
    with _connect() as conn:
        return dict(_workspace_exists(conn, workspace_id))


@mcp.tool()
def get_credit_usage(
    workspace_id: Annotated[
        str,
        Field(description="Workspace ID whose credit consumption should be calculated.", min_length=1),
    ],
) -> dict:
    """Calculate credit consumption metrics for one workspace: monthly limit, credits used, remaining credits, percent used, and whether the workspace is over its limit."""
    with _connect() as conn:
        ws = _workspace_exists(conn, workspace_id)
        limit = ws["monthly_credit_limit"]
        used = ws["credits_used"]
        return {
            "workspace_id": ws["id"],
            "name": ws["name"],
            "plan": ws["plan"],
            "monthly_credit_limit": limit,
            "credits_used": used,
            "credits_remaining": limit - used,
            "percent_used": round((used / limit) * 100, 2) if limit else 0.0,
            "over_limit": used > limit,
        }


@mcp.tool()
def adjust_workspace_credits(
    workspace_id: Annotated[
        str,
        Field(description="Workspace ID whose credits_used counter should be adjusted.", min_length=1),
    ],
    delta: Annotated[
        int,
        Field(description="Signed integer change to credits_used (positive adds usage, negative refunds).", ge=-1000000, le=1000000),
    ],
    reason: Annotated[
        str | None,
        Field(description="Optional human-readable reason for the manual adjustment."),
    ] = None,
) -> dict:
    """Apply a signed integer delta to a workspace's credits_used counter, rejecting adjustments that would make usage negative. Returns the updated workspace with previous_credits_used and delta; does not create an audit log automatically."""
    with _connect() as conn:
        ws = _workspace_exists(conn, workspace_id)
        previous = ws["credits_used"]
        new_used = previous + delta
        if new_used < 0:
            raise ValueError(
                f"Credit adjustment would result in negative credits_used for {workspace_id}: "
                f"{previous} + ({delta}) = {new_used}"
            )
        conn.execute(
            "UPDATE workspaces SET credits_used = ? WHERE id = ?", (new_used, workspace_id)
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        result = dict(updated)
        result["previous_credits_used"] = previous
        result["delta"] = delta
        if reason:
            result["reason"] = reason
        return result


@mcp.tool()
def list_invoices(
    workspace_id: Annotated[
        str | None,
        Field(description="Filter invoices by billing workspace ID, e.g. 'WS-003'."),
    ] = None,
    status: Annotated[
        Literal["open", "paid", "overdue", "void"] | None,
        Field(description="Filter by invoice settlement status."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of invoice records to return (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching invoices to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full invoice records (id, workspace_id, amount_usd, status, issued_at), optionally filtered by workspace or status. Returns raw rows ordered by invoice ID; aggregate totals at the caller."""
    _validate_choice(status, INVOICE_STATUSES, "status")
    clauses: list[str] = []
    params: list[object] = []
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM invoices {where} ORDER BY id LIMIT ? OFFSET ?", params
        ).fetchall()
        return [dict(r) for r in rows]


@mcp.tool()
def get_overdue_invoices(
    workspace_id: Annotated[
        str | None,
        Field(description="Optional workspace ID to restrict overdue invoices to one customer."),
    ] = None,
) -> list[dict]:
    """Return all invoices whose status is 'overdue', optionally limited to a single workspace, ordered oldest first. Returns full invoice records with amount and issue date."""
    with _connect() as conn:
        if workspace_id is not None:
            _workspace_exists(conn, workspace_id)
            rows = conn.execute(
                "SELECT * FROM invoices WHERE status = 'overdue' AND workspace_id = ? "
                "ORDER BY issued_at, id",
                (workspace_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM invoices WHERE status = 'overdue' ORDER BY issued_at, id"
            ).fetchall()
        return [dict(r) for r in rows]


@mcp.tool()
def create_audit_log(
    workspace_id: Annotated[
        str,
        Field(description="Existing workspace ID the audit entry belongs to, e.g. 'WS-001'."),
    ],
    actor: Annotated[
        str,
        Field(description="Identifier for who performed the action, e.g. 'billing-bot' or 'support-ops'.", min_length=1),
    ],
    action: Annotated[
        str,
        Field(description="Machine-readable action code, e.g. 'overage_warning' or 'escalation_logged'.", min_length=1),
    ],
    details: Annotated[
        str,
        Field(description="Free-text details explaining the audited event; stored verbatim.", min_length=1),
    ],
) -> dict:
    """Create an immutable billing/operations audit log entry for an existing workspace and return the created record with its generated audit ID and timestamp."""
    actor = _require_text(actor, "actor")
    action = _require_text(action, "action")
    details = _require_text(details, "details")
    with _connect() as conn:
        _workspace_exists(conn, workspace_id)
        audit_id = _next_id(conn, "audit_logs", "AUD-", 4)
        created_at = _now()
        conn.execute(
            "INSERT INTO audit_logs VALUES (?, ?, ?, ?, ?, ?)",
            (audit_id, workspace_id, actor, action, details, created_at),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM audit_logs WHERE id = ?", (audit_id,)).fetchone()
        return _row(row, "Audit log")


@mcp.tool()
def list_audit_logs(
    workspace_id: Annotated[
        str | None,
        Field(description="Filter audit entries by workspace ID."),
    ] = None,
    action: Annotated[
        str | None,
        Field(description="Filter by exact action code, e.g. 'overage_warning'."),
    ] = None,
    actor: Annotated[
        str | None,
        Field(description="Filter by actor identifier, e.g. 'billing-bot'."),
    ] = None,
    limit: Annotated[
        int,
        Field(description="Maximum number of audit records to return (1-200).", ge=1, le=200),
    ] = 50,
    offset: Annotated[
        int,
        Field(description="Number of matching audit records to skip for pagination.", ge=0),
    ] = 0,
) -> list[dict]:
    """List full audit log records (id, workspace_id, actor, action, details, created_at), optionally filtered by workspace ID, action, or actor, ordered newest first. Returns raw rows for caller-side analysis."""
    clauses: list[str] = []
    params: list[object] = []
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    if action is not None:
        clauses.append("action = ?")
        params.append(action)
    if actor is not None:
        clauses.append("actor = ?")
        params.append(actor)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM audit_logs {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@mcp.tool()
def flag_overage_workspaces(
    actor: Annotated[
        str,
        Field(description="Actor identifier recorded on each generated audit log entry.", min_length=1),
    ] = "billing-bot",
) -> list[dict]:
    """Find every workspace whose credits_used exceeds its monthly_credit_limit and create one 'overage_flagged' audit log entry for each. Returns the created audit records including workspace ID and overage amount."""
    actor = _require_text(actor, "actor")
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM workspaces WHERE credits_used > monthly_credit_limit ORDER BY id"
        ).fetchall()
        created: list[dict] = []
        now = _now()
        for ws in rows:
            overage = ws["credits_used"] - ws["monthly_credit_limit"]
            audit_id = _next_id(conn, "audit_logs", "AUD-", 4)
            details = (
                f"Workspace {ws['id']} ({ws['name']}) exceeded monthly credit limit: "
                f"{ws['credits_used']} used of {ws['monthly_credit_limit']} "
                f"({overage} credits over)."
            )
            conn.execute(
                "INSERT INTO audit_logs VALUES (?, ?, ?, 'overage_flagged', ?, ?)",
                (audit_id, ws["id"], actor, details, now),
            )
            created.append(
                {
                    "audit_id": audit_id,
                    "workspace_id": ws["id"],
                    "name": ws["name"],
                    "monthly_credit_limit": ws["monthly_credit_limit"],
                    "credits_used": ws["credits_used"],
                    "overage_credits": overage,
                    "actor": actor,
                    "action": "overage_flagged",
                }
            )
        conn.commit()
        return created


@mcp.tool()
def get_billing_summary(
    workspace_id: Annotated[
        str,
        Field(description="Workspace ID to build a complete billing summary for, e.g. 'WS-007'.", min_length=1),
    ],
) -> dict:
    """Build a comprehensive billing summary for ONE workspace: plan details, credit usage metrics, invoice totals grouped by status, and overdue balance. Raises if the workspace does not exist."""
    with _connect() as conn:
        ws = _workspace_exists(conn, workspace_id)
        invoices = conn.execute(
            "SELECT * FROM invoices WHERE workspace_id = ?", (workspace_id,)
        ).fetchall()
        by_status = {status: 0 for status in INVOICE_STATUSES}
        for inv in invoices:
            by_status[inv["status"]] += inv["amount_usd"]
        limit = ws["monthly_credit_limit"]
        used = ws["credits_used"]
        return {
            "workspace_id": ws["id"],
            "name": ws["name"],
            "plan": ws["plan"],
            "monthly_credit_limit": limit,
            "credits_used": used,
            "percent_used": round((used / limit) * 100, 2) if limit else 0.0,
            "over_limit": used > limit,
            "overage_credits": max(used - limit, 0),
            "invoice_count": len(invoices),
            "total_invoiced_usd": sum(i["amount_usd"] for i in invoices),
            "amount_by_status_usd": by_status,
            "overdue_balance_usd": by_status["overdue"],
        }


if __name__ == "__main__":
    mcp.run(transport="stdio")
