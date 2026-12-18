"""Tests for generic MCP benchmark suites, verifiers, and summary output."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from bench.generic import (
    TaskSpec,
    VerificationContext,
    load_suite,
    run_setup_command,
    validate_verifier,
    verify_task,
)
from bench.run_generic import generate_generic_summary
from bench.runner import RunResult


def _make_task(verify: dict[str, Any], **overrides: Any) -> TaskSpec:
    payload = {
        "id": "T01",
        "prompt": "Do the thing",
        "verify": verify,
        **overrides,
    }
    return TaskSpec.model_validate(payload)


def _ctx(
    final_answer: str,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    task: TaskSpec | None = None,
) -> VerificationContext:
    return VerificationContext(
        task=task or _make_task({"type": "contains", "value": "x"}),
        mode="codemode",
        final_answer=final_answer,
        tool_calls=tool_calls or [],
        suite_name="demo",
    )


def test_load_suite_json_and_toml(tmp_path: Path) -> None:
    suite_data = {
        "name": "demo-suite",
        "upstream_url": "https://example.test/mcp",
        "tasks": [
            {
                "id": "A1",
                "prompt": "Say hello",
                "verify": {"type": "contains", "value": "hello"},
            }
        ],
    }
    json_path = tmp_path / "suite.json"
    json_path.write_text(json.dumps(suite_data), encoding="utf-8")
    suite = load_suite(json_path)
    assert suite.name == "demo-suite"
    assert suite.resolve_upstream() == ("https://example.test/mcp", None)
    assert suite.tasks[0].tier == "generic"

    toml_path = tmp_path / "suite.toml"
    toml_path.write_text(
        """
name = "toml-suite"
upstream_command = "python -m mock_server"

[[tasks]]
id = "B1"
prompt = "Say hi"
verify = { type = "equals", value = "hi" }
""",
        encoding="utf-8",
    )
    toml_suite = load_suite(toml_path)
    assert toml_suite.name == "toml-suite"
    assert toml_suite.resolve_upstream() == (None, ["python", "-m", "mock_server"])


def test_load_suite_rejects_invalid_config(tmp_path: Path) -> None:
    bad_verifier = tmp_path / "bad.json"
    bad_verifier.write_text(
        json.dumps(
            {
                "name": "bad",
                "tasks": [{"id": "T1", "prompt": "p", "verify": {"type": "wat"}}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown verifier type"):
        load_suite(bad_verifier)

    duplicate = tmp_path / "dup.json"
    duplicate.write_text(
        json.dumps(
            {
                "name": "dup",
                "tasks": [
                    {"id": "T1", "prompt": "a", "verify": {"type": "equals", "value": "a"}},
                    {"id": "T1", "prompt": "b", "verify": {"type": "equals", "value": "b"}},
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate task IDs"):
        load_suite(duplicate)

    conflicting = tmp_path / "conflict.json"
    conflicting.write_text(
        json.dumps(
            {
                "name": "conflict",
                "upstream": "https://a.test",
                "upstream_url": "https://b.test",
                "tasks": [{"id": "T1", "prompt": "p", "verify": {"type": "equals", "value": "a"}}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="not both"):
        load_suite(conflicting)


@pytest.mark.parametrize(
    "spec",
    [
        {"type": "contains"},
        {"type": "contains", "values": []},
        {"type": "regex", "pattern": "("},
        {"type": "regex", "pattern": "x", "flags": "z"},
        {"type": "equals", "value": 3},
        {"type": "json"},
        {"type": "tool_calls"},
        {"type": "tool_calls", "any_of": "name"},
        {"type": "command"},
        {"type": "command", "command": [], "timeout": -1},
        {"type": "llm_judge", "rubric": ""},
        {"type": "all_of", "checks": []},
        {"type": "not"},
    ],
)
def test_validate_verifier_rejects_bad_specs(spec: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        validate_verifier(spec, task_id="T1")


async def test_text_and_json_verifiers() -> None:
    async def check(verify: dict[str, Any], answer: str) -> bool:
        task = _make_task(verify)
        passed, _ = await verify_task(task, _ctx(answer, task=task))
        return bool(passed)

    assert await check({"type": "contains", "value": "hello"}, "Well, HELLO there")
    assert not await check({"type": "contains", "value": "missing"}, "hello")
    assert await check(
        {"type": "contains", "values": ["alpha", "beta"]}, "beta then alpha"
    )
    assert not await check(
        {"type": "contains", "value": "Hello", "ignore_case": False}, "hello"
    )
    assert await check({"type": "regex", "pattern": r"order-\d+"}, "Found order-42")
    assert not await check({"type": "regex", "pattern": r"order-\d+"}, "none")
    assert await check({"type": "equals", "value": " exact "}, " exact ")
    assert await check(
        {"type": "json", "equals": {"count": 2, "ok": True}},
        '```json\n{"count": 2, "ok": true}\n```',
    )
    assert await check(
        {"type": "json", "subset": {"nested": {"a": 1}}},
        '{"nested": {"a": 1, "b": 2}, "extra": 3}',
    )
    assert not await check(
        {"type": "json", "subset": {"nested": {"a": 2}}},
        '{"nested": {"a": 1}}',
    )
    assert not await check({"type": "json", "equals": {"a": 1}}, "not json")


async def test_tool_call_verifier_uses_recorded_calls() -> None:
    task = _make_task(
        {
            "type": "tool_calls",
            "all_of": ["list_deals"],
            "any_of": ["search_docs", "fetch_docs"],
            "min_calls": 2,
            "max_calls": 3,
        }
    )
    calls = [
        {"tool": "list_deals", "args": {}},
        {"tool": "search_docs", "args": {"query": "x"}},
    ]
    passed, detail = await verify_task(task, _ctx("answer", tool_calls=calls, task=task))
    assert passed, detail

    forbidden = _make_task({"type": "tool_calls", "none_of": ["delete_all"]})
    passed, detail = await verify_task(
        forbidden,
        _ctx("answer", tool_calls=[{"tool": "delete_all", "args": {}}], task=forbidden),
    )
    assert not passed
    assert "forbidden" in detail


async def test_composite_verifiers_and_command(tmp_path: Path) -> None:
    script = tmp_path / "check.py"
    script.write_text(
        "import json, sys\n"
        "payload = json.load(sys.stdin)\n"
        "print('checked', payload['task_id'], payload['final_answer'])\n"
        "sys.exit(0 if payload['final_answer'] == 'ok' else 1)\n",
        encoding="utf-8",
    )
    task = _make_task(
        {
            "type": "all_of",
            "checks": [
                {"type": "contains", "value": "ok"},
                {"type": "not", "check": {"type": "contains", "value": "error"}},
                {"type": "any_of", "checks": [
                    {"type": "equals", "value": "nope"},
                    {"type": "equals", "value": "ok"},
                ]},
                {"type": "command", "command": [sys.executable, str(script)]},
            ],
        }
    )
    passed, detail = await verify_task(task, _ctx("ok", task=task))
    assert passed, detail
    assert "All 4 checks passed" in detail
    command_only = _make_task(
        {"type": "command", "command": [sys.executable, str(script)]}
    )
    passed, detail = await verify_task(command_only, _ctx("ok", task=command_only))
    assert passed and "checked T01 ok" in detail

    failing_task = _make_task({"type": "command", "command": ["definitely-not-a-real-binary"]})
    passed, detail = await verify_task(failing_task, _ctx("anything", task=failing_task))
    assert not passed
    assert "could not start" in detail


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeJudge:
    def __init__(self, content: str) -> None:
        self.content = content
        self.prompts: list[str] = []

    async def ainvoke(self, prompt: str) -> _FakeResponse:
        self.prompts.append(prompt)
        return _FakeResponse(self.content)


async def test_llm_judge_verifier() -> None:
    task = _make_task(
        {
            "type": "llm_judge",
            "rubric": "Mentions graphs.",
            "threshold": 0.8,
        }
    )
    judge = _FakeJudge('{"pass": true, "score": 0.9, "reason": "mentions graphs"}')
    passed, detail = await verify_task(task, _ctx("Graphs!", task=task), judge_model=judge)
    assert passed
    assert "mentions graphs" in detail
    assert "Mentions graphs." in judge.prompts[0]

    low = _FakeJudge('{"pass": true, "score": 0.5, "reason": "weak"}')
    passed, detail = await verify_task(task, _ctx("Graphs!", task=task), judge_model=low)
    assert not passed
    assert "weak" in detail

    missing = await verify_task(task, _ctx("Graphs!", task=task))
    assert missing[0] is False
    assert "no chat model" in missing[1]


async def test_setup_command_runs_and_reports_failures() -> None:
    output = await run_setup_command([sys.executable, "-c", "print('reset done')"])
    assert output.strip() == "reset done"

    with pytest.raises(RuntimeError, match="exited with code 3"):
        await run_setup_command([sys.executable, "-c", "import sys; sys.exit(3)"])


def test_generic_summary_contains_task_and_mode_rows() -> None:
    def result(task_id: str, mode: str, passed: bool) -> RunResult:
        return RunResult(
            task_id=task_id,
            tier="filter_agg",
            mode=mode,
            model="gemini-2.5-flash",
            passed=passed,
            verify_detail="ok" if passed else "missing text",
            input_tokens=100,
            output_tokens=20,
            total_tokens=120,
            estimated_cost_usd=0.01,
            llm_round_trips=2,
            tool_invocations=1,
            total_latency_ms=1000.0,
            llm_latency_ms=800.0,
            tool_or_sandbox_ms=200.0,
            failure_reason=None if passed else "wrong_answer",
            suite="demo-suite",
            upstream="https://example.test/mcp",
        )

    results = [
        result("T01", "conventional", True),
        result("T01", "codemode", False),
        result("T02", "conventional", True),
        result("T02", "codemode", True),
    ]
    summary = generate_generic_summary(results, "demo-suite")
    assert "# Generic MCP Benchmark Summary — demo-suite" in summary
    assert "https://example.test/mcp" in summary
    assert "| T01 | filter_agg | 1/1 | 0/1 |" in summary
    assert "missing text" in summary
    assert "Generated deterministically" in summary
