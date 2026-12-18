# codemode-mcp

A drop-in **Code-Mode MCP Gateway** that turns any stdio MCP server's 40+ tool schemas into two tools: `search_tools` (BM25-ranked typed Python stubs) and `execute_code` (hardened Docker sandbox). In a controlled 20-task benchmark it cut median input tokens by **71.6%**, lowered estimated cost by **38.3%**, and raised pass rate from **60% to 95%**.

[![CI](https://github.com/naik-kaushik/codemode-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/naik-kaushik/codemode-mcp/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![License MIT](https://img.shields.io/badge/license-MIT-green)
![PyPI pending](https://img.shields.io/badge/PyPI-pending%20release-orange)

> Status: `v0.1.0` is packaged and verified from a clean install; PyPI publication is pending (see [Quickstart](#quickstart-drop-in-gateway-for-any-mcp-server) and [Release status](#release-status)).

## Benchmark Results

**Model:** `gemini-2.5-flash` (temperature `0`) · **Date:** 17 Dec 2026 · **Tasks:** 20 multi-step tasks × 2 modes = 40 runs · **Upstream tools:** 40

Reproduce with `make bench && make report` (requires `GEMINI_API_KEY` and Docker). Every number below is generated deterministically from [`results/raw.jsonl`](results/raw.jsonl) by [`bench/report.py`](bench/report.py), not hand-edited.

| Metric | Conventional | Code Mode | Delta % (Code vs Conv) |
| :--- | ---: | ---: | ---: |
| Task Pass Rate | 12/20 (60.0%) | 19/20 (95.0%) | +58.3% |
| Median Input Tokens | 30,344 | 8,604 | -71.6% |
| Total Input Tokens | 858,608 | 370,590 | -56.8% |
| Median Output Tokens | 411 | 1,094 | +166.3% |
| Total Output Tokens | 13,452 | 27,360 | +103.4% |
| Total Estimated Cost ($) | 0.2912 | 0.1796 | -38.3% |
| Avg LLM Round-Trips | 3.70 | 7.75 | +109.5% |
| Max LLM Round-Trips | 13 | 25 | +92.3% |
| Avg MCP Tool Calls | 9.80 | 13.25 | +35.2% |
| Median End-to-End Latency (s) | 7.86 | 11.64 | +48.1% |

### Breakdown by Task Tier

| Tier | Tasks | Conv Pass | Code Pass | Conv Median Total Tokens | Code Median Total Tokens | Token Delta % | Conv Median Latency (s) | Code Median Latency (s) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| filter_agg | 5 | 1/5 | 5/5 | 24,384 | 9,314 | -61.8% | 4.49 | 12.96 |
| chained_crud | 5 | 5/5 | 5/5 | 27,976 | 4,806 | -82.8% | 5.84 | 6.59 |
| batch_fanout | 5 | 4/5 | 5/5 | 53,396 | 13,911 | -73.9% | 8.41 | 11.32 |
| cross_domain_error | 5 | 2/5 | 4/5 | 40,621 | 35,152 | -13.5% | 9.09 | 20.33 |

### Failure Taxonomy

| Failure Category | Conventional | Code Mode | Total |
| :--- | ---: | ---: | ---: |
| max_turns | 0 | 1 | 1 |
| wrong_answer | 8 | 0 | 8 |
| sandbox_error | 0 | 0 | 0 |
| schema_error | 0 | 0 | 0 |
| **Total Failed** | **8** | **1** | **9** |

**Read this honestly:** Code Mode wins on context and accuracy, not raw speed. The model spends more round-trips searching, writing, and debugging scripts (7.75 vs 3.70 average), and Docker cold-start plus extra turns raised median latency from 7.86s to 11.64s. Conventional mode failed 8/20 tasks mostly by mis-aggregating large tool outputs; Code Mode failed 1/20 by hitting the 25-turn cap on T17.

## Demo

![Code-Mode gateway solving Tier-3 fan-out task T11 in 2 gateway turns](docs/demo.gif)

The deterministic demo runs a real Docker sandbox execution through the gateway on the Tier-3 fan-out task (`T11_overage_workspace_fanout`): 40 upstream tools indexed → `search_tools` → one `execute_code` script makes 15 MCP calls and passes the benchmark verifier. Run it yourself:

```bash
uv run python -m bench.demo
```

## Architecture

```mermaid
flowchart LR
    A[Agent / LLM<br/>only 2 tools] -->|search_tools| G[Code-Mode Gateway]
    A -->|execute_code| G
    G -->|BM25 typed stubs| A
    G -->|allowlisted JSON-RPC| S[Docker sandbox<br/>--network=none --read-only]
    subgraph D[python:3.12-slim container]
        S --> R[mcp_runtime.py<br/>user-supplied Python]
    end
    R -->|AF_UNIX socket<br/>/run/mcp.sock| B[Host BridgeServer]
    B -->|stdio MCP| U[Upstream MCP Server<br/>40 tools]
```

**Request flow:** the agent sees only `search_tools` and `execute_code`. `search_tools` compiles raw JSON Schema into compact typed Python stubs retrieved with BM25. `execute_code` launches a fresh ephemeral container; inside it, `mcp.<tool>(**kwargs)` calls cross a bind-mounted `AF_UNIX` socket to a host bridge that validates tool names and arguments before forwarding to the upstream MCP server over stdio. The agent never runs LLM code in the host Python process.

## Security & Isolation Model

Every `execute_code` call runs in a fresh ephemeral `python:3.12-slim` container with:

- `--network=none` — no internet or TCP egress; only the mounted Unix socket bridge is reachable.
- `--read-only` root filesystem plus a tiny `noexec,nosuid` tmpfs for `/tmp` only.
- `--cap-drop=ALL`, `--security-opt=no-new-privileges`, non-root user `65534:65534`.
- `--memory=128m`, `--memory-swap=128m`, `--cpus=0.5`, `--pids-limit=32` (fork-bomb protection).
- Allowlisted `AF_UNIX` JSON-RPC bridge (`/run/mcp.sock`) with tool allowlist, schema argument validation, and a per-run MCP call cap (default 100).
- 4KB combined stdout/stderr cap with explicit truncation marker.
- Wall-clock timeout (default 15s) kills the container; bridge temp workdirs and containers are cleaned up after every run.

The escape suite in [`tests/test_sandbox_escape.py`](tests/test_sandbox_escape.py) proves no internet/TCP, no host filesystem access, read-only writes fail, infinite loops are killed, output is truncated to 4KB, fork bombs are blocked, and unknown tools are rejected.

## Quickstart (Drop-In Gateway for Any MCP Server)

```bash
git clone https://github.com/naik-kaushik/codemode-mcp && cd codemode-mcp && uv sync
# Point the gateway at any stdio MCP server (GitHub, Postgres, Playwright, filesystem, ...):
uv run codemode-mcp --upstream npx -y @modelcontextprotocol/server-filesystem .
# Or run the bundled 40-tool CRM mock server:
uv run codemode-mcp --mock-db bench/mock.db --upstream uv run python bench/mock_mcp_server.py
# For stdio servers that need env vars (flags must come before --upstream):
uv run codemode-mcp --env API_KEY=... --env-file ./server.env --upstream npx -y some-mcp-server
```

The gateway speaks MCP over stdio and exposes exactly two tools: `search_tools(query, top_k)` and `execute_code(code)`. No upstream changes are required—any server you could launch from a command line works. To run the test suite and benchmark locally:

```bash
make lint        # ruff
make test        # 106 tests incl. Docker sandbox escape tests (no API keys needed)
make bench       # 20 tasks x 2 modes (needs GEMINI_API_KEY + Docker)
make report      # regenerate results/summary.md from results/raw.jsonl
```

### Interactive config wizard

`codemode-mcp wizard` (alias: `setup`) asks for an upstream MCP URL, whether authentication is needed, and any headers—then prints a paste-ready entry for your client's `mcpServers` config:

```bash
uv run codemode-mcp wizard
uv run codemode-mcp wizard --no-test   # skip the optional live connection test
```

It also accepts a stdio command instead of a URL, derives a `codemode-<server>` key, stores auth header values in the config's `env` block referenced via `--header-env` (secrets stay out of `args`), and optionally tests the upstream connection before printing the JSON.

## Benchmark Any MCP Server

The bundled 20-task CRM benchmark is just one suite. The generic runner measures
both modes against **any stdio or Streamable HTTP MCP server** using a portable
suite file:

```bash
# Remote HTTP server (LangGraph docs via gitmcp.io)
uv run python -m bench.run_generic \
  --suite bench/suites/langgraph_docs.json \
  --model gemini-2.5-flash \
  --out results/langgraph_generic.jsonl \
  --report results/langgraph_generic.md

# Bundled mock CRM through the generic runner (JSON verifiers)
uv run python -m bench.run_generic --suite bench/suites/mock_crm.json

# Any stdio server, overriding the suite upstream
uv run python -m bench.run_generic --suite my_suite.json \
  --upstream "npx -y @modelcontextprotocol/server-filesystem ."

# Any Streamable HTTP server with auth
export MY_TOKEN='...'
uv run python -m bench.run_generic --suite my_suite.json \
  --upstream-url 'https://api.example.com/mcp' --bearer-token-env MY_TOKEN

# Or via make
make bench-generic SUITE=bench/suites/langgraph_docs.json
```

### Suite file format

A suite is JSON (TOML and YAML also load) declaring the upstream, an optional
`setup` command run before each task (for fixture reset), and tasks:

```json
{
  "name": "my-server",
  "upstream": "npx -y my-mcp-server",
  "env": {"MY_FLAG": "1"},
  "setup": ["python", "-c", "from pathlib import Path; Path('state.db').unlink(missing_ok=True)"],
  "tasks": [
    {
      "id": "T01",
      "tier": "docs",
      "prompt": "Find the rate limit and return JSON {\"limit\": <int>}.",
      "verify": {"type": "json", "subset": {"limit": 100}},
      "max_turns": 12
    }
  ]
}
```

Keys: `upstream` (URL or shell-like command) or explicit `upstream_url` /
`upstream_command`; `headers` (supports `${ENV_VAR}` expansion); `env`;
`system_prompt` / `codemode_system_prompt`; `setup` + `setup_timeout`.

### Verifiers

| Type | Fields | Passes when |
| :--- | :--- | :--- |
| `contains` | `value` or `values`, `ignore_case` | Answer contains all required text |
| `regex` | `pattern`, `flags` (`i,m,s,x`) | Pattern matches the answer |
| `equals` | `value`, `strip` | Answer equals the string |
| `json` | `equals` or `subset` | Parsed JSON answer matches/subset |
| `tool_calls` | `any_of`, `all_of`, `none_of`, `min_calls`, `max_calls` | Upstream tool calls satisfy criteria (both modes record actual upstream calls) |
| `command` | `command`, `timeout`, `cwd`, `env` | Exit code 0; receives `{task_id, prompt, mode, final_answer, tool_calls, metadata}` JSON on stdin |
| `llm_judge` | `rubric`, optional `threshold` | Judge model returns pass (or score ≥ threshold) |
| `all_of` / `any_of` | `checks` (list of verifiers) | All / any sub-check passes |
| `not` | `check` | Sub-check fails |

Other flags: `--mode both|conventional|codemode`, `--provider`, `--tasks`,
`--resume`, `--judge-model`, `--env KEY=VALUE`, `--header "Name: Value"`,
`--exec-timeout`, `--max-tool-calls`, `--list-tasks`. Generic results use the
same JSONL schema as `results/raw.jsonl` plus `suite` / `upstream` fields.

## When NOT to Use Code Mode

- **1–3 simple tools:** if the whole schema fits in a few hundred tokens, direct tool calls avoid the container cold-start and script-writing overhead.
- **Weak non-coding models:** models that struggle to write or debug Python will do worse than with direct function calling—Code Mode adds a search → code → inspect loop.
- **Ultra-low-latency single lookups:** one fast read call is usually quicker directly; our median end-to-end latency was 11.64s in Code Mode vs 7.86s conventional, even though context, cost, and accuracy improved.

## Release Status

- **Packaging:** `uv build` produces `codemode_mcp-0.1.0` sdist + wheel; verified with a clean virtualenv install and `codemode-mcp --help`.
- **PyPI:** not published yet. The `codemode-mcp` distribution name on PyPI is currently owned by an unrelated project (`shivamkr09`), and no PyPI publishing token is configured in this workspace. The distribution name (or a Trusted Publishing workflow to a new name) must be decided before publishing. Until then, install from source with `uv sync` or run directly from the repository as shown above.

## Repository Layout

```text
src/codemode_mcp/    Gateway, BM25 schema index, AF_UNIX bridge, Docker sandbox, CLI, config wizard
bench/              40-tool mock MCP server, SQLite fixture, 20 tasks, dual-mode LangGraph runner, generic suites/runner, demo
tests/              106 tests: schema index, bridge/gateway, sandbox isolation, tasks, runner/report, generic benchmark, wizard, CLI env
docs/               Phase guides, tracker, demo.gif
results/            raw.jsonl (40 real runs) + generated summary.md
```

## License

MIT
