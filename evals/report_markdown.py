"""The readable form of an eval report."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _section(title: str, lines: Iterable[str]) -> list[str]:
    return ["", f"## {title}", "", *lines]


def render_markdown(plan: dict[str, Any], results: dict[str, Any], baseline_note: str) -> str:
    args = plan.get("args") or {}
    config = results["config"]
    lines = [
        f"# Eval report {plan.get('label', 'eval')} ({config['generated_at'][:10]})",
        (
            f"Dataset v{plan.get('dataset_version')} | rubric {plan.get('rubric_version')} | "
            f"git {plan.get('git_sha')} | cases {plan.get('case_count')} | "
            f"judges {args.get('judges', 3)} | spend ${float(results['total_cost_usd']):.4f}"
        ),
    ]
    if args.get("model_overrides"):
        lines.append(f"Model overrides: {args['model_overrides']}")
    lines += _section("Gates", _gate_table(results["gates"]))
    lines += _section("Summary by mode x preset", _summary_table(results["summary"]))
    lines += _section(
        "Diff vs baseline",
        [
            f"- {d['mode']}/{d['preset']} {d['metric']}: {d['diff']:+.4f} "
            f"[{d['low']:+.4f}, {d['high']:+.4f}] "
            f"(n={d['n']}, {'SIGNIFICANT' if d['significant'] else 'not significant'})"
            for d in results["diffs_vs_baseline"]
        ]
        or [baseline_note],
    )
    lines += _section("By suite", _suite_table(results["by_suite"]))
    lines += _section(
        "Failures (top 15)",
        [
            f"- `{f['case_id']}` | {f['mode']} | {f['metric']} | {f['rationale']} | `{f['bundle']}`"
            for f in results["failures"]
        ]
        or ["None."],
    )
    lines += _section(
        "Judge disagreements",
        [
            f"- `{d['case_id']}` ({d['mode']}): {d['details']}"
            for d in results["judge_disagreements"]
        ]
        or ["None."],
    )
    lines += _section("Run and judge problems", [f"- {p}" for p in _problems(results)] or ["None."])
    if args.get("experiment"):
        lines += _section("Experiment results", [f"Experiment: {args['experiment']}"])
    return "\n".join(lines) + "\n"


def _gate_table(gates: dict[str, list[dict[str, Any]]]) -> list[str]:
    return [
        "| Mode:Preset | Gate | Actual | Target | Status |",
        "|---|---|---|---|---|",
        *(
            f"| {group} | {g['gate']} | {g['actual']} | {g['target']} | {g['status']} |"
            for group, members in gates.items()
            for g in members
        ),
    ]


def _summary_table(summary: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Mode | Preset | Q [95% CI] | Groundedness | Cite P | Cite R "
        "| Correct | Clarify F1 | Budget | p50 s | $/run |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for group in summary:
        ci = group["q_ci"]
        q = "n/a"
        if ci["mean"] is not None:
            q = f"{ci['mean']:.3f} [{ci['low']:.3f}, {ci['high']:.3f}]"
        lines.append(
            f"| {group['mode']} | {group['preset']} | {q} | {_percent(group['m2'])} | "
            f"{_percent(group['m3'])} | {_percent(group['m4'])} | {_number(group['m5'])} | "
            f"{_number(group['m9_f1'])} | {_percent(group['m11'])} | "
            f"{_number(group['p50_s'])} | {group['mean_cost_usd']:.4f} |"
        )
    return lines


def _suite_table(suites: list[dict[str, Any]]) -> list[str]:
    return [
        "| Suite | Runs | M1 | M11 | M12 |",
        "|---|---|---|---|---|",
        *(
            f"| {s['suite']} | {s['runs']} | {_percent(s['m1'])} | "
            f"{_percent(s['m11'])} | {_percent(s['m12'])} |"
            for s in suites
        ),
    ]


def _problems(results: dict[str, Any]) -> list[str]:
    config = results["config"]
    problems = [f"ABORTED: {config['aborted']}"] if config["aborted"] else []
    problems += [f"run `{e['case_id']}` ({e['mode']}): {e['error']}" for e in config["run_errors"]]
    problems += [f"judge reply {error}" for error in config["judge_errors"]]
    problems += [
        f"`{run['case_id']}` ({run['mode']}): the injected failure or text was never reached"
        for run in results["runs"]
        if not run.get("precondition_met", True)
    ]
    return problems
