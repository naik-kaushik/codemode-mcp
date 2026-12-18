"""Dual-mode LangGraph benchmark runner with exact telemetry capture.

Runs each benchmark task in two modes against the same seeded SQLite fixture:

* ``conventional`` — the model sees all upstream MCP tools and calls them
  directly one turn at a time.
* ``codemode`` — the model sees only ``search_tools`` and ``execute_code`` from
  :class:`codemode_mcp.gateway.CodeModeGateway`.

Both modes share the same model snapshot, ``temperature=0``, system-prompt
style, seeded database, verifier, and turn budget. Telemetry comes directly
from the provider's ``usage_metadata`` and wall-clock timing around LLM calls
versus tool/sandbox execution.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel

from bench.seed import reset_db
from bench.tasks import TASKS, TASKS_BY_ID, BenchmarkTask
from codemode_mcp.bridge import parse_tool_result
from codemode_mcp.gateway import CodeModeGateway

SERVER_SCRIPT = Path(__file__).with_name("mock_mcp_server.py")

CONVENTIONAL_SYSTEM_PROMPT = (
    "You are an enterprise assistant. Use the provided tools to complete the "
    "user's request accurately."
)
CODEMODE_SYSTEM_PROMPT = (
    "You are an enterprise assistant. Use `search_tools` to discover relevant "
    "API stubs and `execute_code` to run Python scripts calling "
    "`mcp.<tool>(...)`. Print only the concise summary you need."
)

DEFAULT_MODEL = os.environ.get("BENCH_MODEL", "gemini-2.5-flash")
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENCODE_BASE_URL = "https://opencode.ai/inference/openai/v1"

# USD per 1M tokens (input, output). Used only for transparent estimated cost.
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "claude-sonnet-4-20250514": (3.00, 15.00),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
}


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
    tool_invocations: int
    total_latency_ms: float
    llm_latency_ms: float
    tool_or_sandbox_ms: float
    failure_reason: (
        Literal[
            "max_turns",
            "wrong_answer",
            "sandbox_error",
            "schema_error",
            "verifier_error",
        ]
        | None
    ) = None
    suite: str | None = None
    upstream: str | None = None


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    turns: int
    input_tokens: int
    output_tokens: int
    tool_invocations: int
    llm_latency_ms: float
    tool_latency_ms: float
    sandbox_errors: int
    schema_errors: int
    throttle_wait_ms: float
    final_answer: str
    failure_reason: str | None


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    input_price_per_m: float | None = None,
    output_price_per_m: float | None = None,
) -> float:
    """Estimate USD cost from provider token usage and a per-model price table."""
    if input_price_per_m is None or output_price_per_m is None:
        key = model.removeprefix("models/")
        pricing = MODEL_PRICING.get(key)
        if pricing is None:
            # Longest matching known prefix handles dated snapshots.
            for candidate in sorted(MODEL_PRICING, key=len, reverse=True):
                if key.startswith(candidate):
                    pricing = MODEL_PRICING[candidate]
                    break
        if pricing is None:
            return 0.0
        default_input, default_output = pricing
        if input_price_per_m is None:
            input_price_per_m = default_input
        if output_price_per_m is None:
            output_price_per_m = default_output
    cost = (
        input_tokens * input_price_per_m + output_tokens * output_price_per_m
    ) / 1_000_000
    return round(cost, 6)


def _gemini_api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY (or GOOGLE_API_KEY) is not set")
    return key


def _opencode_api_key() -> str:
    key = os.environ.get("OPENCODE_API_KEY")
    if not key:
        raise RuntimeError("OPENCODE_API_KEY is not set")
    return key


def _gemini_chat_model(model: str, *, temperature: float):
    """ChatOpenAI pointed at Gemini's OpenAI-compatible endpoint.

    Gemini returns a per-tool-call ``extra_content.google.thought_signature``
    that must be echoed on follow-up turns. LangChain's stock OpenAI adapter
    drops it, so this small subclass preserves and replays it.
    """
    from langchain_openai import ChatOpenAI

    class _GeminiCompatChatOpenAI(ChatOpenAI):
        def _create_chat_result(self, response, generation_info=None):
            result = super()._create_chat_result(response, generation_info)
            if not isinstance(response, dict):
                response = response.model_dump(warnings=False)
            raw_choices = response.get("choices") or []
            for generation, raw_choice in zip(result.generations, raw_choices, strict=False):
                message = getattr(generation, "message", None)
                if not isinstance(message, AIMessage):
                    continue
                raw_message = raw_choice.get("message") or {}
                extras: dict[str, Any] = {}
                for raw_call in raw_message.get("tool_calls") or []:
                    if not isinstance(raw_call, dict):
                        continue
                    extra = raw_call.get("extra_content")
                    call_id = raw_call.get("id")
                    if isinstance(extra, dict) and isinstance(call_id, str):
                        extras[call_id] = extra
                if extras:
                    message.additional_kwargs["tool_call_extra_content"] = extras
            return result

        def _get_request_payload(self, input_, *, stop=None, **kwargs):
            messages = self._convert_input(input_).to_messages()
            payload = super()._get_request_payload(input_, stop=stop, **kwargs)
            raw_messages = payload.get("messages") or []
            for lc_message, raw_message in zip(messages, raw_messages, strict=False):
                if not isinstance(lc_message, AIMessage):
                    continue
                extras = lc_message.additional_kwargs.get("tool_call_extra_content")
                if not isinstance(extras, dict):
                    continue
                for raw_call in raw_message.get("tool_calls") or []:
                    extra = extras.get(raw_call.get("id"))
                    if extra is not None:
                        raw_call["extra_content"] = extra
            return payload

    return _GeminiCompatChatOpenAI(
        model=model,
        api_key=_gemini_api_key(),
        base_url=GEMINI_BASE_URL,
        temperature=temperature,
        max_retries=2,
        timeout=120,
    )


def build_chat_model(
    model: str,
    *,
    provider: str = "auto",
    temperature: float = 0.0,
) -> BaseChatModel:
    """Create the provider-specific chat model without binding tools."""
    normalized = model.removeprefix("models/")
    if provider == "auto":
        if model.startswith("opencode/"):
            provider = "opencode"
            normalized = model.removeprefix("opencode/")
        elif normalized.startswith("claude") or "anthropic" in normalized:
            provider = "anthropic"
        elif (
            normalized.startswith("gemini")
            or "google" in normalized
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
        ):
            provider = "gemini"
        else:
            provider = "openai"

    if provider == "gemini":
        return _gemini_chat_model(normalized, temperature=temperature)
    if provider == "opencode":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=normalized,
            api_key=_opencode_api_key(),
            base_url=OPENCODE_BASE_URL,
            temperature=temperature,
            max_retries=2,
            timeout=120,
        )
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=normalized,
            temperature=temperature,
            max_retries=2,
            timeout=120,
        )
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=normalized,
            temperature=temperature,
            max_retries=2,
            timeout=120,
        )
    raise ValueError(f"Unknown provider: {provider!r}")


def _mcp_tool_specs(tools: list[Any]) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for tool in tools:
        schema = tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
        schema = dict(schema or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        specs.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": schema,
                },
            }
        )
    return specs


CODE_MODE_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_tools",
            "description": (
                "Search upstream MCP tools and return compact typed Python stub signatures."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query for relevant tools."},
                    "top_k": {
                        "type": "integer",
                        "description": "Maximum number of tool stubs to return.",
                        "default": 6,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_code",
            "description": (
                "Execute Python in an isolated Docker sandbox. Call upstream tools via "
                "mcp.<tool>(**kwargs) or mcp.call('<tool>', **kwargs); print the concise result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python source code to run in the sandbox.",
                    }
                },
                "required": ["code"],
            },
        },
    },
]


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _tool_content(result: Any) -> str:
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False)


def _usage_tokens(response: AIMessage) -> tuple[int, int]:
    usage = getattr(response, "usage_metadata", None) or {}
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    return input_tokens, output_tokens


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[tuple[str, int, bool, bool]]]


def _is_rate_limit_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        name = type(current).__name__.lower()
        text = str(current).lower()
        status = getattr(current, "status_code", None)
        if (
            status == 429
            or "ratelimit" in name
            or "rate limit" in name
            or "error code: 429" in text
            or "resource_exhausted" in text
        ):
            return True
        response = getattr(current, "response", None)
        if response is not None and getattr(response, "status_code", None) == 429:
            return True
        current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
    return False


def _rate_limit_delay_seconds(exc: BaseException, attempt: int) -> float:
    retry_after: float | None = None
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        headers = getattr(response, "headers", None)
        if headers is not None:
            raw = headers.get("retry-after")
            if raw is not None:
                try:
                    retry_after = float(raw)
                    break
                except (TypeError, ValueError):
                    pass
        body = getattr(current, "body", None)
        text = f"{current} {body or ''}"
        match = re.search(r"retry(?:Delay)?[^0-9]{0,8}(\d+(?:\.\d+)?)s", text, re.IGNORECASE)
        if not match:
            match = re.search(r"retry in (\d+(?:\.\d+)?)s", text, re.IGNORECASE)
        if match:
            try:
                retry_after = float(match.group(1))
                break
            except ValueError:
                pass
        current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
    exponential = min(90.0, 10.0 * (2**attempt))
    delay = max(retry_after or 0.0, exponential) if attempt > 0 else (retry_after or 10.0)
    return min(120.0, max(1.0, delay))


async def _ainvoke_with_rate_limit_retry(
    llm: BaseChatModel,
    messages: list[AnyMessage],
    *,
    max_attempts: int = 8,
) -> tuple[AnyMessage, float, float]:
    """Invoke the model, waiting out 429s without charging wait time to latency."""
    waited_ms = 0.0
    for attempt in range(max_attempts):
        started = time.perf_counter()
        try:
            response = await llm.ainvoke(messages)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            return response, elapsed_ms, waited_ms
        except Exception as exc:
            if not _is_rate_limit_error(exc) or attempt + 1 >= max_attempts:
                raise
            delay = _rate_limit_delay_seconds(exc, attempt)
            print(
                f"  [rate-limit] 429 from provider; sleeping {delay:.1f}s "
                f"(attempt {attempt + 1}/{max_attempts})",
                file=sys.stderr,
                flush=True,
            )
            await asyncio.sleep(delay)
            waited_ms += delay * 1000.0
    raise RuntimeError("unreachable")


async def _run_agent_graph(
    *,
    llm: BaseChatModel,
    system_prompt: str,
    user_prompt: str,
    tool_executor: ToolExecutor,
    max_turns: int,
) -> AgentState:
    """Run a model-node <-> tool-node LangGraph loop and return final state."""

    async def agent_node(state: AgentState) -> dict[str, Any]:
        response, elapsed_ms, waited_ms = await _ainvoke_with_rate_limit_retry(
            llm, state["messages"]
        )
        if not isinstance(response, AIMessage):
            response = AIMessage(content=_message_text(getattr(response, "content", response)))
        input_tokens, output_tokens = _usage_tokens(response)
        return {
            "messages": [response],
            "turns": state.get("turns", 0) + 1,
            "input_tokens": state.get("input_tokens", 0) + input_tokens,
            "output_tokens": state.get("output_tokens", 0) + output_tokens,
            "llm_latency_ms": state.get("llm_latency_ms", 0.0) + elapsed_ms,
            "throttle_wait_ms": state.get("throttle_wait_ms", 0.0) + waited_ms,
        }

    def route_after_agent(state: AgentState) -> str:
        last = state["messages"][-1]
        tool_calls = getattr(last, "tool_calls", None) or []
        if not tool_calls:
            return "finalize"
        if state.get("turns", 0) >= max_turns:
            return "finalize"
        return "tools"

    async def tools_node(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        tool_calls = list(getattr(last, "tool_calls", None) or [])
        started = time.perf_counter()
        tool_messages: list[ToolMessage] = []
        invocations = state.get("tool_invocations", 0)
        sandbox_errors = state.get("sandbox_errors", 0)
        schema_errors = state.get("schema_errors", 0)

        for call in tool_calls:
            name = str(call.get("name") or "")
            raw_args = call.get("args")
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = None
            if not isinstance(raw_args, dict):
                schema_errors += 1
                content = json.dumps({"error": f"Invalid arguments for tool {name!r}"})
            else:
                try:
                    content, added_calls, had_sandbox_error, had_schema_error = (
                        await tool_executor(name, raw_args)
                    )
                    invocations += added_calls
                    sandbox_errors += int(had_sandbox_error)
                    schema_errors += int(had_schema_error)
                except Exception as exc:  # Tool errors are returned to the LLM.
                    content = f"Error: {exc}"
            tool_messages.append(
                ToolMessage(
                    content=content,
                    tool_call_id=str(call.get("id") or ""),
                    name=name or None,
                )
            )

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return {
            "messages": tool_messages,
            "tool_invocations": invocations,
            "sandbox_errors": sandbox_errors,
            "schema_errors": schema_errors,
            "tool_latency_ms": state.get("tool_latency_ms", 0.0) + elapsed_ms,
        }

    async def finalize_node(state: AgentState) -> dict[str, Any]:
        last_ai: AIMessage | None = None
        for message in reversed(state["messages"]):
            if isinstance(message, AIMessage):
                last_ai = message
                break
        content = _message_text(last_ai.content) if last_ai is not None else ""
        tool_calls = getattr(last_ai, "tool_calls", None) if last_ai is not None else None
        if tool_calls:
            return {
                "final_answer": content,
                "failure_reason": "max_turns",
            }
        return {"final_answer": content, "failure_reason": None}

    builder = StateGraph(AgentState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_node("finalize", finalize_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges(
        "agent",
        route_after_agent,
        {"tools": "tools", "finalize": "finalize"},
    )
    builder.add_edge("tools", "agent")
    builder.add_edge("finalize", END)
    graph = builder.compile()

    initial: AgentState = {
        "messages": [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ],
        "turns": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "tool_invocations": 0,
        "llm_latency_ms": 0.0,
        "tool_latency_ms": 0.0,
        "sandbox_errors": 0,
        "schema_errors": 0,
        "throttle_wait_ms": 0.0,
        "final_answer": "",
        "failure_reason": None,
    }
    final_state = await graph.ainvoke(
        initial,
        {"recursion_limit": max_turns * 2 + 10},
    )
    return final_state


def _verify_on_db(task: BenchmarkTask, db_path: Path, final_answer: str) -> tuple[bool, str]:
    with sqlite3.connect(db_path) as conn:
        try:
            return task.verify(conn, final_answer)
        except Exception as exc:  # noqa: BLE001 - verifier failures become diagnostics.
            return False, f"Verifier exception: {type(exc).__name__}: {exc}"


def _build_result(
    *,
    task: BenchmarkTask,
    mode: Literal["conventional", "codemode"],
    model: str,
    final_state: AgentState,
    passed: bool,
    verify_detail: str,
    total_latency_ms: float,
    input_price_per_m: float | None,
    output_price_per_m: float | None,
) -> RunResult:
    input_tokens = int(final_state.get("input_tokens", 0))
    output_tokens = int(final_state.get("output_tokens", 0))
    turns = int(final_state.get("turns", 0))
    failure_reason = final_state.get("failure_reason")
    if passed:
        failure_reason = None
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
    )


async def run_conventional(
    task: BenchmarkTask,
    *,
    db_path: Path,
    model: str,
    provider: str,
    temperature: float,
    max_turns: int,
    input_price_per_m: float | None,
    output_price_per_m: float | None,
) -> RunResult:
    reset_db(db_path)
    model_kwargs = {
        "model": model,
        "provider": provider,
        "temperature": temperature,
    }

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env={**os.environ, "MOCK_DB_PATH": str(db_path), "FASTMCP_LOG_LEVEL": "ERROR"},
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        tools_result = await session.list_tools()
        specs = _mcp_tool_specs(tools_result.tools)
        llm = build_chat_model(**model_kwargs).bind_tools(specs)

        async def execute(name: str, args: dict[str, Any]):
            try:
                result = await session.call_tool(name, args)
                return _tool_content(parse_tool_result(result)), 1, False, False
            except Exception as exc:  # Upstream tool errors are valid agent feedback.
                return f"Error: {exc}", 1, False, False

        started = time.perf_counter()
        state = await _run_agent_graph(
            llm=llm,
            system_prompt=CONVENTIONAL_SYSTEM_PROMPT,
            user_prompt=task.prompt,
            tool_executor=execute,
            max_turns=max_turns,
        )
        total_latency_ms = max(
            0.0,
            (time.perf_counter() - started) * 1000.0
            - float(state.get("throttle_wait_ms", 0.0)),
        )

    passed, verify_detail = _verify_on_db(task, db_path, state.get("final_answer", ""))
    return _build_result(
        task=task,
        mode="conventional",
        model=model,
        final_state=state,
        passed=passed,
        verify_detail=verify_detail,
        total_latency_ms=total_latency_ms,
        input_price_per_m=input_price_per_m,
        output_price_per_m=output_price_per_m,
    )


async def run_codemode(
    task: BenchmarkTask,
    *,
    db_path: Path,
    model: str,
    provider: str,
    temperature: float,
    max_turns: int,
    input_price_per_m: float | None,
    output_price_per_m: float | None,
) -> RunResult:
    reset_db(db_path)
    gateway = CodeModeGateway(
        [sys.executable, str(SERVER_SCRIPT)],
        upstream_env={"MOCK_DB_PATH": str(db_path), "FASTMCP_LOG_LEVEL": "ERROR"},
        max_tool_calls=100,
        exec_timeout=15.0,
    )
    await gateway.start()
    try:
        llm = build_chat_model(
            model=model,
            provider=provider,
            temperature=temperature,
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
                # A non-zero exit_code is usually a model-written script error that the
                # model can inspect via stderr and retry; only timeout/infrastructure
                # failures are sandbox errors.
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
            system_prompt=CODEMODE_SYSTEM_PROMPT,
            user_prompt=task.prompt,
            tool_executor=execute,
            max_turns=max_turns,
        )
        total_latency_ms = max(
            0.0,
            (time.perf_counter() - started) * 1000.0
            - float(state.get("throttle_wait_ms", 0.0)),
        )
    finally:
        await gateway.aclose()

    final_answer = state.get("final_answer", "")
    passed, verify_detail = _verify_on_db(task, db_path, final_answer)
    return _build_result(
        task=task,
        mode="codemode",
        model=model,
        final_state=state,
        passed=passed,
        verify_detail=verify_detail,
        total_latency_ms=total_latency_ms,
        input_price_per_m=input_price_per_m,
        output_price_per_m=output_price_per_m,
    )


def _append_result(path: Path, result: RunResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(result.model_dump_json() + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _load_existing_keys(path: Path) -> set[tuple[str, str, str]]:
    if not path.exists():
        return set()
    keys: set[tuple[str, str, str]] = set()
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
            keys.add((task_id, mode, model))
    return keys


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["both", "conventional", "codemode"],
        default="both",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--provider",
        choices=["auto", "gemini", "openai", "anthropic", "opencode"],
        default="auto",
    )
    parser.add_argument("--out", default="results/raw.jsonl")
    parser.add_argument(
        "--db",
        default=None,
        help="Scratch SQLite path reset before every run (default: <out dir>/bench_work.db).",
    )
    parser.add_argument("--max-turns", type=int, default=25)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--tasks",
        nargs="*",
        default=None,
        help="Optional task IDs to run (default: all 20).",
    )
    parser.add_argument("--input-price-per-m", type=float, default=None)
    parser.add_argument("--output-price-per-m", type=float, default=None)
    return parser.parse_args(argv)


async def async_main(args: argparse.Namespace) -> list[RunResult]:
    if args.max_turns < 1:
        raise ValueError("--max-turns must be >= 1")
    if args.tasks:
        unknown = [task_id for task_id in args.tasks if task_id not in TASKS_BY_ID]
        if unknown:
            raise ValueError(f"Unknown task IDs: {unknown}")
        tasks = [TASKS_BY_ID[task_id] for task_id in args.tasks]
    else:
        tasks = list(TASKS)

    modes: list[Literal["conventional", "codemode"]] = (
        ["conventional", "codemode"] if args.mode == "both" else [args.mode]
    )

    out_path = Path(args.out)
    if not args.resume:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("", encoding="utf-8")

    db_path = (
        Path(args.db)
        if args.db
        else Path(args.out).parent / "bench_work.db"
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    completed = _load_existing_keys(out_path) if args.resume else set()

    planned = [
        (task, mode)
        for task in tasks
        for mode in modes
        if (task.id, mode, args.model) not in completed
    ]
    print(
        f"Running {len(planned)} benchmark run(s) "
        f"(model={args.model}, modes={','.join(modes)}, max_turns={args.max_turns})",
        flush=True,
    )

    results: list[RunResult] = []
    for index, (task, mode) in enumerate(planned, start=1):
        run_fn = run_conventional if mode == "conventional" else run_codemode
        result = await run_fn(
            task,
            db_path=db_path,
            model=args.model,
            provider=args.provider,
            temperature=args.temperature,
            max_turns=args.max_turns,
            input_price_per_m=args.input_price_per_m,
            output_price_per_m=args.output_price_per_m,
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
    return results


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
