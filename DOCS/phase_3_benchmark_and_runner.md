# Phase 3: Dual-Mode LangGraph Runner & Benchmark Report

**Goal:** Run all 20 deterministic tasks in both **Conventional Mode** and **Code Mode** using **LangGraph**, collect exact token/latency/round-trip telemetry, and auto-generate reproducible Markdown comparison tables.

---

## Step 3.1 — Fair Comparison Rules (Read Before Coding)
To ensure nobody can poke holes in your benchmark:
1. **Same model & temperature:** Use `temperature=0` on the exact same model snapshot for both modes (bonus: run on **2 models**, e.g. one frontier model + one small/fast model, to surface capability tradeoffs).
2. **Fresh DB per run:** Call `reset_db()` before *every* `(task_id, mode)` run so writes from one task never leak into the next.
3. **Turn budget cap:** Set an explicit recursion/turn limit (e.g., `max_turns=25` for Conventional, `max_turns=12` for Code Mode—or `25` for both, logging actual turns taken).
4. **No prompt favoritism:** Keep system prompts concise and neutral:
   - Conventional: *"You are an enterprise assistant. Use the provided tools to complete the user's request accurately."*
   - Code Mode: *"You are an enterprise assistant. Use `search_tools` to discover relevant API stubs and `execute_code` to run Python scripts calling `mcp.<tool>(...)`. Print only the concise summary you need."*

---

## Step 3.2 — Build the Dual-Mode LangGraph Runner (`bench/runner.py`)
Implement two clean LangGraph `StateGraph` agent loops (model node ↔ tool node) sharing one `RunResult` schema:

```python
class RunResult(BaseModel):
    task_id: str
    tier: str
    mode: Literal["conventional", "codemode"]
    model: str
    passed: bool
    verify_detail: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    llm_round_trips: int
    tool_invocations: int        # MCP tool calls executed
    total_latency_ms: float
    llm_latency_ms: float
    tool_or_sandbox_ms: float
    failure_reason: str | None   # None | "max_turns" | "wrong_answer" | "sandbox_error" | "schema_error"
```

### Telemetry Accuracy Checklist
- Extract `input_tokens` and `output_tokens` directly from the LLM provider's response `usage_metadata` summed across every turn in the LangGraph run (don't estimate with `len(text) / 4`).
- Time each LLM API call separately from tool/Docker sandbox execution time so `llm_latency_ms` vs. `tool_or_sandbox_ms` is transparent.
- Append each `RunResult` immediately as a JSON line to `results/raw.jsonl` (so if an API rate limit interrupts turn 31/40, you can `--resume` without re-paying for completed runs!).

---

## Step 3.3 — Execute Full Suite & Inspect Failure Modes
Run the CLI:
```bash
uv run python -m bench.runner --mode both --model <your-model> --out results/raw.jsonl
```

Inspect every failing task in `results/raw.jsonl`—do **not** silently delete failed tasks! Understanding *why* one mode failed (e.g., Conventional hit context bloat / max turns on Tier 3 fan-out, or Code Mode wrote a bad kwarg because a stub lacked a nested schema hint) makes your README analysis genuinely insightful. If a stub formatting bug in `schema_index.py` caused unnecessary failures, fix `schema_index.py` cleanly and re-run the suite.

---

## Step 3.4 — Report Generator (`bench/report.py`)
Read `results/raw.jsonl` and generate `results/summary.md` containing:
1. **Overall Summary Table** (`Conventional` vs. `Code Mode` + `Delta %`):
   - Task Pass Rate (`X/20`)
   - Median & Total Input Tokens
   - Median & Total Output Tokens
   - Total Estimated Cost (`$`)
   - Avg & Max LLM Round-Trips
   - Median End-to-End Latency (`s`)
2. **Breakdown by Task Tier** (`filter_agg`, `chained_crud`, `batch_fanout`, `cross_domain_error`) — this reveals *where* Code Mode wins biggest (batch loops & payload filtering) vs. *where* Conventional holds its own (simple 1–2 call lookups).
3. **Failure Taxonomy Table** summarizing failure counts by category.
4. Wire `make bench` and `make report` in `Makefile`.

---

## Expected Output & Exit Criteria at End of Phase 3
- [ ] `results/raw.jsonl` contains all 40 runs (`20 tasks x 2 modes`) with complete token, latency, round-trip, and DB verification fields.
- [ ] `uv run python -m bench.report` deterministically builds `results/summary.md` from `results/raw.jsonl`.
- [ ] No hardcoded or manually edited numbers exist in `results/summary.md`—everything is script-generated.
- [ ] You can explain every failure and every anomaly (e.g., sandbox cold-start overhead vs. LLM round-trip savings) from the logged traces.
