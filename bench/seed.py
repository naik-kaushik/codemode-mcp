"""Deterministic SQLite fixture for the enterprise mock MCP server.

The database has three domains (CRM, Issue Tracker, Billing/Audit) and is
designed so that unfiltered ``list_*`` tool calls return realistic multi-KB
payloads. Every value is derived from a fixed PRNG seed and a fixed base
timestamp, so repeated calls to :func:`reset_db` produce an identical
database.
"""

from __future__ import annotations

import json
import random
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

BASE_TIME = datetime(2026, 6, 1, 0, 0, 0, tzinfo=UTC)
RNG_SEED = 42

SCHEMA = """
CREATE TABLE workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    monthly_credit_limit INTEGER NOT NULL,
    credits_used INTEGER NOT NULL
);

CREATE TABLE leads (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    company TEXT NOT NULL,
    status TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE deals (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    lead_id TEXT NOT NULL REFERENCES leads(id),
    title TEXT NOT NULL,
    pipeline TEXT NOT NULL,
    stage TEXT NOT NULL,
    value_usd INTEGER NOT NULL,
    owner TEXT NOT NULL,
    last_activity_at TEXT NOT NULL
);

CREATE TABLE notes (
    id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE repos (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner_team TEXT NOT NULL
);

CREATE TABLE issues (
    id TEXT PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repos(id),
    title TEXT NOT NULL,
    reporter_email TEXT NOT NULL,
    status TEXT NOT NULL,
    priority TEXT NOT NULL,
    labels_json TEXT NOT NULL,
    assignee TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE issue_comments (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id),
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE pull_requests (
    id TEXT PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repos(id),
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    status TEXT NOT NULL,
    files_changed INTEGER NOT NULL,
    additions INTEGER NOT NULL,
    deletions INTEGER NOT NULL
);

CREATE TABLE invoices (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    amount_usd INTEGER NOT NULL,
    status TEXT NOT NULL,
    issued_at TEXT NOT NULL
);

CREATE TABLE audit_logs (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _ts_exact(days_ago: int, hour: int = 9, minute: int = 0) -> str:
    dt = BASE_TIME - timedelta(days=days_ago, hours=24 - hour, minutes=-minute)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


WORKSPACES: list[tuple[str, str, str, int, int]] = [
    ("WS-001", "Acme Robotics", "Enterprise", 200000, 120000),
    ("WS-002", "Northwind Labs", "Growth", 80000, 52000),
    ("WS-003", "Globex Finance", "Enterprise", 150000, 144750),
    ("WS-004", "Initech Cloud", "Starter", 20000, 18000),
    ("WS-005", "Umbrella Health", "Growth", 80000, 76400),
    ("WS-006", "Stark Logistics", "Enterprise", 200000, 90000),
    ("WS-007", "Wayne Analytics", "Enterprise", 120000, 126000),
    ("WS-008", "Pied Piper", "Starter", 20000, 8000),
    ("WS-009", "Hooli Systems", "Growth", 80000, 80400),
    ("WS-010", "Vandelay Imports", "Starter", 20000, 5000),
    ("WS-011", "Soylent Foods", "Growth", 80000, 73600),
    ("WS-012", "Cyberdyne AI", "Enterprise", 250000, 150000),
    ("WS-013", "Aperture Science", "Growth", 80000, 40000),
    ("WS-014", "Massive Dynamic", "Enterprise", 180000, 171000),
    ("WS-015", "Oscorp Energy", "Starter", 20000, 19000),
]

INVOICES: list[tuple[str, str, int, str, str]] = [
    ("INV-001", "WS-001", 12000, "paid", _ts_exact(75, 10, 0)),
    ("INV-002", "WS-001", 18000, "overdue", _ts_exact(62, 10, 0)),
    ("INV-003", "WS-002", 6000, "open", _ts_exact(20, 10, 0)),
    ("INV-004", "WS-003", 25000, "overdue", _ts_exact(70, 10, 0)),
    ("INV-005", "WS-003", 15000, "paid", _ts_exact(30, 10, 0)),
    ("INV-006", "WS-004", 3000, "overdue", _ts_exact(55, 10, 0)),
    ("INV-007", "WS-005", 22000, "overdue", _ts_exact(48, 10, 0)),
    ("INV-008", "WS-005", 9000, "open", _ts_exact(15, 10, 0)),
    ("INV-009", "WS-006", 40000, "paid", _ts_exact(80, 10, 0)),
    ("INV-010", "WS-007", 30000, "overdue", _ts_exact(66, 10, 0)),
    ("INV-011", "WS-008", 4000, "paid", _ts_exact(40, 10, 0)),
    ("INV-012", "WS-009", 17000, "overdue", _ts_exact(44, 10, 0)),
    ("INV-013", "WS-010", 5000, "overdue", _ts_exact(58, 10, 0)),
    ("INV-014", "WS-012", 45000, "open", _ts_exact(12, 10, 0)),
    ("INV-015", "WS-013", 12000, "paid", _ts_exact(50, 10, 0)),
    ("INV-016", "WS-014", 28000, "overdue", _ts_exact(42, 10, 0)),
    ("INV-017", "WS-015", 3500, "open", _ts_exact(10, 10, 0)),
    ("INV-018", "WS-002", 7500, "paid", _ts_exact(35, 10, 0)),
    ("INV-019", "WS-006", 15000, "overdue", _ts_exact(38, 10, 0)),
    ("INV-020", "WS-011", 11000, "paid", _ts_exact(60, 10, 0)),
]

REPOS: list[tuple[str, str, str]] = [
    ("RP-01", "payments-api", "Payments"),
    ("RP-02", "web-console", "Frontend"),
    ("RP-03", "mobile-app", "Mobile"),
    ("RP-04", "data-pipeline", "Data"),
    ("RP-05", "auth-service", "Platform"),
]

REPOS_BY_ID = {r[0]: r for r in REPOS}

OWNERS = ["Priya Shah", "Marcus Reed", "Elena Rossi", "Tom Becker", "Aisha Khan"]
ENGINEERS = ["Devon Lee", "Sasha Kim", "Omar Haddad", "Rina Patel"]
LEAD_STATUSES = ["new", "contacted", "qualified", "converted", "disqualified"]
PIPELINES = ["Enterprise Sales", "SMB Self-Serve", "Partner Channel"]
STAGES = ["prospecting", "qualification", "proposal", "negotiation", "closed_won", "closed_lost"]
PRIORITIES = ["low", "medium", "high", "urgent"]
ISSUE_STATUSES = ["open", "in_progress", "closed"]
PR_STATUSES = ["open", "merged", "closed"]
LABEL_POOL = [
    "bug",
    "enhancement",
    "security",
    "performance",
    "frontend",
    "backend",
    "billing",
    "auth",
    "data",
    "customer-reported",
    "ui",
]

FIRST_NAMES = [
    "Maya", "Liam", "Sofia", "Noah", "Emma", "Lucas", "Olivia", "Ethan", "Ava", "Mason",
    "Isabella", "Logan", "Mia", "Elijah", "Charlotte", "James", "Amelia", "Benjamin", "Harper",
    "Henry", "Evelyn", "Alexander", "Abigail", "Sebastian", "Emily", "Jack", "Elizabeth",
    "Owen", "Sofia", "Daniel", "Ella", "Matthew", "Scarlett", "Samuel", "Grace", "David",
    "Chloe", "Joseph", "Victoria", "Carter", "Aria", "Wyatt", "Lily", "John", "Zoe", "Luke",
    "Nora", "Julian", "Hannah", "Isaac", "Layla", "Grayson", "Stella", "Leo", "Aurora",
    "Gabriel", "Mila", "Anthony", "Claire", "Dylan",
]
LAST_NAMES = [
    "Patel", "Chen", "Alvarez", "Williams", "Schmidt", "Martin", "Johnson", "Brown", "Davis",
    "Wilson", "Garcia", "Miller", "Taylor", "Anderson", "Thomas", "Moore", "Jackson", "White",
    "Harris", "Clark", "Lewis", "Walker", "Hall", "Young", "King", "Wright", "Scott", "Green",
    "Baker", "Adams", "Nelson", "Carter", "Mitchell", "Perez", "Roberts", "Turner", "Phillips",
    "Campbell", "Parker", "Evans", "Edwards", "Collins", "Stewart", "Sanchez", "Morris",
    "Rogers", "Reed", "Cook", "Morgan", "Bell", "Murphy", "Bailey", "Rivera", "Cooper",
    "Richardson", "Cox", "Howard", "Ward", "Torres", "Peterson",
]
COMPANIES = [
    "Acme Robotics",
    "Northwind Labs",
    "Globex Finance",
    "Initech Cloud",
    "Umbrella Health",
    "Stark Logistics",
    "Wayne Analytics",
    "Pied Piper",
    "Hooli Systems",
    "Vandelay Imports",
    "Soylent Foods",
    "Cyberdyne AI",
    "Aperture Science",
    "Massive Dynamic",
    "Oscorp Energy",
]

ISSUE_TITLE_PARTS_A = [
    "Retry",
    "Timeout",
    "Validation",
    "Migration",
    "Cache",
    "Webhook",
    "Pagination",
    "Latency",
    "Encoding",
    "Permission",
    "Index",
    "Backfill",
    "Rollback",
    "Session",
    "Rate limit",
]
ISSUE_TITLE_PARTS_B = [
    "failure in production",
    "loses attributes",
    "regression on mobile",
    "errors under load",
    "breaks on retry",
    "returns stale data",
    "leaks memory",
    "drops unicode characters",
    "fails after deploy",
    "needs audit trail",
    "causes duplicate events",
    "delays notifications",
    "ignores timezone",
    "logs sensitive fields",
    "spikes at midnight",
]

PR_TITLE_PARTS_A = [
    "Add",
    "Fix",
    "Refactor",
    "Remove",
    "Optimize",
    "Harden",
    "Introduce",
    "Simplify",
]
PR_TITLE_PARTS_B = [
    "retry handling",
    "input validation",
    "query batching",
    "token caching",
    "audit logging",
    "error boundaries",
    "schema migrations",
    "rate limiting",
    "webhook dispatch",
    "pagination state",
]

COMMENT_BODIES = [
    "Reproduced on staging with the latest build.",
    "Linked to the incident review; adding more context soon.",
    "Needs a regression test before we ship a fix.",
    "Customer confirmed this blocks their month-end close.",
    "Discussed in triage; tentatively scheduling for next sprint.",
    "Root cause appears to be a race in the retry worker.",
    "Assigning to the platform on-call for further investigation.",
    "This looks related to the recent dependency upgrade.",
]


def _lead_rows(rng: random.Random) -> list[tuple]:
    rows: list[tuple] = [
        ("LD-001", "WS-001", "Maya Patel", "maya.patel@acme.example", "Acme Robotics",
         "qualified", "Priya Shah", _ts_exact(52, 9, 0)),
        ("LD-002", "WS-002", "Liam Chen", "liam.chen@northwind.example", "Northwind Labs",
         "new", "Tom Becker", _ts_exact(50, 10, 0)),
        ("LD-003", "WS-003", "Sofia Alvarez", "sofia.alvarez@globex.example", "Globex Finance",
         "qualified", "Elena Rossi", _ts_exact(47, 11, 0)),
        ("LD-004", "WS-004", "Noah Williams", "noah.williams@initech.example", "Initech Cloud",
         "converted", "Priya Shah", _ts_exact(44, 9, 30)),
        ("LD-005", "WS-005", "Emma Schmidt", "emma.schmidt@umbrella.example", "Umbrella Health",
         "qualified", "Aisha Khan", _ts_exact(42, 14, 0)),
        ("LD-006", "WS-006", "Lucas Martin", "lucas.martin@stark.example", "Stark Logistics",
         "qualified", "Marcus Reed", _ts_exact(40, 15, 0)),
        ("LD-007", "WS-007", "Olivia Johnson", "olivia.johnson@wayne.example", "Wayne Analytics",
         "contacted", "Marcus Reed", _ts_exact(37, 10, 0)),
        ("LD-008", "WS-008", "Ethan Brown", "ethan.brown@piedpiper.example", "Pied Piper",
         "disqualified", "Marcus Reed", _ts_exact(36, 10, 0)),
        ("LD-009", "WS-009", "Ava Davis", "ava.davis@hooli.example", "Hooli Systems",
         "qualified", "Priya Shah", _ts_exact(34, 12, 0)),
        ("LD-010", "WS-011", "Mason Wilson", "mason.wilson@soylent.example", "Soylent Foods",
         "qualified", "Elena Rossi", _ts_exact(31, 13, 0)),
    ]
    for i in range(11, 59):
        first = FIRST_NAMES[(i * 3 + 5) % len(FIRST_NAMES)]
        last = LAST_NAMES[(i * 7 + 11) % len(LAST_NAMES)]
        workspace = WORKSPACES[(i * 5 + 2) % len(WORKSPACES)]
        company = COMPANIES[(i * 4 + 1) % len(COMPANIES)]
        slug = company.lower().replace(" ", "")
        email = f"{first.lower()}.{last.lower()}@{slug}.example"
        status = rng.choices(LEAD_STATUSES, weights=[25, 25, 25, 10, 15], k=1)[0]
        owner = rng.choice(OWNERS)
        days_ago = rng.randint(5, 90)
        rows.append((
            f"LD-{i:03d}",
            workspace[0],
            f"{first} {last}",
            email,
            company,
            status,
            owner,
            _ts_exact(days_ago, rng.randint(8, 17), rng.choice([0, 15, 30, 45])),
        ))
    rows.extend([
        ("LD-059", "WS-002", "Jordan Lee", "jordan.lee@northwind.example", "Northwind Labs",
         "qualified", "Priya Shah", _ts_exact(32, 9, 0)),
        ("LD-060", "WS-002", "J. Lee", "jordan.lee@northwind.example", "Northwind Labs",
         "contacted", "Tom Becker", _ts_exact(30, 9, 0)),
    ])
    rows.sort(key=lambda r: r[0])
    return rows


def _deal_rows(rng: random.Random, leads: list[tuple]) -> list[tuple]:
    lead_ws = {row[0]: row[1] for row in leads}
    lead_company = {row[0]: row[4] for row in leads}
    explicit: list[tuple] = [
        ("DL-001", "WS-001", "LD-001", "Acme Robotics Platform License", "Enterprise Sales",
         "proposal", 48000, "Priya Shah", _ts_exact(22, 11, 0)),
        ("DL-002", "WS-004", "LD-004", "Initech Cloud Annual Renewal", "Enterprise Sales",
         "closed_won", 62000, "Priya Shah", _ts_exact(12, 15, 0)),
        ("DL-003", "WS-005", "LD-005", "Umbrella Health Team Plan", "SMB Self-Serve",
         "qualification", 1800, "Marcus Reed", _ts_exact(7, 9, 0)),
        ("DL-004", "WS-006", "LD-006", "Stark Logistics Fleet Analytics", "Enterprise Sales",
         "negotiation", 95000, "Marcus Reed", _ts_exact(42, 10, 0)),
        ("DL-005", "WS-007", "LD-007", "Wayne Analytics Partner Bundle", "Partner Channel",
         "proposal", 24000, "Marcus Reed", _ts_exact(31, 14, 0)),
        ("DL-006", "WS-008", "LD-008", "Pied Piper Starter Expansion", "Enterprise Sales",
         "closed_lost", 15000, "Marcus Reed", _ts_exact(57, 16, 0)),
        ("DL-007", "WS-009", "LD-009", "Hooli Systems Data Residency", "Partner Channel",
         "negotiation", 72000, "Priya Shah", _ts_exact(20, 10, 0)),
        ("DL-008", "WS-011", "LD-010", "Soylent Foods Enterprise Rollout", "Enterprise Sales",
         "closed_won", 130000, "Marcus Reed", _ts_exact(47, 12, 0)),
        ("DL-009", "WS-002", "LD-002", "Northwind Labs Starter Seats", "SMB Self-Serve",
         "prospecting", 3200, "Tom Becker", _ts_exact(4, 10, 0)),
        ("DL-010", "WS-003", "LD-003", "Globex Finance Compliance Module", "Enterprise Sales",
         "negotiation", 88000, "Elena Rossi", _ts_exact(10, 13, 0)),
        ("DL-059", "WS-002", "LD-059", "Northwind Labs Annual Upgrade", "Enterprise Sales",
         "qualification", 12000, "Priya Shah", _ts_exact(17, 11, 0)),
        ("DL-060", "WS-002", "LD-060", "Northwind Labs Add-on Pack", "SMB Self-Serve",
         "prospecting", 9000, "Tom Becker", _ts_exact(14, 11, 0)),
    ]
    rows = list(explicit)
    explicit_ids = {r[0] for r in rows}
    lead_ids = [row[0] for row in leads]
    generated_ids = [f"DL-{i:03d}" for i in range(1, 81)]
    for deal_id in generated_ids:
        if deal_id in explicit_ids:
            continue
        lead_id = rng.choice(lead_ids)
        workspace_id = lead_ws[lead_id]
        pipeline = rng.choices(PIPELINES, weights=[45, 25, 30], k=1)[0]
        stage = rng.choices(STAGES, weights=[18, 18, 18, 14, 18, 14], k=1)[0]
        value = rng.randrange(1000, 95001, 500)
        owner = rng.choice(OWNERS)
        days_ago = rng.randint(0, 75)
        title = f"{lead_company[lead_id]} {rng.choice(['Platform', 'Annual', 'Expansion', 'Pilot', 'Renewal'])} Deal"
        rows.append((
            deal_id,
            workspace_id,
            lead_id,
            title,
            pipeline,
            stage,
            value,
            owner,
            _ts_exact(days_ago, rng.randint(8, 17), rng.choice([0, 10, 20, 30, 40, 50])),
        ))
    rows.sort(key=lambda r: r[0])
    return rows


def _issue_rows(rng: random.Random, leads: list[tuple]) -> list[tuple]:
    explicit: list[tuple] = [
        ("ISS-001", "RP-01", "Checkout retries duplicate charges", "maya.patel@acme.example",
         "open", "urgent", ["bug", "billing"], None, _ts_exact(27, 9, 0)),
        ("ISS-002", "RP-01", "Webhook signature mismatch on retries", "liam.chen@northwind.example",
         "in_progress", "high", ["bug", "backend"], "Devon Lee", _ts_exact(24, 10, 0)),
        ("ISS-003", "RP-02", "Dashboard crashes on Safari 18", "sofia.alvarez@globex.example",
         "open", "high", ["bug", "frontend"], None, _ts_exact(52, 11, 0)),
        ("ISS-004", "RP-03", "SSO login loop on Android", "emma.schmidt@umbrella.example",
         "open", "high", ["bug", "auth"], "Sasha Kim", _ts_exact(42, 12, 0)),
        ("ISS-005", "RP-04", "Nightly ETL job times out", "lucas.martin@stark.example",
         "open", "medium", ["data", "performance"], None, _ts_exact(78, 13, 0)),
        ("ISS-006", "RP-05", "Token refresh fails after password rotation", "ava.davis@hooli.example",
         "open", "urgent", ["security", "auth"], None, _ts_exact(57, 14, 0)),
        ("ISS-007", "RP-05", "Rate limit headers missing", "noah.williams@initech.example",
         "open", "low", ["backend"], None, _ts_exact(61, 15, 0)),
        ("ISS-008", "RP-01", "Currency rounding error in invoices", "olivia.johnson@wayne.example",
         "open", "high", ["bug", "billing"], None, _ts_exact(12, 9, 30)),
        ("ISS-009", "RP-02", "Dark mode contrast issues", "ethan.brown@piedpiper.example",
         "closed", "low", ["ui"], "Sasha Kim", _ts_exact(110, 10, 0)),
        ("ISS-010", "RP-02", "Table pagination resets filters", "mason.wilson@soylent.example",
         "open", "medium", ["ui", "bug"], None, _ts_exact(17, 11, 15)),
        ("ISS-011", "RP-01", "Refund API returns 500", "ava.davis@hooli.example",
         "closed", "high", ["bug", "billing"], "Devon Lee", _ts_exact(73, 12, 0)),
        ("ISS-012", "RP-04", "Schema drift in events table", "emma.schmidt@umbrella.example",
         "open", "high", ["data"], "Devon Lee", _ts_exact(7, 13, 0)),
        ("ISS-013", "RP-05", "Audit logs missing user agent", "liam.chen@northwind.example",
         "open", "high", ["security"], None, _ts_exact(34, 14, 0)),
        ("ISS-014", "RP-02", "Export CSV omits Unicode", "ava.davis@hooli.example",
         "open", "urgent", ["bug", "frontend"], None, _ts_exact(33, 15, 0)),
        ("ISS-015", "RP-03", "Push notifications delayed", "mason.wilson@soylent.example",
         "in_progress", "medium", ["backend"], "Sasha Kim", _ts_exact(22, 16, 0)),
    ]
    rows = list(explicit)
    emails = [row[3] for row in leads]
    repos = [r[0] for r in REPOS]
    for i in range(16, 61):
        repo_id = rng.choice(repos)
        a = ISSUE_TITLE_PARTS_A[(i * 5 + 1) % len(ISSUE_TITLE_PARTS_A)]
        b = ISSUE_TITLE_PARTS_B[(i * 7 + 3) % len(ISSUE_TITLE_PARTS_B)]
        title = f"{a} {b}"
        status = rng.choices(ISSUE_STATUSES, weights=[45, 20, 35], k=1)[0]
        priority = rng.choices(PRIORITIES, weights=[25, 35, 25, 15], k=1)[0]
        labels = sorted(rng.sample(LABEL_POOL, k=rng.randint(1, 3)))
        assignee = rng.choice([None, None, "Devon Lee", "Sasha Kim", "Omar Haddad", "Rina Patel"])
        days_ago = rng.randint(2, 100)
        rows.append((
            f"ISS-{i:03d}",
            repo_id,
            f"{title} ({i})",
            rng.choice(emails),
            status,
            priority,
            labels,
            assignee,
            _ts_exact(days_ago, rng.randint(8, 17), rng.choice([0, 20, 40])),
        ))
    rows.sort(key=lambda r: r[0])
    # Labels are stored as JSON text in SQLite.
    return [(*r[:6], json.dumps(r[6]), *r[7:]) for r in rows]


def _comment_rows(rng: random.Random) -> list[tuple]:
    rows: list[tuple] = []
    counter = 1
    for issue_num in range(1, 61):
        issue_id = f"ISS-{issue_num:03d}"
        if issue_num > 15 and not rng.random() < 0.55:
            continue
        comment_count = 2 if issue_num in (1, 2, 10) else rng.randint(1, 2)
        for c in range(comment_count):
            author = rng.choice(ENGINEERS + ["support-bot"])
            body = COMMENT_BODIES[(counter * 3 + c) % len(COMMENT_BODIES)]
            rows.append((
                f"CMT-{counter:04d}",
                issue_id,
                author,
                body,
                _ts_exact(rng.randint(1, 30) + c, rng.randint(8, 17), rng.choice([0, 30])),
            ))
            counter += 1
    return rows


def _pr_rows(rng: random.Random) -> list[tuple]:
    explicit: list[tuple] = [
        ("PR-001", "RP-01", "Add idempotency keys to payment intents", "Devon Lee", "merged", 14, 820, 120),
        ("PR-002", "RP-02", "Rewrite data grid virtualization", "Sasha Kim", "merged", 38, 1250, 640),
        ("PR-003", "RP-03", "Remove legacy push provider", "Omar Haddad", "merged", 22, 180, 720),
        ("PR-004", "RP-04", "Replace Spark job with DuckDB pipeline", "Rina Patel", "merged", 31, 990, 880),
        ("PR-005", "RP-05", "Simplify session revocation logic", "Devon Lee", "merged", 9, 210, 95),
        ("PR-006", "RP-01", "Fix refund rounding", "Rina Patel", "open", 4, 90, 30),
        ("PR-007", "RP-02", "Upgrade React to 19", "Sasha Kim", "open", 52, 2100, 1800),
        ("PR-008", "RP-03", "Offline sync retries", "Omar Haddad", "closed", 17, 430, 260),
        ("PR-009", "RP-04", "Add schema registry checks", "Rina Patel", "merged", 11, 320, 210),
        ("PR-010", "RP-05", "Rotate signing keys", "Devon Lee", "merged", 6, 150, 60),
    ]
    rows = list(explicit)
    repos = [r[0] for r in REPOS]
    for i in range(11, 26):
        repo_id = rng.choice(repos)
        a = PR_TITLE_PARTS_A[(i * 3 + 1) % len(PR_TITLE_PARTS_A)]
        b = PR_TITLE_PARTS_B[(i * 5 + 2) % len(PR_TITLE_PARTS_B)]
        status = rng.choices(PR_STATUSES, weights=[25, 55, 20], k=1)[0]
        files = rng.randint(1, 45)
        additions = rng.randint(40, 1800)
        deletions = rng.randint(15, 950)
        rows.append((
            f"PR-{i:03d}",
            repo_id,
            f"{a} {b} ({i})",
            rng.choice(ENGINEERS),
            status,
            files,
            additions,
            deletions,
        ))
    rows.sort(key=lambda r: r[0])
    return rows


def reset_db(db_path: Path) -> None:
    """Create a brand-new deterministic fixture database at ``db_path``."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            candidate.unlink()

    rng = random.Random(RNG_SEED)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)

        conn.executemany("INSERT INTO workspaces VALUES (?, ?, ?, ?, ?)", WORKSPACES)
        conn.executemany(
            "INSERT INTO repos VALUES (?, ?, ?)",
            REPOS,
        )

        leads = _lead_rows(rng)
        conn.executemany("INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?, ?, ?)", leads)

        deals = _deal_rows(rng, leads)
        conn.executemany("INSERT INTO deals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", deals)

        notes = [
            ("NOTE-001", "lead", "LD-060", "Tom Becker", "Imported from legacy CRM export.",
             _ts_exact(30, 9, 30)),
            ("NOTE-002", "deal", "DL-002", "Priya Shah", "Contract signed; onboarding scheduled.",
             _ts_exact(12, 16, 0)),
            ("NOTE-003", "lead", "LD-001", "Priya Shah",
             "Discovery call completed; interested in enterprise tier.", _ts_exact(50, 10, 0)),
            ("NOTE-004", "deal", "DL-004", "Marcus Reed",
             "Security review requested by procurement.", _ts_exact(40, 11, 0)),
            ("NOTE-005", "workspace", "WS-005", "Aisha Khan",
             "Check credit consumption before renewal.", _ts_exact(15, 12, 0)),
        ]
        conn.executemany("INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?)", notes)

        issues = _issue_rows(rng, leads)
        conn.executemany(
            "INSERT INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            issues,
        )

        comments = _comment_rows(rng)
        conn.executemany(
            "INSERT INTO issue_comments VALUES (?, ?, ?, ?, ?)",
            comments,
        )

        prs = _pr_rows(rng)
        conn.executemany(
            "INSERT INTO pull_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            prs,
        )

        conn.executemany("INSERT INTO invoices VALUES (?, ?, ?, ?, ?)", INVOICES)

        audit_logs = [
            ("AUD-0001", "WS-001", "system", "workspace_created", "Workspace provisioned", _ts_exact(120, 9, 0)),
            ("AUD-0002", "WS-003", "system", "invoice_issued", "Invoice INV-004 issued", _ts_exact(70, 10, 5)),
            ("AUD-0003", "WS-005", "billing-bot", "credits_reset", "Monthly credit counter reset", _ts_exact(30, 0, 0)),
            ("AUD-0004", "WS-007", "billing-bot", "credits_reset", "Monthly credit counter reset", _ts_exact(30, 0, 5)),
            ("AUD-0005", "WS-009", "system", "invoice_issued", "Invoice INV-012 issued", _ts_exact(44, 10, 10)),
            ("AUD-0006", "WS-012", "system", "workspace_created", "Workspace provisioned", _ts_exact(100, 9, 30)),
            ("AUD-0007", "WS-014", "system", "invoice_issued", "Invoice INV-016 issued", _ts_exact(42, 10, 15)),
            ("AUD-0008", "WS-002", "system", "invoice_issued", "Invoice INV-003 issued", _ts_exact(20, 10, 20)),
        ]
        conn.executemany("INSERT INTO audit_logs VALUES (?, ?, ?, ?, ?, ?)", audit_logs)

        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


def snapshot_db(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Return all rows for every fixture table, ordered deterministically."""
    tables = [
        "workspaces",
        "leads",
        "deals",
        "notes",
        "repos",
        "issues",
        "issue_comments",
        "pull_requests",
        "invoices",
        "audit_logs",
    ]
    result: dict[str, list[tuple]] = {}
    for table in tables:
        result[table] = conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
    return result
