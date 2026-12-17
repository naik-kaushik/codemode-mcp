# Phase 4: Packaging, GitHub Polish, PyPI & Resume Integration

**Goal:** Package `codemode-mcp` so a recruiter, CTO, or staff engineer opening your GitHub repo immediately sees senior-level execution within 30 seconds—and update `resume_ai.tex` with real, verified metrics.

---

## Step 4.1 — GitHub Actions CI (`.github/workflows/ci.yml`)
Create a CI workflow running on every push and PR to `main`:
1. Checkout repo + `astral-sh/setup-uv@v5`.
2. Pull `python:3.12-slim` (Docker is pre-installed on `ubuntu-latest`).
3. Run `uv run ruff check .`.
4. Run `uv run pytest` (including `tests/test_sandbox_escape.py` and `tests/test_mock_server.py`—zero LLM API keys required!).

---

## Step 4.2 — Top-1% `README.md` Structure
Structure `README.md` in this exact order so the highest-signal proof appears above the fold:
1. **Title + 2-Line Hook + Badges** (CI passing, Python 3.12+, PyPI version, MIT License).
2. **Benchmark Results Table (Right at the Top):** Paste the generated table from `results/summary.md`, plus the model used, date, and `make bench` command to reproduce.
3. **45-Second Terminal GIF (`docs/demo.gif`):** Record with `vhs` (`brew install vhs`) or `asciinema` showing side-by-side execution of a Tier-3 fan-out task (Conventional taking ~10 turns vs. Code Mode finishing in 2 turns).
4. **Architecture Diagram (Mermaid):** Visualizes `Agent -> Gateway (search_tools / execute_code) -> Docker (--network=none, AF_UNIX) -> Upstream MCP`.
5. **Security & Isolation Model:** Briefly list every constraint (`--network=none`, `--read-only`, `--cap-drop=ALL`, `--pids-limit=32`, allowlisted `AF_UNIX` bridge, 4KB output cap, wall-clock kill).
6. **Quickstart (Drop-In Gateway for Any MCP Server):** Show in 5 lines how someone can point `codemode-mcp` at *any* existing MCP server (e.g., GitHub/Postgres/Playwright MCP).
7. **When NOT to Use Code Mode:** A short, honest 3-bullet engineering note (e.g., 1–3 simple tools, non-coding weak models, ultra-low-latency single lookups where container cold-start outweighs schema cost). Senior reviewers love balanced tradeoff thinking!

---

## Step 4.3 — Publish to PyPI (`v0.1.0`)
Ensure `pyproject.toml` has clean metadata (`name`, `version = "0.1.0"`, `readme = "README.md"`, `license = "MIT"`, `requires-python = ">=3.12"`, CLI entry point `codemode-mcp = "codemode_mcp.cli:main"`), then:
```bash
uv build
uv publish
```
Verify `uvx codemode-mcp --help` or `pip install codemode-mcp` works in a clean virtualenv.

---

## Step 4.4 — Update `resume_ai.tex`
Once you have your real numbers from `results/summary.md`, replace `xPense-CLI` in `/Users/admin/Documents/x-hunt/resume/resume_ai.tex` under **Personal Projects & Open Source** with `codemode-mcp`:

```latex
\resumeProjectHeading
  {\textbf{codemode-mcp} -- Code-Mode MCP Gateway \& Benchmark}{\href{https://github.com/naik-kaushik/codemode-mcp}{github.com/naik-kaushik/codemode-mcp}}
  \resumeItemListStart
    \item Built a drop-in \textbf{Python} gateway compiling MCP schemas into typed stubs with \textbf{BM25} discovery and an isolated \textbf{Docker} (\texttt{--network=none}, \texttt{AF\_UNIX} RPC) execution sandbox, published on \textbf{PyPI}.
    \item Benchmarked \textbf{40 MCP tools across 20 multi-step LangGraph tasks}, cutting input tokens by \textbf{<X>\%} and LLM round-trips by \textbf{<Y>\%} while preserving \textbf{<Z>\%} task accuracy.
  \resumeItemListEnd
```

*(Also add `PyPI` / `Docker` to `Technical Skills` if space permits, and verify your GitHub Action compiles `resume_ai.pdf` cleanly onto 1 single page.)*

---

## Expected Output & Exit Criteria at End of Phase 4
- [ ] GitHub Actions CI passes (`ruff` + all mock/sandbox/escape tests) on `main`.
- [ ] `README.md` displays real benchmark tables, Mermaid architecture diagram, security model, and `docs/demo.gif`.
- [ ] Package is live on PyPI and installable via `pip install codemode-mcp`.
- [ ] `resume_ai.tex` is updated with your real measured `<X>%`, `<Y>%`, `<Z>%` metrics and compiles to 1 page via your Resume GitHub Action.
