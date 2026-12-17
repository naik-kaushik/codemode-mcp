# Phase 2: Schema Index, Hardened Docker Sandbox & Gateway

**Goal:** Build the reusable `codemode_mcp` library that sits in front of **any** standard MCP server, exposes only `search_tools` and `execute_code`, and safely runs LLM-generated Python inside an isolated Docker container communicating over a Unix domain socket.

---

## Step 2.1 — Auto-Compile `tools/list` & BM25 Search (`src/codemode_mcp/schema_index.py`)
Do **not** hardcode the 40 mock tools inside the gateway. Your gateway must dynamically inspect any upstream MCP server:

1. Call `await session.list_tools()`.
2. For each `tool`, parse `tool.name`, `tool.description`, and `tool.inputSchema` (JSON Schema `properties`, `required`, types, enums, defaults) to generate a compact, readable **Python stub signature + 1–2 line docstring**, e.g.:
   ```python
   def list_deals(pipeline: str | None = None, stage: str | None = None, limit: int = 50) -> list[dict]:
       """List CRM deals filtered by pipeline or stage."""
   ```
3. Build a `BM25Okapi` index (from `rank-bm25`) over tokenized `name + description + parameter names`.
4. Implement `search(query: str, top_k: int = 6) -> list[ToolStub]`:
   - Always return compact Python stubs (not verbose raw JSON Schema!), keeping discovery responses tiny (~200–400 tokens instead of ~8,000 tokens for 40 schemas).
   - Also support `detail_level="brief" | "full"` or `get_tool_docs(names: list[str])` if needed, or return full typed stubs in `search_tools(query, top_k=6)`.

---

## Step 2.2 — Host-Side `AF_UNIX` JSON-RPC Bridge (`src/codemode_mcp/bridge.py`)
Inside the sandbox, `--network=none` disables all TCP/UDP/internet access. To let sandboxed Python code call upstream MCP tools safely:

1. Before launching the container, create a temporary directory (e.g., `tempfile.mkdtemp()`) containing a Unix domain socket `mcp.sock` managed by an `asyncio.start_unix_server(...)` listener on the host.
2. Define a strict newline-delimited JSON protocol over the socket:
   - **Request from sandbox:** `{"id": 1, "tool": "list_deals", "args": {"pipeline": "Enterprise"}}`
   - **Response from host:** `{"id": 1, "ok": true, "result": ...}` or `{"id": 1, "ok": false, "error": "..."}`
3. Enforce host-side guardrails on every bridge request:
   - **Allowlist check:** Reject any `tool` name not present in the upstream server's `tools/list`.
   - **Call-count cap:** Enforce e.g. `max_tool_calls = 100` per `execute_code` invocation to stop runaway `while True:` loops.
   - **Per-call timeout** and clean error forwarding (so LLM `try/except` blocks receive structured errors).

---

## Step 2.3 — Hardened Docker Sandbox (`src/codemode_mcp/sandbox.py`)
Build a minimal runner image (or use `python:3.12-slim` with a small injected helper `mcp_runtime.py` mounted read-only):

### Required Docker Security Flags
Run every `execute_code` call in a fresh ephemeral container with:
```bash
docker run --rm -i \
  --network=none \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --memory=128m \
  --memory-swap=128m \
  --cpus=0.5 \
  --pids-limit=32 \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --user 65534:65534 \
  -v /path/to/tmpdir/mcp.sock:/run/mcp.sock \
  -v /path/to/mcp_runtime.py:/app/mcp_runtime.py:ro \
  python:3.12-slim \
  python /app/mcp_runtime.py
```

### What `mcp_runtime.py` Inside the Container Does
1. Reads the LLM's Python code string from `stdin` (or a read-only mounted file).
2. Exposes a clean `mcp` helper object in global scope:
   - `mcp.call(tool_name: str, **kwargs) -> Any` (sends JSON over `/run/mcp.sock`, raises `RuntimeError` if `ok` is `false`).
   - Optionally attach convenience methods `mcp.<tool_name>(**kwargs)` dynamically so LLMs can write either `mcp.list_deals(stage="open")` or `mcp.call("list_deals", stage="open")`!
3. Captures `stdout`, `stderr`, and any uncaught exception traceback.
4. Host enforces:
   - **Wall-clock timeout** (e.g., `15s`) with `docker kill` fallback if exceeded.
   - **Output truncation** (e.g., cap `stdout + stderr` at `4,000` characters with an explicit `"...[truncated N chars]"` marker so accidental `print(huge_list)` never blows the LLM context window).

---

## Step 2.4 — Unified Gateway (`src/codemode_mcp/gateway.py`)
Wrap `schema_index.py` + `bridge.py` + `sandbox.py` into a `CodeModeGateway` class that:
1. Connects to any upstream MCP server command (e.g. `["uv", "run", "python", "bench/mock_mcp_server.py"]`).
2. Exposes **exactly 2 tools** (both as Python functions/LangGraph tools *and* optionally as a `FastMCP` proxy server for Claude Desktop / Cursor):
   - `search_tools(query: str, top_k: int = 6) -> str`
   - `execute_code(code: str) -> str` (returns JSON or formatted `exit_code`, `stdout`, `stderr`, `tool_calls_count`, `duration_ms`).

---

## Expected Output & Exit Criteria at End of Phase 2
Write `tests/test_sandbox_escape.py` and `tests/test_gateway.py` proving all of the following pass:
- [ ] **Schema discovery test:** `search_tools("credit quota")` returns billing tools as compact typed Python stubs (`< 500` tokens).
- [ ] **End-to-end execution test:** Calling `execute_code` with a multi-step script (looping over deals + writing notes) mutates the mock SQLite DB via the `AF_UNIX` bridge and returns printed summary output.
- [ ] **Network isolation test:** Running `urllib.request.urlopen("https://example.com")` or `socket.create_connection(("1.1.1.1", 80))` inside `execute_code` fails immediately.
- [ ] **Filesystem isolation test:** Attempting to read `/etc/shadow` or write outside `/tmp` fails (`PermissionError` / `Read-only file system`).
- [ ] **Resource & runaway protection tests:**
  - `while True: pass` is killed cleanly within timeout and returns a clean timeout error.
  - `print("x" * 50000)` is truncated to `<= 4KB`.
  - Calling `mcp.call("nonexistent_tool")` or > `max_tool_calls` is blocked by the host bridge.
- [ ] **Fork bomb / PID limit test:** Spawning excessive subprocesses fails due to `--pids-limit=32`.
