# Phase 1: Repo Setup, 40-Tool Mock MCP Server & 20 Tasks

**Goal:** Build a deterministic, realistic 40-tool MCP server backed by SQLite, plus 20 multi-step benchmark tasks with ground-truth database assertions. Nothing in Phase 1 touches an LLM yet—everything is fast, offline, and 100% deterministic.

---

## Step 1.1 — Initialize Repository & Tooling
Create a separate directory outside your `resume` repo:

```bash
cd ~/Documents/codemode-mcp
git init -b main
uv init --package --python 3.12
uv add mcp langgraph langchain-openai langchain-anthropic rank-bm25 pydantic
uv add --dev pytest pytest-asyncio ruff
```

Add a `Makefile` with targets you will use throughout all 4 phases:
- `make lint` → `uv run ruff check .`
- `make test` → `uv run pytest -q`
- `make bench` → (wired in Phase 3)
- `make report` → (wired in Phase 3)

---

## Step 1.2 — Deterministic SQLite Seed (`bench/seed.py`)
Design a clean SQLite schema covering **3 enterprise domains** so tool count and payload sizes feel like real production MCP servers:

1. **CRM Tables:**
   - `workspaces` (`id`, `name`, `plan`, `monthly_credit_limit`, `credits_used`)
   - `leads` (`id`, `workspace_id`, `name`, `email`, `company`, `status`, `owner`, `created_at`)
   - `deals` (`id`, `workspace_id`, `lead_id`, `title`, `pipeline`, `stage`, `value_usd`, `owner`, `last_activity_at`)
   - `notes` (`id`, `entity_type`, `entity_id`, `author`, `body`, `created_at`)
2. **Engineering / Issue Tracker Tables:**
   - `repos` (`id`, `name`, `owner_team`)
   - `issues` (`id`, `repo_id`, `title`, `reporter_email`, `status`, `priority`, `labels_json`, `assignee`, `created_at`)
   - `issue_comments` (`id`, `issue_id`, `author`, `body`, `created_at`)
   - `pull_requests` (`id`, `repo_id`, `title`, `author`, `status`, `files_changed`, `additions`, `deletions`)
3. **Billing & Audit Tables:**
   - `invoices` (`id`, `workspace_id`, `amount_usd`, `status`, `issued_at`)
   - `audit_logs` (`id`, `workspace_id`, `actor`, `action`, `details`, `created_at`)

### Crucial Requirements
- Write `reset_db(db_path: Path) -> None` using a fixed PRNG seed (`random.Random(42)`) and fixed base timestamp (`2026-06-01T00:00:00Z`)—never `datetime.now()` or unseeded `uuid4()`.
- Seed enough rows (e.g., **60 leads, 80 deals, 60 issues, 25 PRs, 15 workspaces**) so unfiltered `list_*` calls return realistic multi-KB JSON payloads (this is what exposes Conventional MCP's context bloat).

---

## Step 1.3 — Build the 40-Tool `FastMCP` Server (`bench/mock_mcp_server.py`)
Use `mcp.server.fastmcp.FastMCP("enterprise-mock")` reading `MOCK_DB_PATH` from an environment variable and serving over `stdio`.

Implement **~40 focused tools** with clear docstrings, typed Pydantic/Python parameters, and realistic `Field(description=...)` metadata (which mirrors real MCP schema token weight):
- **CRM (15 tools):** `list_leads`, `get_lead`, `search_leads`, `create_lead`, `update_lead_status`, `list_deals`, `get_deal`, `create_deal`, `update_deal_stage`, `assign_deal_owner`, `list_pipelines`, `add_note`, `list_notes`, `merge_duplicate_leads`, `get_owner_summary`
- **Issues / GitHub-like (15 tools):** `list_repos`, `list_issues`, `get_issue`, `create_issue`, `update_issue`, `add_issue_comment`, `list_issue_comments`, `add_issue_label`, `assign_issue`, `list_prs`, `get_pr`, `get_pr_stats`, `close_stale_issues`, `search_issues_by_email`, `get_repo_health`
- **Billing & Audit (10 tools):** `list_workspaces`, `get_workspace`, `get_credit_usage`, `adjust_workspace_credits`, `list_invoices`, `get_overdue_invoices`, `create_audit_log`, `list_audit_logs`, `flag_overage_workspaces`, `get_billing_summary`

> **Tip:** Make sure `list_*` tools return full records (not pre-aggregated answers) so filtering/joining truly happens at the agent layer, while also providing proper `get_*` and write tools.

---

## Step 1.4 — Define 20 Multi-Step Tasks & Ground-Truth Verifiers (`bench/tasks.py`)
Define a `BenchmarkTask` dataclass:
```python
@dataclass(frozen=True)
class BenchmarkTask:
    id: str                  # e.g. "T01_stale_deals"
    tier: Literal["filter_agg", "chained_crud", "batch_fanout", "cross_domain_error"]
    prompt: str              # User instruction given identically to both agents
    verify: Callable[[sqlite3.Connection, str], tuple[bool, str]]
```

Write **5 tasks in each of the 4 tiers (20 total)**:
1. **Tier 1 — Filter & Aggregate (`T01`–`T05`):**
   - Multi-pipeline deal filtering (> \$5,000, stale > 14 days), top-N owner revenue ranking, PR churn aggregation, overdue invoice totals, label distribution counts.
   - `verify` checks exact numeric/list values in `final_answer` (parse structured JSON or exact numbers/IDs).
2. **Tier 2 — Chained CRUD (`T06`–`T10`):**
   - Look up lead by email → find their open high-priority issue → add CRM note referencing the issue ID → advance deal stage.
   - `verify` queries SQLite rows directly to assert exact mutations happened.
3. **Tier 3 — Batch Fan-Out (`T11`–`T15`):**
   - Find all workspaces > 90% credit usage → create audit log + high-priority renewal note for *each* matching workspace; bulk-relabel stale issues; reassign all open deals from an outgoing rep.
   - `verify` checks that *every* qualifying row (and *zero* non-qualifying rows) was updated.
4. **Tier 4 — Cross-Domain Join & Error Recovery (`T16`–`T20`):**
   - Join CRM deals + Billing invoices + Issue tracker status, including 2 tasks where an ID is missing or an invalid stage transition returns a structured MCP tool error that the agent must catch and handle gracefully instead of crashing.

---

## Expected Output & Exit Criteria at End of Phase 1
Before moving to Phase 2, **all** of these must pass:
- [x] Connecting to `bench/mock_mcp_server.py` via `mcp.ClientSession` over `stdio` returns `>= 40` tools on `tools/list`.
- [x] `tests/test_mock_server.py` spins up `mock_mcp_server.py`, tests read/write tool calls, and verifies `reset_db()` restores identical initial state.
- [x] A **reference solution test** in `tests/test_tasks_verifiers.py` verifies:
  1. Every `verify()` returns `False` on an untouched seeded DB.
  2. Every `verify()` returns `True` when the reference solution sequence executes against the mock server.
- [x] `uv run ruff check .` and `uv run pytest` both exit `0`.
