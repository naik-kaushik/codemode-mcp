"""Generic benchmark task suites and verifiers for any MCP server.

The original benchmark (``bench/tasks.py``) is hardwired to the bundled mock
CRM server and SQLite fixture. This module lets you benchmark *any* MCP server
by describing tasks in a small portable suite file (JSON, TOML, or YAML)::

    {
      "name": "langgraph-docs",
      "upstream_url": "https://gitmcp.io/langchain-ai/langgraph",
      "tasks": [
        {
          "id": "T01",
          "tier": "docs_qa",
          "prompt": "How do you define a StateGraph?",
          "verify": {"type": "contains", "values": ["StateGraph", "add_node"]}
        }
      ]
    }

Supporting verifiers: ``contains``, ``regex``, ``equals``, ``json``,
``tool_calls``, ``command``, ``llm_judge``, ``all_of``, ``any_of`` and ``not``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bench.tasks import parse_final_answer

VERIFIER_TYPES = {
    "contains",
    "regex",
    "equals",
    "json",
    "tool_calls",
    "command",
    "llm_judge",
    "all_of",
    "any_of",
    "not",
}

_REGEX_FLAGS = {
    "i": re.IGNORECASE,
    "m": re.MULTILINE,
    "s": re.DOTALL,
    "x": re.VERBOSE,
}


class TaskSpec(BaseModel):
    """One benchmark task defined in a generic suite file."""

    model_config = ConfigDict(extra="forbid")

    id: str
    prompt: str
    verify: dict[str, Any]
    tier: str = "generic"
    max_turns: int | None = Field(default=None, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> TaskSpec:
        if not self.id.strip():
            raise ValueError("Task id must not be empty")
        if not self.prompt.strip():
            raise ValueError(f"Task {self.id!r} has an empty prompt")
        validate_verifier(self.verify, task_id=self.id)
        return self


def _as_command(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return list(value)
    raise ValueError("Command must be a string or a list of strings")


class SuiteSpec(BaseModel):
    """A portable benchmark suite that can target any stdio or HTTP MCP server."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    upstream: str | None = None
    upstream_url: str | None = None
    upstream_command: list[str] | str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    system_prompt: str | None = None
    codemode_system_prompt: str | None = None
    setup: list[str] | str | None = None
    setup_timeout: float = Field(default=60.0, gt=0)
    tasks: list[TaskSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate(self) -> SuiteSpec:
        if not self.name.strip():
            raise ValueError("Suite name must not be empty")
        ids = [task.id for task in self.tasks]
        duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
        if duplicates:
            raise ValueError(f"Duplicate task IDs: {duplicates}")
        if self.upstream and (self.upstream_url or self.upstream_command):
            raise ValueError(
                "Use either 'upstream' or 'upstream_url'/'upstream_command', not both"
            )
        if self.upstream_url and self.upstream_command:
            raise ValueError("Provide at most one of 'upstream_url' or 'upstream_command'")
        return self

    def resolve_upstream(self) -> tuple[str | None, list[str] | None]:
        """Return ``(url, command)`` for the suite-level upstream setting."""
        if self.upstream_url:
            return self.upstream_url, None
        command = _as_command(self.upstream_command)
        if command:
            return None, command
        if self.upstream:
            if self.upstream.startswith(("http://", "https://")):
                return self.upstream, None
            command = _as_command(self.upstream)
            if command:
                return None, command
        return None, None

    def resolve_setup(self) -> list[str] | None:
        return _as_command(self.setup)


def load_suite(path: Path | str) -> SuiteSpec:
    """Load a suite file from JSON, TOML, or YAML."""
    suite_path = Path(path)
    if not suite_path.exists():
        raise FileNotFoundError(f"Suite file not found: {suite_path}")
    suffix = suite_path.suffix.lower()
    text = suite_path.read_text(encoding="utf-8")
    if suffix == ".json":
        raw = json.loads(text)
    elif suffix == ".toml":
        raw = tomllib.loads(text)
    elif suffix in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ValueError(
                "YAML suites require PyYAML; install it or use JSON/TOML"
            ) from exc
        raw = yaml.safe_load(text)
    else:
        raise ValueError(
            f"Unsupported suite format {suffix!r}; use .json, .toml, .yaml, or .yml"
        )
    if not isinstance(raw, dict):
        raise ValueError("Suite file must contain a mapping at the top level")
    return SuiteSpec.model_validate(raw)


# ---------------------------------------------------------------------------
# Suite-level setup command
# ---------------------------------------------------------------------------


async def run_setup_command(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 60.0,
    cwd: Path | None = None,
) -> str:
    """Run the suite setup/reset command and return its combined output."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, **(env or {})},
        cwd=str(cwd) if cwd else None,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError as exc:
        process.kill()
        await process.wait()
        raise RuntimeError(f"Setup command timed out after {timeout:g}s") from exc
    output = (stdout or b"").decode("utf-8", errors="replace")
    if process.returncode != 0:
        raise RuntimeError(
            f"Setup command exited with code {process.returncode}: {output.strip()}"
        )
    return output


# ---------------------------------------------------------------------------
# Verifier validation
# ---------------------------------------------------------------------------


def validate_verifier(spec: Any, *, task_id: str = "") -> None:
    """Validate a verifier spec, raising ``ValueError`` with a clear message."""
    prefix = f"Task {task_id!r}: " if task_id else ""
    if not isinstance(spec, dict):
        raise ValueError(f"{prefix}verifier must be an object")
    kind = spec.get("type")
    if kind not in VERIFIER_TYPES:
        raise ValueError(
            f"{prefix}unknown verifier type {kind!r}; expected one of "
            f"{', '.join(sorted(VERIFIER_TYPES))}"
        )
    if kind == "contains":
        values = spec.get("values")
        value = spec.get("value")
        if value is None and values is None:
            raise ValueError(f"{prefix}'contains' requires 'value' or 'values'")
        if values is not None and (
            not isinstance(values, list)
            or not values
            or not all(isinstance(item, str) and item for item in values)
        ):
            raise ValueError(f"{prefix}'values' must be a non-empty list of strings")
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{prefix}'value' must be a non-empty string")
    elif kind == "regex":
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{prefix}'regex' requires a non-empty 'pattern'")
        flags = spec.get("flags", "")
        if isinstance(flags, list):
            flags = "".join(flags)
        if not isinstance(flags, str) or any(flag not in _REGEX_FLAGS for flag in flags):
            raise ValueError(f"{prefix}'flags' must only contain i, m, s, x")
        try:
            re.compile(pattern, _compile_flags(flags))
        except re.error as exc:
            raise ValueError(f"{prefix}invalid regex: {exc}") from exc
    elif kind == "equals":
        if not isinstance(spec.get("value"), str):
            raise ValueError(f"{prefix}'equals' requires a string 'value'")
    elif kind == "json":
        if "equals" not in spec and "subset" not in spec:
            raise ValueError(f"{prefix}'json' requires 'equals' or 'subset'")
    elif kind == "tool_calls":
        known = {"type", "any_of", "all_of", "none_of", "min_calls", "max_calls"}
        unknown = sorted(set(spec) - known)
        if unknown:
            raise ValueError(f"{prefix}unknown 'tool_calls' keys: {unknown}")
        for key in ("any_of", "all_of", "none_of"):
            names = spec.get(key)
            if names is not None and (
                not isinstance(names, list)
                or not all(isinstance(name, str) and name for name in names)
            ):
                raise ValueError(f"{prefix}'{key}' must be a list of tool names")
        for key in ("min_calls", "max_calls"):
            count = spec.get(key)
            if count is not None and (
                not isinstance(count, int) or isinstance(count, bool) or count < 0
            ):
                raise ValueError(f"{prefix}'{key}' must be a non-negative integer")
        if not any(key in spec for key in ("any_of", "all_of", "none_of", "min_calls", "max_calls")):
            raise ValueError(
                f"{prefix}'tool_calls' requires at least one criterion "
                "(any_of, all_of, none_of, min_calls, max_calls)"
            )
    elif kind == "command":
        command = spec.get("command")
        try:
            resolved = _as_command(command)
        except ValueError as exc:
            raise ValueError(f"{prefix}{exc}") from exc
        if not resolved:
            raise ValueError(f"{prefix}'command' verifier requires a non-empty command")
        timeout = spec.get("timeout", 30.0)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError(f"{prefix}'timeout' must be a positive number")
        env = spec.get("env")
        if env is not None and not isinstance(env, dict):
            raise ValueError(f"{prefix}'env' must be an object")
    elif kind == "llm_judge":
        rubric = spec.get("rubric")
        if not isinstance(rubric, str) or not rubric.strip():
            raise ValueError(f"{prefix}'llm_judge' requires a non-empty 'rubric'")
        threshold = spec.get("threshold")
        if threshold is not None and (
            not isinstance(threshold, (int, float))
            or isinstance(threshold, bool)
            or not 0 <= threshold <= 1
        ):
            raise ValueError(f"{prefix}'threshold' must be between 0 and 1")
    elif kind in {"all_of", "any_of"}:
        checks = spec.get("checks")
        if not isinstance(checks, list) or not checks:
            raise ValueError(f"{prefix}'{kind}' requires a non-empty 'checks' list")
        for check in checks:
            validate_verifier(check, task_id=task_id)
    elif kind == "not":
        if "check" not in spec:
            raise ValueError(f"{prefix}'not' requires a 'check' verifier")
        validate_verifier(spec["check"], task_id=task_id)

def _compile_flags(flags: str | list[str] | None) -> int:
    if flags is None:
        return 0
    if isinstance(flags, list):
        flags = "".join(flags)
    combined = 0
    for flag in flags:
        combined |= _REGEX_FLAGS.get(flag, 0)
    return combined


# ---------------------------------------------------------------------------
# Verifier execution
# ---------------------------------------------------------------------------


@dataclass
class VerificationContext:
    """Everything a verifier may inspect about one benchmark run."""

    task: TaskSpec
    mode: str
    final_answer: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    suite_name: str = ""

    @property
    def tool_names(self) -> list[str]:
        names: list[str] = []
        for call in self.tool_calls:
            name = call.get("tool") or call.get("name")
            if isinstance(name, str):
                names.append(name)
        return names


def _json_subset_match(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            key in actual and _json_subset_match(value, actual[key])
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return False
        return all(
            _json_subset_match(exp_item, act_item)
            for exp_item, act_item in zip(expected, actual, strict=True)
        )
    if (
        isinstance(expected, (int, float))
        and not isinstance(expected, bool)
        and isinstance(actual, (int, float))
        and not isinstance(actual, bool)
    ):
        return float(expected) == float(actual)
    return expected == actual


def _snip(text: str, limit: int = 300) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


async def verify_task(
    task: TaskSpec,
    context: VerificationContext,
    *,
    judge_model: Any | None = None,
) -> tuple[bool, str]:
    """Run a task's verifier and return ``(passed, detail)``."""
    return await _verify_spec(
        task.verify,
        context,
        judge_model=judge_model,
        task=task,
    )


async def _verify_spec(
    spec: dict[str, Any],
    context: VerificationContext,
    *,
    judge_model: Any | None,
    task: TaskSpec,
) -> tuple[bool, str]:
    kind = spec["type"]
    answer = context.final_answer or ""

    if kind == "contains":
        ignore_case = bool(spec.get("ignore_case", True))
        values = list(spec.get("values") or [])
        if spec.get("value") is not None:
            values.insert(0, spec["value"])
        haystack = answer.lower() if ignore_case else answer
        missing = [
            value
            for value in values
            if (value.lower() if ignore_case else value) not in haystack
        ]
        if missing:
            return False, f"Answer missing required text: {missing}"
        return True, f"Answer contains all {len(values)} required text item(s)"

    if kind == "regex":
        pattern = spec["pattern"]
        flags = _compile_flags(spec.get("flags"))
        match = re.search(pattern, answer, flags)
        if not match:
            return False, f"Answer did not match /{pattern}/ (got: {_snip(answer)!r})"
        return True, f"Answer matched /{pattern}/: {_snip(match.group(0))!r}"

    if kind == "equals":
        expected = spec["value"]
        strip = bool(spec.get("strip", True))
        actual = answer.strip() if strip else answer
        if strip:
            expected = expected.strip()
        if actual != expected:
            return False, f"Expected {expected!r}, got {_snip(answer)!r}"
        return True, "Answer matched exactly"

    if kind == "json":
        try:
            parsed = parse_final_answer(answer)
        except ValueError as exc:
            return False, f"Could not parse JSON answer: {exc}"
        if "equals" in spec:
            if parsed != spec["equals"]:
                return False, f"JSON answer mismatch: got {_snip(json.dumps(parsed))}"
            return True, "JSON answer matched exactly"
        if not _json_subset_match(spec["subset"], parsed):
            return False, (
                f"JSON answer missing expected subset: "
                f"{_snip(json.dumps(spec['subset']))}"
            )
        return True, "JSON answer matched expected subset"

    if kind == "tool_calls":
        names = context.tool_names
        problems: list[str] = []
        if "any_of" in spec and not any(name in names for name in spec["any_of"]):
            problems.append(f"expected at least one of {spec['any_of']}")
        if "all_of" in spec:
            missing = [name for name in spec["all_of"] if name not in names]
            if missing:
                problems.append(f"missing required tool call(s) {missing}")
        if "none_of" in spec:
            forbidden = sorted({name for name in names if name in spec["none_of"]})
            if forbidden:
                problems.append(f"forbidden tool call(s) {forbidden}")
        if "min_calls" in spec and len(names) < spec["min_calls"]:
            problems.append(f"made {len(names)} call(s), expected >= {spec['min_calls']}")
        if "max_calls" in spec and len(names) > spec["max_calls"]:
            problems.append(f"made {len(names)} call(s), expected <= {spec['max_calls']}")
        if problems:
            return False, "; ".join(problems)
        return True, f"Tool call requirements satisfied ({len(names)} call(s))"

    if kind == "command":
        return await _verify_command(spec, context)

    if kind == "llm_judge":
        if judge_model is None:
            return False, "LLM judge requested but no chat model is available"
        return await _verify_llm_judge(spec, context, task, judge_model)

    if kind in {"all_of", "any_of"}:
        checks = spec["checks"]
        results: list[tuple[bool, str]] = []
        for index, check in enumerate(checks):
            passed, detail = await _verify_spec(
                check,
                context,
                judge_model=judge_model,
                task=task,
            )
            results.append((passed, detail))
            if kind == "any_of" and passed:
                return True, f"Any-of check {index + 1} passed: {detail}"
        if kind == "all_of":
            failures = [
                f"#{index + 1}: {detail}"
                for index, (passed, detail) in enumerate(results)
                if not passed
            ]
            if failures:
                return False, "; ".join(failures)
            return True, f"All {len(checks)} checks passed"
        failures = [f"#{index + 1}: {detail}" for index, (_, detail) in enumerate(results)]
        return False, "; ".join(failures)

    if kind == "not":
        passed, detail = await _verify_spec(
            spec["check"],
            context,
            judge_model=judge_model,
            task=task,
        )
        if passed:
            return False, f"Negated check unexpectedly passed: {detail}"
        return True, f"Negated check failed as expected: {detail}"

    return False, f"Unsupported verifier type: {kind!r}"


async def _verify_command(
    spec: dict[str, Any],
    context: VerificationContext,
) -> tuple[bool, str]:
    command = _as_command(spec["command"])
    if not command:  # pragma: no cover - validated at load time
        return False, "Verifier command is empty"
    timeout = float(spec.get("timeout", 30.0))
    extra_env = {
        str(key): str(value) for key, value in (spec.get("env") or {}).items()
    }
    payload = {
        "task_id": context.task.id,
        "prompt": context.task.prompt,
        "mode": context.mode,
        "final_answer": context.final_answer,
        "tool_calls": context.tool_calls,
        "suite": context.suite_name,
        "metadata": context.task.metadata,
    }
    env = {
        **os.environ,
        **extra_env,
        "TASK_ID": context.task.id,
        "BENCH_MODE": context.mode,
        "BENCH_SUITE": context.suite_name,
    }
    cwd = spec.get("cwd")
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(cwd) if cwd else None,
        )
    except OSError as exc:
        return False, f"Verifier command could not start: {exc}"
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(json.dumps(payload).encode("utf-8")),
            timeout=timeout,
        )
    except TimeoutError:
        process.kill()
        await process.wait()
        return False, f"Verifier command timed out after {timeout:g}s"
    stdout_text = (stdout or b"").decode("utf-8", errors="replace").strip()
    stderr_text = (stderr or b"").decode("utf-8", errors="replace").strip()
    detail = stdout_text or stderr_text or f"exit code {process.returncode}"
    if process.returncode == 0:
        return True, _snip(detail, 500)
    return False, _snip(f"Verifier command failed: {detail}", 500)


async def _verify_llm_judge(
    spec: dict[str, Any],
    context: VerificationContext,
    task: TaskSpec,
    judge_model: Any,
) -> tuple[bool, str]:
    rubric = spec["rubric"]
    prompt = (
        "You are grading an AI agent's answer for a benchmark task.\n\n"
        f"Task prompt:\n{task.prompt}\n\n"
        f"Agent final answer:\n{context.final_answer or '(empty)'}\n\n"
        f"Grading rubric:\n{rubric}\n\n"
        "Return ONLY a JSON object with keys: "
        '{"pass": true|false, "score": <0.0-1.0>, "reason": "<short explanation>"}.'
    )
    try:
        response = await judge_model.ainvoke(prompt)
    except Exception as exc:  # noqa: BLE001 - judge failures are diagnostics
        return False, f"LLM judge failed: {type(exc).__name__}: {exc}"
    text = response.content if isinstance(response.content, str) else str(response.content)
    try:
        data = parse_final_answer(text)
    except ValueError:
        lowered = text.strip().lower()
        if lowered.startswith("pass") or lowered == "true":
            return True, _snip(text, 300)
        return False, f"LLM judge returned unparseable output: {_snip(text, 300)}"

    threshold = spec.get("threshold")
    score = data.get("score")
    verdict = data.get("pass")
    reason = str(data.get("reason") or "").strip() or "no reason given"
    if isinstance(verdict, bool):
        passed = verdict
    elif isinstance(score, (int, float)) and not isinstance(score, bool):
        passed = float(score) >= float(threshold if threshold is not None else 0.7)
    else:
        return False, f"LLM judge omitted pass/score: {_snip(text, 300)}"
    if isinstance(threshold, (int, float)) and isinstance(score, (int, float)) and not isinstance(score, bool):
        passed = passed and float(score) >= float(threshold)
    score_text = f" (score {float(score):.2f})" if isinstance(score, (int, float)) else ""
    return passed, f"LLM judge: {reason}{score_text}"


__all__ = [
    "SuiteSpec",
    "TaskSpec",
    "VerificationContext",
    "VERIFIER_TYPES",
    "load_suite",
    "run_setup_command",
    "validate_verifier",
    "verify_task",
]
