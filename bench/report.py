"""Deterministically build ``results/summary.md`` from ``results/raw.jsonl``."""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from bench.runner import RunResult
from bench.tasks import TASKS

MODE_LABELS: dict[str, str] = {
    "conventional": "Conventional",
    "codemode": "Code Mode",
}
MODE_ORDER = ("conventional", "codemode")
TIER_ORDER = ("filter_agg", "chained_crud", "batch_fanout", "cross_domain_error")
FAILURE_ORDER = ("max_turns", "wrong_answer", "sandbox_error", "schema_error")


def load_results(path: Path) -> list[RunResult]:
    if not path.exists():
        raise FileNotFoundError(
            f"Results file not found: {path}. Run `uv run python -m bench.runner` first."
        )
    results: list[RunResult] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            results.append(RunResult.model_validate(json.loads(line)))
        except Exception as exc:
            raise ValueError(f"Invalid result on line {line_number} of {path}: {exc}") from exc
    if not results:
        raise ValueError(f"No benchmark results found in {path}")
    return results


def _median(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


def _mean(values: list[float]) -> float:
    return float(statistics.fmean(values)) if values else 0.0


def _fmt_int(value: float) -> str:
    return f"{int(round(value)):,}"


def _fmt_float(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}"


def _fmt_pct(value: float) -> str:
    return f"{value:.1f}%"


def _delta_pct(conventional: float, codemode: float) -> str:
    if conventional == 0:
        if codemode == 0:
            return "0.0%"
        return "n/a"
    delta = (codemode - conventional) / conventional * 100.0
    sign = "+" if delta > 0 else ""
    return f"{sign}{delta:.1f}%"


def _mode_stats(results: list[RunResult], mode: str, total_tasks: int) -> dict[str, float]:
    subset = [r for r in results if r.mode == mode]
    passed = sum(1 for r in subset if r.passed)
    input_tokens = [float(r.input_tokens) for r in subset]
    output_tokens = [float(r.output_tokens) for r in subset]
    total_tokens = [float(r.total_tokens) for r in subset]
    round_trips = [float(r.llm_round_trips) for r in subset]
    latencies = [r.total_latency_ms / 1000.0 for r in subset]
    tool_calls = [float(r.tool_invocations) for r in subset]
    return {
        "runs": float(len(subset)),
        "passed": float(passed),
        "pass_rate": (passed / total_tasks * 100.0) if total_tasks else 0.0,
        "median_input": _median(input_tokens),
        "total_input": float(sum(input_tokens)),
        "median_output": _median(output_tokens),
        "total_output": float(sum(output_tokens)),
        "median_total_tokens": _median(total_tokens),
        "total_cost": float(sum(r.estimated_cost_usd for r in subset)),
        "avg_round_trips": _mean(round_trips),
        "max_round_trips": max(round_trips) if round_trips else 0.0,
        "median_latency_s": _median(latencies),
        "avg_tool_invocations": _mean(tool_calls),
        "total_tool_invocations": float(sum(tool_calls)),
    }


def _overall_table(
    by_mode: dict[str, dict[str, float]],
    total_tasks: int,
) -> list[str]:
    conv = by_mode["conventional"]
    code = by_mode["codemode"]
    rows: list[tuple[str, str, str, str]] = [
        (
            "Task Pass Rate",
            f"{int(conv['passed'])}/{total_tasks} ({_fmt_pct(conv['pass_rate'])})",
            f"{int(code['passed'])}/{total_tasks} ({_fmt_pct(code['pass_rate'])})",
            _delta_pct(conv["pass_rate"], code["pass_rate"]),
        ),
        (
            "Median Input Tokens",
            _fmt_int(conv["median_input"]),
            _fmt_int(code["median_input"]),
            _delta_pct(conv["median_input"], code["median_input"]),
        ),
        (
            "Total Input Tokens",
            _fmt_int(conv["total_input"]),
            _fmt_int(code["total_input"]),
            _delta_pct(conv["total_input"], code["total_input"]),
        ),
        (
            "Median Output Tokens",
            _fmt_int(conv["median_output"]),
            _fmt_int(code["median_output"]),
            _delta_pct(conv["median_output"], code["median_output"]),
        ),
        (
            "Total Output Tokens",
            _fmt_int(conv["total_output"]),
            _fmt_int(code["total_output"]),
            _delta_pct(conv["total_output"], code["total_output"]),
        ),
        (
            "Total Estimated Cost ($)",
            _fmt_float(conv["total_cost"], 4),
            _fmt_float(code["total_cost"], 4),
            _delta_pct(conv["total_cost"], code["total_cost"]),
        ),
        (
            "Avg LLM Round-Trips",
            _fmt_float(conv["avg_round_trips"], 2),
            _fmt_float(code["avg_round_trips"], 2),
            _delta_pct(conv["avg_round_trips"], code["avg_round_trips"]),
        ),
        (
            "Max LLM Round-Trips",
            _fmt_int(conv["max_round_trips"]),
            _fmt_int(code["max_round_trips"]),
            _delta_pct(conv["max_round_trips"], code["max_round_trips"]),
        ),
        (
            "Avg MCP Tool Calls",
            _fmt_float(conv["avg_tool_invocations"], 2),
            _fmt_float(code["avg_tool_invocations"], 2),
            _delta_pct(conv["avg_tool_invocations"], code["avg_tool_invocations"]),
        ),
        (
            "Median End-to-End Latency (s)",
            _fmt_float(conv["median_latency_s"], 2),
            _fmt_float(code["median_latency_s"], 2),
            _delta_pct(conv["median_latency_s"], code["median_latency_s"]),
        ),
    ]
    lines = [
        "| Metric | Conventional | Code Mode | Delta % (Code vs Conv) |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for metric, conv_value, code_value, delta in rows:
        lines.append(f"| {metric} | {conv_value} | {code_value} | {delta} |")
    return lines


def _tier_table(results: list[RunResult]) -> list[str]:
    lines = [
        "| Tier | Tasks | Conv Pass | Code Pass | Conv Median Total Tokens "
        "| Code Median Total Tokens | Token Delta % | Conv Median Latency (s) "
        "| Code Median Latency (s) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for tier in TIER_ORDER:
        lines_for_tier = [r for r in results if r.tier == tier]
        task_ids = sorted({r.task_id for r in lines_for_tier})
        task_count = len(task_ids)
        cells = [tier, str(task_count)]
        stats: dict[str, dict[str, float]] = {}
        for mode in MODE_ORDER:
            subset = [r for r in lines_for_tier if r.mode == mode]
            stats[mode] = {
                "passed": float(sum(1 for r in subset if r.passed)),
                "tokens": _median([float(r.total_tokens) for r in subset]),
                "latency": _median([r.total_latency_ms / 1000.0 for r in subset]),
            }
        conv = stats["conventional"]
        code = stats["codemode"]
        cells.extend(
            [
                f"{int(conv['passed'])}/{task_count}",
                f"{int(code['passed'])}/{task_count}",
                _fmt_int(conv["tokens"]),
                _fmt_int(code["tokens"]),
                _delta_pct(conv["tokens"], code["tokens"]),
                _fmt_float(conv["latency"], 2),
                _fmt_float(code["latency"], 2),
            ]
        )
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def _failure_table(results: list[RunResult]) -> list[str]:
    counts: dict[str, Counter[str]] = {mode: Counter() for mode in MODE_ORDER}
    for result in results:
        if result.passed:
            continue
        reason = result.failure_reason or "unknown"
        counts[result.mode][reason] += 1
    categories = list(FAILURE_ORDER)
    extra = sorted(
        {
            reason
            for mode_counts in counts.values()
            for reason in mode_counts
            if reason not in categories
        }
    )
    categories.extend(extra)
    lines = [
        "| Failure Category | Conventional | Code Mode | Total |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for category in categories:
        conv = counts["conventional"][category]
        code = counts["codemode"][category]
        lines.append(f"| {category} | {conv} | {code} | {conv + code} |")
    total_conv = sum(counts["conventional"].values())
    total_code = sum(counts["codemode"].values())
    lines.append(f"| **Total Failed** | **{total_conv}** | **{total_code}** | **{total_conv + total_code}** |")
    return lines


def _failed_runs_table(results: list[RunResult]) -> list[str]:
    failed = sorted(
        (r for r in results if not r.passed),
        key=lambda r: (
            r.task_id,
            MODE_ORDER.index(r.mode) if r.mode in MODE_ORDER else 99,
        ),
    )
    if not failed:
        return ["No failed runs."]
    lines = [
        "| Task | Tier | Mode | Failure Reason | Verification Detail |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for result in failed:
        detail = " ".join(result.verify_detail.split()).replace("|", "\\|")
        if len(detail) > 240:
            detail = detail[:237] + "..."
        lines.append(
            f"| {result.task_id} | {result.tier} | {MODE_LABELS[result.mode]} "
            f"| {result.failure_reason or 'unknown'} | {detail} |"
        )
    return lines


def _mermaid_chart(title: str, y_label: str, values: list[float]) -> list[str]:
    max_value = max(values) if values else 0.0
    upper = max_value * 1.1 if max_value > 0 else 1.0
    labels = ", ".join(f'"{MODE_LABELS.get(mode, mode)}"' for mode in MODE_ORDER)
    rendered = ", ".join(f"{value:.2f}" for value in values)
    return [
        "```mermaid",
        "xychart-beta",
        f'    title "{title}"',
        f"    x-axis [{labels}]",
        f'    y-axis "{y_label}" 0 --> {upper:.2f}',
        f"    bar [{rendered}]",
        "```",
    ]


def generate_summary(results: list[RunResult]) -> str:
    models = sorted({r.model for r in results})
    task_ids = sorted({r.task_id for r in results})
    total_tasks = len(task_ids)
    by_mode = {
        mode: _mode_stats(results, mode, total_tasks)
        for mode in MODE_ORDER
    }

    lines: list[str] = [
        "# Code-Mode MCP Benchmark Summary",
        "",
        "Generated deterministically from `results/raw.jsonl` "
        "(`uv run python -m bench.report`). Do not edit numbers by hand.",
        "",
        f"- **Models:** {', '.join(f'`{model}`' for model in models)}",
        f"- **Tasks covered:** {total_tasks} of {len(TASKS)} "
        f"({len(results)} total runs)",
    ]
    for model in models:
        model_results = [r for r in results if r.model == model]
        modes_present = sorted({r.mode for r in model_results})
        lines.append(
            f"- **{model}:** {len(model_results)} runs "
            f"({', '.join(MODE_LABELS[m] for m in modes_present)})"
        )
    lines.append("")

    lines.extend(["## Overall Summary", ""])
    if len(models) == 1:
        lines.extend(_overall_table(by_mode, total_tasks))
    else:
        lines.append(
            "Multiple models detected; overall table aggregates runs across models. "
            "Use per-model filtering in `raw.jsonl` for model-specific comparisons."
        )
        lines.append("")
        lines.extend(_overall_table(by_mode, total_tasks))
    lines.append("")

    lines.extend(["## Breakdown by Task Tier", ""])
    lines.extend(_tier_table(results))
    lines.append("")

    lines.extend(["## Failure Taxonomy", ""])
    lines.extend(_failure_table(results))
    lines.append("")

    lines.extend(["## Failed Runs", ""])
    lines.extend(_failed_runs_table(results))
    lines.append("")

    lines.extend(["## Visual Comparison", ""])
    lines.append("Median end-to-end latency (seconds) by mode:")
    lines.append("")
    lines.extend(
        _mermaid_chart(
            "Median End-to-End Latency (s)",
            "Seconds",
            [by_mode[mode]["median_latency_s"] for mode in MODE_ORDER],
        )
    )
    lines.append("")
    lines.append("Median total tokens by mode:")
    lines.append("")
    lines.extend(
        _mermaid_chart(
            "Median Total Tokens",
            "Tokens",
            [by_mode[mode]["median_total_tokens"] for mode in MODE_ORDER],
        )
    )
    lines.append("")
    return "\n".join(lines)


def write_summary(results: list[RunResult], out_path: Path) -> str:
    text = generate_summary(results)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    return text


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="results/raw.jsonl")
    parser.add_argument("--out", default="results/summary.md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    results = load_results(Path(args.input))
    write_summary(results, Path(args.out))
    print(f"Wrote {args.out} from {len(results)} run(s) in {args.input}")


if __name__ == "__main__":
    main()
