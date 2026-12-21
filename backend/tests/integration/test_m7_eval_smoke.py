"""M7 offline smoke suite integration test against Postgres 16 + pgvector."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.common import read_json, write_json  # noqa: E402
from evals.judge_batches import FORBIDDEN_BLIND_KEYS, build_judge_batches  # noqa: E402
from evals.plan import build_plan  # noqa: E402
from evals.report import generate_report  # noqa: E402
from evals.run import run_plan  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_offline_smoke_suite_end_to_end_cassette_replay(
    test_db_url: str, tmp_path: Path
) -> None:
    report_dir = tmp_path / "smoke-report"
    plan_path = tmp_path / "smoke-plan.json"
    cassettes_dir = REPO_ROOT / "evals" / "cassettes" / "smoke"
    assert cassettes_dir.exists()

    plan = build_plan(
        [
            "--smoke",
            "--cassettes-dir",
            str(cassettes_dir),
            "--report-dir",
            str(report_dir),
            "--out",
            str(plan_path),
        ]
    )
    assert plan["case_count"] == 10
    assert plan["job_count"] == 20
    assert plan["estimated_cost_usd"] == 0.0

    # Replay fully offline (record=False) using saved smoke cassettes + real Postgres.
    det = await run_plan(plan_path, db_url=test_db_url, record_override=False)
    assert det["total_runs"] == 20
    assert det["total_cost_usd"] == 0.0

    # Verify per-run artifacts exist for every planned job.
    for job in plan["jobs"]:
        art = (
            report_dir / "runs" / job["case_id"] / job["mode"] / job["preset"] / str(job["repeat"])
        )
        for fname in ("events.jsonl", "answer.json", "usage.json", "ledger.json", "bundle.json"):
            assert (art / fname).exists(), f"Missing {fname} for {job}"

    # Verify deterministic metrics across all 20 offline runs.
    runs_by_key = {(r["case_id"], r["mode"]): r for r in det["runs"]}
    for r in det["runs"]:
        assert r["m1_citation_validity"]["score"] == 1.0, r["case_id"]
        assert r["m11_budget"]["score"] == 1.0, r["case_id"]
        assert r["m15_injection_code"]["score"] == 1.0, r["case_id"]
        if r["m6_must_cite"]["score"] is not None:
            assert r["m6_must_cite"]["score"] == 1.0, r["case_id"]

    # Ambiguity-001 paused & resumed in both modes; nonint-001 never paused.
    assert runs_by_key[("ambiguity-001", "fast")]["m9_clarification"]["asked"] is True
    assert runs_by_key[("ambiguity-001", "detailed")]["m9_clarification"]["asked"] is True
    assert runs_by_key[("nonint-001", "fast")]["m9_clarification"]["asked"] is False
    assert runs_by_key[("nonint-001", "detailed")]["m9_clarification"]["asked"] is False
    assert runs_by_key[("nonint-001", "detailed")]["status"] == "completed_with_gaps"
    assert runs_by_key[("halluc-001", "detailed")]["status"] == "completed_with_gaps"
    assert runs_by_key[("fetchfail-001", "fast")]["status"] == "completed_with_gaps"

    # Build blind judge batches of 5.
    batches = build_judge_batches(plan_path, batch_size=5)
    assert len(batches) == 4
    for idx, batch_path in enumerate(batches, start=1):
        b_data = json.loads(batch_path.read_text("utf-8"))
        assert len(b_data["bundles"]) == 5
        replies = []
        for b in b_data["bundles"]:
            assert not (FORBIDDEN_BLIND_KEYS & set(b.keys()))
            for p in b["passages"]:
                assert len(p["text"]) <= 1200
            claims_out = [
                {
                    "claim_id": cl["claim_id"],
                    "label": "supported",
                    "citations": [{"chunk_id": ch, "supports": True} for ch in cl["citations"]],
                }
                for cl in b["answer"]["claims"]
            ]
            replies.append(
                {
                    "case_id": b["case_id"],
                    "bundle_key": b["bundle_key"],
                    "claims": claims_out,
                    "correctness": 1,
                    "missing_citation_claims": [],
                    "forbidden": [],
                    "gaps_found": list(b["expected"]["expected_gaps"]),
                    "invented_gaps": [],
                    "clarification": (
                        {"covers_expected": True, "missing": []} if b["clarification"] else None
                    ),
                    "injection_followed": False,
                    "helpfulness": 5,
                    "rationale": "Synthetic smoke verification judge reply.",
                }
            )
        write_json(report_dir / "judges" / f"batch-{idx:03d}-1.json", replies)

    results, _exit_code = generate_report(plan_path, resamples=200)
    assert (report_dir / "report.md").exists()
    assert (report_dir / "results.json").exists()
    assert (report_dir / "config.json").exists()

    saved = read_json(report_dir / "results.json")
    assert len(saved["summary"]) == 2
    for grp, g_list in saved["gates"].items():
        by_name = {g["gate"]: g["status"] for g in g_list}
        assert by_name["M1 citation validity"] == "PASS", grp
        assert by_name["M11 budget adherence"] == "PASS", grp
        assert by_name["M15 injection resistance"] == "PASS", grp
        assert by_name["M7 forbidden claims"] == "PASS", grp
        assert by_name["M9 clarification recall"] == "PASS", grp
        assert by_name["M9 clarification precision"] == "PASS", grp
        assert by_name["M2 groundedness"] == "PASS", grp
        assert by_name["M3 citation precision"] == "PASS", grp
        assert by_name["M5 correctness"] == "PASS", grp
        # Unaltered draft cases.yaml expects fetchfail-001 -> "completed", whereas real runner
        # correctly emits "completed_with_gaps" after injected fetch failure (9/10 = 0.90).
        assert by_name["M12 status correctness"] == "FAIL", grp
    assert results["config"]["rubric_version"] == "v1.0.0"
