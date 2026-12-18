"""Dual-mode benchmark runner for *any* MCP server.

Supply a generic suite file (JSON/TOML/YAML) describing tasks and verifiers,
plus either a stdio command or a Streamable HTTP URL for the upstream MCP
server. Both modes are measured exactly like the bundled CRM benchmark:

* ``conventional`` — the model sees every upstream MCP tool and calls them
  directly.
* ``codemode`` — the model sees only ``search_tools`` and ``execute_code``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from bench.generic import (
    SuiteSpec,
    TaskSpec,
    VerificationContext,
    load_suite,
    run_setup_command,
    verify_task,
)
from bench.report import MODE_LABELS, MODE_ORDER, _mean, _mode_stats, _overall_table
from bench.runner import (
    CODE_MODE_TOOL_SPECS,
    CODEMODE_SYSTEM_PROMPT,
    CONVENTIONAL_SYSTEM_PROMPT,
    RunResult,
    _append_result,
    _mcp_tool_specs,
    _run_agent_graph,
    _tool_content,
    build_chat_model,
    estimate_cost_usd,
)
from codemode_mcp.bridge import parse_tool_result
from codemode_mcp.gateway import CodeModeGateway

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_header(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in os.environ:
            raise ValueError(f"Header references unset environment variable {name!r}")
        return os.environ[name]

    return _ENV_VAR_RE.sub(replace, value)


def _parse_env_pairs(pairs: list[str] | None, flag: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for raw in pairs or []:
        if "=" not in raw:
            raise ValueError(f"Invalid {flag} {raw!r}; expected KEY=VALUE")
        key, value = raw.split("=", 1)
        if not key:
            raise ValueError(f"Invalid {flag} {raw!r}; key is empty")
        env[key] = value
    return env


def _parse_headers(pairs: list[str] | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw in pairs or []:
        if ":" not in raw:
            raise ValueError(f"Invalid --header {raw!r}; expected 'Name: Value'")
        name, value = raw.split(":", 1)
        headers[name.strip()] = value.strip()
    return headers


def _resolve_upstream(
    args: argparse.Namespace, suite: SuiteSpec
) -> tuple[str | None, list[str] | None]:
    if args.upstream_url and args.upstream:
        raise ValueError("Pass only one of --upstream-url or --upstream")
    suite_url, suite_command = suite.resolve_upstream()
    if args.upstream_url:
        return args.upstream_url, None
    if args.upstream:
        return None, shlex.split(args.upstream)
    url, command = suite_url, suite_command
    if url and command:
        raise ValueError("Suite provides both an upstream URL and command")
    if not url and not command:
        raise ValueError(
            "No upstream configured; pass --upstream/--upstream-url or set it in the suite"
        )
    return url, command


def _resolve_headers(
    args: argparse.Namespace, suite: SuiteSpec
) -> dict[str, str]:
    headers = {name: _expand_env_header(value) for name, value in suite.headers.items()}
    headers.update(_parse_headers(args.header))
    if args.bearer_token_env:
        token = os.environ.get(args.bearer_token_env)
        if not token:
            raise RuntimeError(f"Environment variable {args.bearer_token_env} is not set")
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _suite_env(args: argparse.Namespace, suite: SuiteSpec) -> dict[str, str]:
    env = dict(suite.env)
    env.update(_parse_env_pairs(args.env, "--env"))
    return env


def _uses_llm_judge(spec: dict[str, Any]) -> bool:
    kind = spec.get("type")
    if kind == "llm_judge":
        return True
    if kind in {"all_of", "any_of"}:
        return any(_uses_llm_judge(check) for check in spec.get("checks", []))
    if kind == "not":
        return _uses_llm_judge(spec.get("check", {}))
    return False


@asynccontextmanager
async def _open_conventional(
    url: str | None,
    command: list[str] | None,
    *,
    headers: dict[str, str],
    env: dict[str, str],
):
    stack = AsyncExitStack()
    try:
        if url is not None:
            transport = streamablehttp_client(url, headers=headers or None, timeout=30)
            read_stream, write_stream, _ = await stack.enter_async_context(transport)
        else:
            assert command is not None
            params = StdioServerParameters(
                command=command[0],
                args=command[1:],
                env={**os.environ, **env},
            )
            read_stream, write_stream = await stack.enter_async_context(
                stdio_client(params)
            )
        session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        await session.initialize()
        yield session
    finally:
        await stack.aclose()


def _build_generic_result(
    *,
    task: TaskSpec,
    mode: Literal["conventional", "codemode"],
    model: str,
    suite_name: str,
    upstream: str,
    final_state: dict[str, Any],
    passed: bool,
    verify_detail: str,
    verifier_failed: bool,
    total_latency_ms: float,
    input_price_per_m: float | None,
    output_price_per_m: float | None,
) -> RunResult:
    input_tokens = int(final_state.get("input_tokens", 0))
    output_tokens = int(final_state.get("output_tokens", 0))
    turns = int(final_state.get("turns", 0))
    failure_reason: Literal[
        "max_turns", "wrong_answer", "sandbox_error", "schema_error", "verifier_error"
    ] | None = final_state.get("failure_reason")
    if passed:
        failure_reason = None
    elif verifier_failed:
        failure_reason = "verifier_error"
    elif failure_reason != "max_turns":
        if int(final_state.get("sandbox_errors", 0)) > 0:
            failure_reason = "sandbox_error"
        elif int(final_state.get("schema_errors", 0)) > 0:
            failure_reason = "schema_error"
        else:
            failure_reason = "wrong_answer"
    if failure_reason == "max_turns" and not verify_detail:
        verify_detail = f"Exceeded max_turns={turns} before producing a final answer"

    return RunResult(
        task_id=task.id,
        tier=task.tier,
        mode=mode,
        model=model,
        passed=passed,
        verify_detail=verify_detail,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        estimated_cost_usd=estimate_cost_usd(
            model,
            input_tokens,
            output_tokens,
            input_price_per_m=input_price_per_m,
            output_price_per_m=output_price_per_m,
        ),
        llm_round_trips=turns,
        tool_invocations=int(final_state.get("tool_invocations", 0)),
        total_latency_ms=round(total_latency_ms, 3),
        llm_latency_ms=round(float(final_state.get("llm_latency_ms", 0.0)), 3),
        tool_or_sandbox_ms=round(float(final_state.get("tool_latency_ms", 0.0)), 3),
        failure_reason=failure_reason,
        suite=suite_name,
        upstream=upstream,
    )


async def _run_setup(
    suite: SuiteSpec, env: dict[str, str], *, task_id: str, mode: str
) -> None:
    command = suite.resolve_setup()
    if not command:
        return
    await run_setup_command(
        command,
        env={**env, "TASK_ID": task_id, "BENCH_MODE": mode},
        timeout=suite.setup_timeout,
    )


async def _verify(
    task: TaskSpec,
    suite: SuiteSpec,
    *,
    mode: str,
    final_answer: str,
    tool_calls: list[dict[str, Any]],
    judge_model: Any | None,
) -> tuple[bool, str, bool]:
    context = VerificationContext(
        task=task,
        mode=mode,
        final_answer=final_answer,
        tool_calls=tool_calls,
        suite_name=suite.name,
    )
    try:
        passed, detail = await verify_task(task, context, judge_model=judge_model)
        return passed, detail, False
    except Exception as exc:  # noqa: BLE001 - verifier failures are diagnostics
        return False, f"Verifier exception: {type(exc).__name__}: {exc}", True


async def run_conventional_generic(
    task: TaskSpec,
    suite: SuiteSpec,
    *,
    upstream_url: str | None,
    upstream_command: list[str] | None,
    headers: dict[str, str],
    env: dict[str, str],
    model: str,
    provider: str,
    temperature: float,
    max_turns: int,
    input_price_per_m: float | None,
    output_price_per_m: float | None,
    judge_model: Any | None,
) -> RunResult:
    await _run_setup(suite, env, task_id=task.id, mode="conventional")
    tool_calls: list[dict[str, Any]] = []
    async with _open_conventional(
        upstream_url, upstream_command, headers=headers, env=env
    ) as session:
        tools_result = await session.list_tools()
        specs = _mcp_tool_specs(tools_result.tools)
        llm = build_chat_model(
            model=model, provider=provider, temperature=temperature
        ).bind_tools(specs)

        async def execute(name: str, args: dict[str, Any]):
            tool_calls.append({"tool": name, "args": args})
            try:
                result = await session.call_tool(name, args)
                return _tool_content(parse_tool_result(result)), 1, False, False
            except Exception as exc:  # Upstream tool errors are valid agent feedback.
                return f"Error: {exc}", 1, False, False

        started = time.perf_counter()
        state = await _run_agent_graph(
            llm=llm,
            system_prompt=suite.system_prompt or CONVENTIONAL_SYSTEM_PROMPT,
            user_prompt=task.prompt,
            tool_executor=execute,
            max_turns=task.max_turns or max_turns,
        )
        total_latency_ms = max(
            0.0,
            (time.perf_counter() - started) * 1000.0
            - float(state.get("throttle_wait_ms", 0.0)),
        )

    passed, verify_detail, verifier_failed = await _verify(
        task,
        suite,
        mode="conventional",
        final_answer=state.get("final_answer", ""),
        tool_calls=tool_calls,
        judge_model=judge_model,
    )
    upstream_label = upstream_url or " ".join(upstream_command or [])
    return _build_generic_result(
        task=task,
        mode="conventional",
        model=model,
        suite_name=suite.name,
        upstream=upstream_label,
        final_state=state,
        passed=passed,
        verify_detail=verify_detail,
        verifier_failed=verifier_failed,
        total_latency_ms=total_latency_ms,
        input_price_per_m=input_price_per_m,
        output_price_per_m=output_price_per_m,
    )


async def run_codemode_generic(
    task: TaskSpec,
    suite: SuiteSpec,
    *,
    upstream_url: str | None,
    upstream_command: list[str] | None,
    headers: dict[str, str],
    env: dict[str, str],
    model: str,
    provider: str,
    temperature: float,
    max_turns: int,
    input_price_per_m: float | None,
    output_price_per_m: float | None,
    judge_model: Any | None,
    exec_timeout: float,
    max_tool_calls: int,
) -> RunResult:
    await _run_setup(suite, env, task_id=task.id, mode="codemode")
    gateway = CodeModeGateway(
        upstream_command if upstream_url is None else None,
        upstream_env=env or None,
        upstream_url=upstream_url,
        upstream_headers=headers or None,
        max_tool_calls=max_tool_calls,
        exec_timeout=exec_timeout,
    )
    await gateway.start()
    try:
        llm = build_chat_model(
            model=model, provider=provider, temperature=temperature
        ).bind_tools(CODE_MODE_TOOL_SPECS)

        async def execute(name: str, args: dict[str, Any]):
            if name == "search_tools":
                query = str(args.get("query", ""))
                top_k_raw = args.get("top_k", 6)
                try:
                    top_k = int(top_k_raw)
                except (TypeError, ValueError):
                    top_k = 6
                return gateway.search_tools(query, top_k=top_k), 0, False, False
            if name == "execute_code":
                code = args.get("code")
                if not isinstance(code, str):
                    return (
                        json.dumps({"error": "'code' must be a string"}),
                        0,
                        False,
                        True,
                    )
                try:
                    raw = await gateway.execute_code(code)
                except Exception as exc:
                    return (
                        json.dumps(
                            {
                                "exit_code": 1,
                                "stdout": "",
                                "stderr": str(exc),
                                "tool_calls_count": 0,
                                "error": str(exc),
                            }
                        ),
                        0,
                        True,
                        False,
                    )
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    return raw, 0, True, False
                tool_calls = int(payload.get("tool_calls_count") or 0)
                failed = bool(payload.get("timed_out")) or bool(payload.get("error"))
                return raw, tool_calls, failed, False
            return (
                json.dumps({"error": f"Unknown tool: {name}"}),
                0,
                False,
                True,
            )

        started = time.perf_counter()
        state = await _run_agent_graph(
            llm=llm,
            system_prompt=suite.codemode_system_prompt or CODEMODE_SYSTEM_PROMPT,
            user_prompt=task.prompt,
            tool_executor=execute,
            max_turns=task.max_turns or max_turns,
        )
        total_latency_ms = max(
            0.0,
            (time.perf_counter() - started) * 1000.0
            - float(state.get("throttle_wait_ms", 0.0)),
        )
        tool_calls = list(gateway.tool_call_log)
    finally:
        await gateway.aclose()

    passed, verify_detail, verifier_failed = await _verify(
        task,
        suite,
        mode="codemode",
        final_answer=state.get("final_answer", ""),
        tool_calls=tool_calls,
        judge_model=judge_model,
    )
    upstream_label = upstream_url or " ".join(upstream_command or [])
    return _build_generic_result(
        task=task,
        mode="codemode",
        model=model,
        suite_name=suite.name,
        upstream=upstream_label,
        final_state=state,
        passed=passed,
        verify_detail=verify_detail,
        verifier_failed=verifier_failed,
        total_latency_ms=total_latency_ms,
        input_price_per_m=input_price_per_m,
        output_price_per_m=output_price_per_m,
    )


def _load_existing_keys(path: Path) -> set[tuple[str, str, str, str]]:
    if not path.exists():
        return set()
    keys: set[tuple[str, str, str, str]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        task_id = data.get("task_id")
        mode = data.get("mode")
        model = data.get("model")
        if isinstance(task_id, str) and isinstance(mode, str) and isinstance(model, str):
            suite = data.get("suite") if isinstance(data.get("suite"), str) else ""
            keys.add((task_id, mode, model, suite))
    return keys


def generate_generic_summary(results: list[RunResult], suite_name: str) -> str:
    models = sorted({r.model for r in results})
    task_ids = sorted({r.task_id for r in results})
    total_tasks = len(task_ids)
    by_mode = {mode: _mode_stats(results, mode, total_tasks) for mode in MODE_ORDER}

    lines = [
        f"# Generic MCP Benchmark Summary — {suite_name}",
        "",
        "Generated deterministically by `bench/run_generic.py`. Do not edit numbers by hand.",
        "",
        f"- **Suite:** `{suite_name}`",
        f"- **Models:** {', '.join(f'`{model}`' for model in models)}",
        f"- **Tasks covered:** {total_tasks} ({len(results)} total runs)",
    ]
    upstreams = sorted({r.upstream for r in results if r.upstream})
    if upstreams:
        rendered = ", ".join(f"`{upstream}`" for upstream in upstreams)
        lines.append(f"- **Upstream:** {rendered}")
    lines.append("")

    lines.extend(["## Overall Summary", ""])
    lines.extend(_overall_table(by_mode, total_tasks))
    lines.append("")

    lines.extend(["## Per-Task Results", ""])
    lines.append(
        "| Task | Tier | Conv Pass | Code Pass | Conv Tokens | Code Tokens "
        "| Conv Tools | Code Tools | Conv Latency (s) | Code Latency (s) |"
    )
    lines.append("| :--- | :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for task_id in task_ids:
        subset = [r for r in results if r.task_id == task_id]
        tier = subset[0].tier if subset else ""
        stats: dict[str, dict[str, str]] = {}
        for mode in MODE_ORDER:
            mode_runs = [r for r in subset if r.mode == mode]
            if not mode_runs:
                stats[mode] = {
                    "pass": "—",
                    "tokens": "—",
                    "tools": "—",
                    "latency": "—",
                }
                continue
            passed = sum(1 for r in mode_runs if r.passed)
            stats[mode] = {
                "pass": f"{passed}/{len(mode_runs)}",
                "tokens": f"{int(round(_mean([float(r.total_tokens) for r in mode_runs]))):,}",
                "tools": f"{_mean([float(r.tool_invocations) for r in mode_runs]):.2f}",
                "latency": f"{_mean([r.total_latency_ms / 1000.0 for r in mode_runs]):.2f}",
            }
        conv, code = stats["conventional"], stats["codemode"]
        cells = [
            task_id,
            tier,
            conv["pass"],
            code["pass"],
            conv["tokens"],
            code["tokens"],
            conv["tools"],
            code["tools"],
            conv["latency"],
            code["latency"],
        ]
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")

    lines.extend(["## Failed Runs", ""])
    failed = [r for r in results if not r.passed]
    if not failed:
        lines.append("No failed runs.")
    else:
        lines.append("| Task | Mode | Failure Reason | Verification Detail |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for result in sorted(failed, key=lambda r: (r.task_id, r.mode)):
            detail = " ".join(result.verify_detail.split()).replace("|", "\\|")
            if len(detail) > 300:
                detail = detail[:297] + "..."
            lines.append(
                f"| {result.task_id} | {MODE_LABELS.get(result.mode, result.mode)} "
                f"| {result.failure_reason or 'unknown'} | {detail} |"
            )
    lines.append("")
    return "\n".join(lines)


def write_generic_summary(
    results: list[RunResult], out_path: Path, suite_name: str
) -> str:
    text = generate_generic_summary(results, suite_name)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    return text


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", required=True, help="Suite file (.json/.toml/.yaml)")
    parser.add_argument(
        "--upstream",
        default=None,
        help="Upstream stdio command as a shell-like string (overrides suite).",
    )
    parser.add_argument(
        "--upstream-url",
        default=None,
        help="Upstream Streamable HTTP URL (overrides suite).",
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Extra env var for stdio upstream/setup command (repeatable).",
    )
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="NAME: VALUE",
        help="Extra HTTP header for --upstream-url (repeatable).",
    )
    parser.add_argument(
        "--bearer-token-env",
        metavar="VAR",
        default=None,
        help="Send Authorization: Bearer from environment variable VAR.",
    )
    parser.add_argument(
        "--mode",
        choices=["both", "conventional", "codemode"],
        default="both",
    )
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument(
        "--provider",
        choices=["auto", "gemini", "openai", "anthropic", "opencode"],
        default="auto",
    )
    parser.add_argument("--judge-model", default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--report", default=None)
    parser.add_argument("--max-turns", type=int, default=25)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--tasks",
        nargs="*",
        default=None,
        help="Optional task IDs to run (default: all tasks in the suite).",
    )
    parser.add_argument("--exec-timeout", type=float, default=30.0)
    parser.add_argument("--max-tool-calls", type=int, default=100)
    parser.add_argument("--input-price-per-m", type=float, default=None)
    parser.add_argument("--output-price-per-m", type=float, default=None)
    parser.add_argument(
        "--list-tasks", action="store_true", help="Print suite tasks and exit."
    )
    return parser.parse_args(argv)


def _print_tasks(suite: SuiteSpec) -> None:
    print(f"Suite: {suite.name} ({len(suite.tasks)} tasks)")
    if suite.description:
        print(suite.description)
    print()
    for task in suite.tasks:
        kind = task.verify.get("type")
        prompt = " ".join(task.prompt.split())
        if len(prompt) > 100:
            prompt = prompt[:97] + "..."
        print(f"{task.id}\t[{task.tier}]\t{kind}\t{prompt}")


async def async_main(args: argparse.Namespace) -> list[RunResult]:
    if args.max_turns < 1:
        raise ValueError("--max-turns must be >= 1")
    suite = load_suite(args.suite)
    if args.list_tasks:
        _print_tasks(suite)
        return []

    upstream_url, upstream_command = _resolve_upstream(args, suite)
    headers = _resolve_headers(args, suite)
    env = _suite_env(args, suite)
    if headers and upstream_url is None:
        raise ValueError("HTTP headers are only valid with an HTTP upstream URL")

    if args.tasks:
        tasks_by_id = {task.id: task for task in suite.tasks}
        unknown = [task_id for task_id in args.tasks if task_id not in tasks_by_id]
        if unknown:
            raise ValueError(f"Unknown task IDs: {unknown}")
        tasks = [tasks_by_id[task_id] for task_id in args.tasks]
    else:
        tasks = list(suite.tasks)

    modes: list[Literal["conventional", "codemode"]] = (
        ["conventional", "codemode"] if args.mode == "both" else [args.mode]
    )
    out_path = Path(args.out or f"results/{suite.name}.jsonl")
    if not args.resume:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("", encoding="utf-8")
    completed = _load_existing_keys(out_path) if args.resume else set()
    planned = [
        (task, mode)
        for task in tasks
        for mode in modes
        if (task.id, mode, args.model, suite.name) not in completed
    ]

    judge_model = None
    if any(_uses_llm_judge(task.verify) for task in tasks):
        judge_model = build_chat_model(
            model=args.judge_model or args.model,
            provider=args.provider,
            temperature=0.0,
        )

    upstream_label = upstream_url or " ".join(upstream_command or [])
    print(
        f"Suite {suite.name!r}: running {len(planned)} run(s) "
        f"(model={args.model}, modes={','.join(modes)}, max_turns={args.max_turns}, "
        f"upstream={upstream_label})",
        flush=True,
    )

    results: list[RunResult] = []
    for index, (task, mode) in enumerate(planned, start=1):
        if mode == "conventional":
            result = await run_conventional_generic(
                task,
                suite,
                upstream_url=upstream_url,
                upstream_command=upstream_command,
                headers=headers,
                env=env,
                model=args.model,
                provider=args.provider,
                temperature=args.temperature,
                max_turns=args.max_turns,
                input_price_per_m=args.input_price_per_m,
                output_price_per_m=args.output_price_per_m,
                judge_model=judge_model,
            )
        else:
            result = await run_codemode_generic(
                task,
                suite,
                upstream_url=upstream_url,
                upstream_command=upstream_command,
                headers=headers,
                env=env,
                model=args.model,
                provider=args.provider,
                temperature=args.temperature,
                max_turns=args.max_turns,
                input_price_per_m=args.input_price_per_m,
                output_price_per_m=args.output_price_per_m,
                judge_model=judge_model,
                exec_timeout=args.exec_timeout,
                max_tool_calls=args.max_tool_calls,
            )
        _append_result(out_path, result)
        results.append(result)
        status = "PASS" if result.passed else f"FAIL({result.failure_reason})"
        print(
            f"[{index}/{len(planned)}] {task.id} {mode} {status} "
            f"turns={result.llm_round_trips} tools={result.tool_invocations} "
            f"tokens={result.input_tokens}+{result.output_tokens} "
            f"total_ms={result.total_latency_ms:.0f}",
            flush=True,
        )
    passed = sum(1 for result in results if result.passed)
    print(f"Finished {len(results)} run(s): {passed} passed, {len(results) - passed} failed")
    if args.report:
        report_path = Path(args.report)
        if args.resume and out_path.exists():
            from bench.report import load_results

            all_results = load_results(out_path)
        else:
            all_results = results
        write_generic_summary(all_results, report_path, suite.name)
        print(f"Wrote report to {report_path}")
    return results


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
