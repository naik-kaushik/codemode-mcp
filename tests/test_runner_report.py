"""Phase 3 runner telemetry, LangGraph loop, resume, and report tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from bench.report import generate_summary, load_results, write_summary
from bench.runner import (
    OPENCODE_BASE_URL,
    RunResult,
    _load_existing_keys,
    _mcp_tool_specs,
    _run_agent_graph,
    build_chat_model,
    estimate_cost_usd,
)


class _ScriptedChatModel(BaseChatModel):
    scripted: list[AIMessage]
    index: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        message = self.scripted[self.index]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=message)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> _ScriptedChatModel:
        return self


class _FakeTool:
    def __init__(self, name: str, description: str, input_schema: dict[str, Any]) -> None:
        self.name = name
        self.description = description
        self.inputSchema = input_schema


def test_estimate_cost_uses_model_table_or_overrides() -> None:
    cost = estimate_cost_usd("gemini-2.5-flash", 1_000_000, 1_000_000)
    assert cost == 2.8
    override = estimate_cost_usd(
        "unknown-model",
        1_000_000,
        500_000,
        input_price_per_m=2.0,
        output_price_per_m=4.0,
    )
    assert override == 4.0
    assert estimate_cost_usd("totally-unknown", 1000, 1000) == 0.0


def test_build_chat_model_supports_opencode_provider(
    monkeypatch: Any,
) -> None:
    import pytest

    monkeypatch.setenv("OPENCODE_API_KEY", "oc_sk_test_key")
    model = build_chat_model("opencode/kimi-k3", provider="auto", temperature=0.0)
    assert model.model_name == "kimi-k3"
    assert model.openai_api_base == OPENCODE_BASE_URL
    assert model.openai_api_key.get_secret_value() == "oc_sk_test_key"

    explicit = build_chat_model("kimi-k3", provider="opencode")
    assert explicit.model_name == "kimi-k3"
    assert explicit.openai_api_base == OPENCODE_BASE_URL

    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENCODE_API_KEY"):
        build_chat_model("opencode/kimi-k3", provider="opencode")


def test_mcp_tool_specs_convert_input_schema() -> None:
    specs = _mcp_tool_specs(
        [
            _FakeTool(
                "list_deals",
                "List deals.",
                {
                    "type": "object",
                    "properties": {"limit": {"type": "integer"}},
                    "required": ["limit"],
                },
            ),
            _FakeTool("empty_tool", None, {}),
        ]
    )
    assert specs[0]["type"] == "function"
    assert specs[0]["function"]["name"] == "list_deals"
    assert specs[0]["function"]["parameters"]["required"] == ["limit"]
    assert specs[1]["function"]["parameters"] == {
        "type": "object",
        "properties": {},
    }


async def test_agent_graph_accumulates_usage_and_tool_calls() -> None:
    model = _ScriptedChatModel(
        scripted=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "list_deals", "args": {"limit": 2}, "id": "call-1", "type": "tool_call"}
                ],
                usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            ),
            AIMessage(
                content='{"count": 0}',
                usage_metadata={"input_tokens": 150, "output_tokens": 20, "total_tokens": 170},
            ),
        ]
    )
    seen: list[tuple[str, dict[str, Any]]] = []

    async def execute(name: str, args: dict[str, Any]):
        seen.append((name, args))
        return "[]", 1, False, False

    state = await _run_agent_graph(
        llm=model,
        system_prompt="system",
        user_prompt="user",
        tool_executor=execute,
        max_turns=5,
    )
    assert seen == [("list_deals", {"limit": 2})]
    assert state["final_answer"] == '{"count": 0}'
    assert state["failure_reason"] is None
    assert state["turns"] == 2
    assert state["input_tokens"] == 250
    assert state["output_tokens"] == 30
    assert state["tool_invocations"] == 1
    assert state["llm_latency_ms"] > 0
    assert state["tool_latency_ms"] >= 0


async def test_agent_graph_marks_max_turns_when_tool_calls_remain() -> None:
    model = _ScriptedChatModel(
        scripted=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "lookup", "args": {}, "id": "call-1", "type": "tool_call"}
                ],
                usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )
        ]
    )

    async def execute(name: str, args: dict[str, Any]):
        return "ok", 0, False, False

    state = await _run_agent_graph(
        llm=model,
        system_prompt="system",
        user_prompt="user",
        tool_executor=execute,
        max_turns=1,
    )
    assert state["turns"] == 1
    assert state["failure_reason"] == "max_turns"


def _synthetic_results() -> list[RunResult]:
    return [
        RunResult(
            task_id="T01_stale_deal_filter",
            tier="filter_agg",
            mode="conventional",
            model="test-model",
            passed=True,
            verify_detail="ok",
            input_tokens=1000,
            output_tokens=100,
            total_tokens=1100,
            estimated_cost_usd=0.001,
            llm_round_trips=2,
            tool_invocations=2,
            total_latency_ms=2000.0,
            llm_latency_ms=1500.0,
            tool_or_sandbox_ms=500.0,
        ),
        RunResult(
            task_id="T11_overage_workspace_fanout",
            tier="batch_fanout",
            mode="conventional",
            model="test-model",
            passed=False,
            verify_detail="Exceeded max_turns",
            input_tokens=3000,
            output_tokens=300,
            total_tokens=3300,
            estimated_cost_usd=0.003,
            llm_round_trips=25,
            tool_invocations=40,
            total_latency_ms=9000.0,
            llm_latency_ms=7000.0,
            tool_or_sandbox_ms=2000.0,
            failure_reason="max_turns",
        ),
        RunResult(
            task_id="T01_stale_deal_filter",
            tier="filter_agg",
            mode="codemode",
            model="test-model",
            passed=True,
            verify_detail="ok",
            input_tokens=100,
            output_tokens=20,
            total_tokens=120,
            estimated_cost_usd=0.0001,
            llm_round_trips=2,
            tool_invocations=3,
            total_latency_ms=3000.0,
            llm_latency_ms=1000.0,
            tool_or_sandbox_ms=2000.0,
        ),
        RunResult(
            task_id="T11_overage_workspace_fanout",
            tier="batch_fanout",
            mode="codemode",
            model="test-model",
            passed=True,
            verify_detail="ok",
            input_tokens=300,
            output_tokens=40,
            total_tokens=340,
            estimated_cost_usd=0.0003,
            llm_round_trips=3,
            tool_invocations=15,
            total_latency_ms=4000.0,
            llm_latency_ms=1500.0,
            tool_or_sandbox_ms=2500.0,
        ),
    ]


def test_report_generation_is_deterministic_and_complete(tmp_path: Path) -> None:
    results = _synthetic_results()
    raw_path = tmp_path / "raw.jsonl"
    raw_path.write_text(
        "".join(result.model_dump_json() + "\n" for result in results),
        encoding="utf-8",
    )
    loaded = load_results(raw_path)
    assert loaded == results

    first = generate_summary(loaded)
    second = generate_summary(loaded)
    assert first == second
    assert "| Task Pass Rate | 1/2 (50.0%) | 2/2 (100.0%) | +100.0% |" in first
    assert "| Median Input Tokens | 2,000 | 200 | -90.0% |" in first
    assert "| batch_fanout | 1 | 0/1 | 1/1 |" in first
    assert "| max_turns | 1 | 0 | 1 |" in first
    assert "`xychart-beta`" not in first
    assert "```mermaid" in first
    assert "T11_overage_workspace_fanout" in first

    out_path = tmp_path / "summary.md"
    write_summary(loaded, out_path)
    assert out_path.read_text(encoding="utf-8") == first


def test_resume_key_loader_skips_malformed_and_unknown_lines(tmp_path: Path) -> None:
    path = tmp_path / "raw.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"task_id": "T01", "mode": "conventional", "model": "m"}),
                "{not json",
                json.dumps({"task_id": "T02"}),
                json.dumps({"task_id": "T03", "mode": "codemode", "model": "m"}),
            ]
        ),
        encoding="utf-8",
    )
    assert _load_existing_keys(path) == {
        ("T01", "conventional", "m"),
        ("T03", "codemode", "m"),
    }
