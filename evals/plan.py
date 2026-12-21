"""Plan builder for WikiWooWoo evals (`evals/plan.py`, M7)."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Allow running directly as `python evals/plan.py`
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.common import (
    CASES_DIR,
    CASSETTES_DIR,
    DEFAULT_BASELINE_POINTER,
    REPORTS_DIR,
    get_git_sha,
    load_dataset,
    load_rubric_version,
    utc_now_iso,
    write_json,
)

# Conservative per-run cost estimates (USD) for live pipeline planning.
EST_COST_PER_RUN_USD: dict[str, float] = {
    "fast": 0.03,
    "detailed": 0.12,
}

DEFAULT_PRESETS: dict[str, str] = {
    "fast": "fast-p6-v1",
    "detailed": "detailed-p6-v1",
}


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def resolve_network_mode(
    case: dict[str, Any], force_offline: bool, force_live: bool, cassettes_dir: Path
) -> str:
    """Offline vs live per D-59: regression cases replay offline, but only if recorded."""
    if force_offline:
        return "offline"
    if force_live or "regression" not in (case.get("suites") or []):
        return "live"
    recorded = any((cassettes_dir / "llm").glob(f"{case['id']}__*.json"))
    return "offline" if recorded else "live"


def build_plan(argv: list[str] | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description="Build an eval execution plan.")
    parser.add_argument("--suite", default=None, help="Comma-separated primary suites.")
    parser.add_argument("--tags", default=None, help="Comma-separated suite tags (e.g. smoke).")
    parser.add_argument("--cases", default=None, help="Comma-separated explicit case IDs.")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Shortcut: --tags smoke --judges 1 --offline",
    )
    parser.add_argument("--modes", default="fast,detailed", help="Comma-separated modes.")
    parser.add_argument("--presets", default=None, help="Comma-separated preset IDs.")
    parser.add_argument("--models", default=None, help="Ad-hoc stage=model overrides.")
    parser.add_argument("--repeat", type=int, default=1, help="Repeats per case x mode x preset.")
    parser.add_argument("--judges", type=int, default=3, help="Judge subagents per batch.")
    parser.add_argument("--offline", action="store_true", help="Replay cassettes offline.")
    parser.add_argument("--live", action="store_true", help="Call live Wikipedia and LLMs.")
    parser.add_argument("--baseline", default=None, help="Baseline report directory path.")
    parser.add_argument(
        "--max-cost", type=float, default=5.00, help="Abort if estimate exceeds USD."
    )
    parser.add_argument("--experiment", default=None, help="Experiment ID (E1..E7).")
    parser.add_argument("--no-judge", action="store_true", help="Deterministic metrics only.")
    parser.add_argument("--tag-baseline", action="store_true", help="Mark report as new baseline.")
    parser.add_argument("--label", default=None, help="Report label suffix.")
    parser.add_argument("--cases-dir", default=str(CASES_DIR), help="Directory of eval case YAMLs.")
    parser.add_argument("--cassettes-dir", default=None, help="Cassette root directory.")
    parser.add_argument("--report-dir", default=None, help="Explicit output report directory.")
    parser.add_argument("--out", default=None, help="Write plan JSON to this path.")
    args = parser.parse_args(argv)

    if args.offline and args.live:
        parser.error("Cannot pass both --offline and --live.")
    if args.repeat < 1:
        parser.error("--repeat must be >= 1.")
    if args.judges < 1:
        parser.error("--judges must be >= 1.")

    tags = _split_csv(args.tags)
    suites = _split_csv(args.suite)
    case_ids = _split_csv(args.cases)
    modes = _split_csv(args.modes) or ["fast", "detailed"]
    presets_override = _split_csv(args.presets)
    force_offline = bool(args.offline)
    force_live = bool(args.live)
    judges = int(args.judges)

    if args.smoke:
        if "smoke" not in tags:
            tags.append("smoke")
        judges = 1
        if not force_live:
            force_offline = True

    model_overrides: dict[str, str] = {}
    for pair in _split_csv(args.models):
        if "=" not in pair:
            parser.error(f"Invalid --models entry (expected stage=model): {pair}")
        stage, model = pair.split("=", 1)
        model_overrides[stage.strip()] = model.strip()
    if model_overrides:
        if force_offline:
            parser.error("--models needs live runs; offline replays recorded answers.")
        force_live = True

    default_cassette_root = CASSETTES_DIR / "smoke" if args.smoke else CASSETTES_DIR
    cassettes_dir = Path(args.cassettes_dir) if args.cassettes_dir else default_cassette_root

    dataset = load_dataset(Path(args.cases_dir))
    selected: list[dict[str, Any]] = []
    for case in dataset.cases:
        c_suites = case.get("suites") or []
        primary = c_suites[0] if c_suites else ""
        if case_ids and case["id"] not in case_ids:
            continue
        if suites and primary not in suites:
            continue
        if tags and not any(t in c_suites for t in tags):
            continue
        selected.append(case)

    if not selected:
        msg = "No eval cases matched the requested filters."
        raise SystemExit(msg)

    jobs: list[dict[str, Any]] = []
    est_cost = 0.0
    for case in selected:
        case_modes = [m for m in modes if m in (case.get("modes") or ["fast", "detailed"])]
        net_mode = resolve_network_mode(case, force_offline, force_live, cassettes_dir)
        for mode in case_modes:
            mode_presets = presets_override or [DEFAULT_PRESETS.get(mode, f"{mode}-default")]
            for preset in mode_presets:
                for rep in range(1, args.repeat + 1):
                    run_est = 0.0 if net_mode == "offline" else EST_COST_PER_RUN_USD.get(mode, 0.08)
                    est_cost += run_est
                    jobs.append(
                        {
                            "case_id": case["id"],
                            "mode": mode,
                            "preset": preset,
                            "repeat": rep,
                            "network_mode": net_mode,
                            "estimated_cost_usd": round(run_est, 6),
                        }
                    )

    est_cost = round(est_cost, 4)
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    label = args.label or ("smoke" if args.smoke else (args.experiment or "eval"))
    report_dir = (
        Path(args.report_dir) if args.report_dir else (REPORTS_DIR / f"{timestamp}-{label}")
    )
    baseline_dir: str | None = args.baseline
    if baseline_dir is None and DEFAULT_BASELINE_POINTER.exists():
        candidate = DEFAULT_BASELINE_POINTER.read_text(encoding="utf-8").strip()
        if candidate:
            baseline_dir = candidate
    if baseline_dir and not (Path(baseline_dir) / "results.json").exists():
        parser.error(f"Baseline has no results.json: {baseline_dir}")

    plan: dict[str, Any] = {
        "created_at": utc_now_iso(),
        "label": label,
        "git_sha": get_git_sha(),
        "dataset_version": dataset.version,
        "rubric_version": load_rubric_version(),
        "cases_dir": str(Path(args.cases_dir)),
        "cassettes_dir": str(cassettes_dir),
        "report_dir": str(report_dir),
        "baseline_dir": baseline_dir,
        "args": {
            "suite": suites,
            "tags": tags,
            "cases": case_ids,
            "smoke": bool(args.smoke),
            "modes": modes,
            "presets": presets_override,
            "model_overrides": model_overrides,
            "repeat": int(args.repeat),
            "judges": judges,
            "offline": force_offline,
            "live": force_live,
            "max_cost": float(args.max_cost),
            "experiment": args.experiment,
            "no_judge": bool(args.no_judge),
            "tag_baseline": bool(args.tag_baseline),
        },
        "case_count": len(selected),
        "job_count": len(jobs),
        "estimated_cost_usd": est_cost,
        "jobs": jobs,
        "cases": selected,
    }

    if est_cost > float(args.max_cost):
        msg = (
            f"ABORT: Estimated pipeline cost ${est_cost:.2f} exceeds "
            f"--max-cost ${float(args.max_cost):.2f} ({len(jobs)} jobs)."
        )
        print(msg, file=sys.stderr)
        sys.exit(2)

    if args.out:
        write_json(Path(args.out), plan)
    return plan


def main(argv: list[str] | None = None) -> int:
    plan = build_plan(argv)
    import json

    sys.stdout.write(json.dumps(plan, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
