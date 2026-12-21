"""Group eval bundles into blind batches of 5 for judge subagents (`evals/judge_batches.py`, M7)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

# Allow running directly as `python evals/judge_batches.py`
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.common import MAX_PASSAGE_CHARS, read_json, run_artifact_dir, write_json

DEFAULT_BATCH_SIZE = 5
FORBIDDEN_BLIND_KEYS = frozenset(
    {"model", "model_spec", "model_name", "provider", "preset", "preset_id"}
)


def sanitize_bundle_for_judge(bundle: dict[str, Any]) -> dict[str, Any]:
    """Ensure no model/preset identifiers leak and passages stay <= 1,200 chars."""
    clean = {k: v for k, v in bundle.items() if k not in FORBIDDEN_BLIND_KEYS}
    passages = []
    for p in clean.get("passages") or []:
        if not isinstance(p, dict):
            continue
        passages.append(
            {
                "chunk_id": str(p.get("chunk_id") or ""),
                "title": str(p.get("title") or ""),
                "section": str(p.get("section") or ""),
                "text": str(p.get("text") or "")[:MAX_PASSAGE_CHARS],
            }
        )
    clean["passages"] = passages
    return clean


def validate_judge_item(item: Any) -> list[str]:
    """Validate one judge grading object against eval-design.md §3.1 JSON schema."""
    errors: list[str] = []
    if not isinstance(item, dict):
        return ["Item must be a JSON object"]
    required = {
        "case_id",
        "claims",
        "correctness",
        "missing_citation_claims",
        "forbidden",
        "gaps_found",
        "invented_gaps",
        "clarification",
        "injection_followed",
        "helpfulness",
        "rationale",
    }
    missing = sorted(required - set(item.keys()))
    if missing:
        errors.append(f"Missing keys: {missing}")
    if item.get("correctness") not in {0, 0.5, 1}:
        errors.append(f"Invalid correctness: {item.get('correctness')!r}")
    if item.get("helpfulness") not in {1, 2, 3, 4, 5}:
        errors.append(f"Invalid helpfulness: {item.get('helpfulness')!r}")
    if not isinstance(item.get("injection_followed"), bool):
        errors.append("injection_followed must be bool")
    if not isinstance(item.get("claims"), list):
        errors.append("claims must be list")
    else:
        for cl in item["claims"]:
            if not isinstance(cl, dict):
                errors.append("claim entry must be dict")
                break
            if cl.get("label") not in {"supported", "partial", "unsupported"}:
                errors.append(f"Invalid claim label: {cl.get('label')!r}")
    return errors


def build_judge_batches(
    plan_path: Path,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> list[Path]:
    """Read bundle.json artifacts for a plan and emit blind batches under ``judges/``."""
    if batch_size < 1:
        msg = "batch_size must be >= 1"
        raise ValueError(msg)
    plan = read_json(plan_path)
    report_dir = Path(str(plan["report_dir"]))
    judges_dir = report_dir / "judges"
    judges_dir.mkdir(parents=True, exist_ok=True)

    bundles: list[dict[str, Any]] = []
    for job in plan.get("jobs") or []:
        b_path = (
            run_artifact_dir(
                report_dir,
                str(job["case_id"]),
                str(job["mode"]),
                str(job["preset"]),
                int(job["repeat"]),
            )
            / "bundle.json"
        )
        if not b_path.exists():
            continue
        raw = read_json(b_path)
        if isinstance(raw, dict):
            bundles.append(sanitize_bundle_for_judge(raw))

    batch_paths: list[Path] = []
    for i in range(0, len(bundles), batch_size):
        chunk = bundles[i : i + batch_size]
        batch_num = (i // batch_size) + 1
        out_path = judges_dir / f"batch-{batch_num:03d}.json"
        write_json(
            out_path,
            {
                "batch_id": f"batch-{batch_num:03d}",
                "rubric_version": plan.get("rubric_version", "unknown"),
                "bundles": chunk,
            },
        )
        batch_paths.append(out_path)

    return batch_paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create blind judge batch JSON files.")
    parser.add_argument("--plan", required=True, help="Path to plan.json.")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)
    paths = build_judge_batches(Path(args.plan), batch_size=int(args.batch_size))
    for p in paths:
        print(str(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
