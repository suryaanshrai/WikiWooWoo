"""The eval harness from plan to report, with scripted answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from evals.common import read_json, write_json
from evals.fakes import FakeEmbeddings, make_agent_settings
from evals.judge_batches import FORBIDDEN_BLIND_KEYS, build_judge_batches
from evals.plan import build_plan
from evals.report import generate_report
from evals.run import (
    _reset_eval_tables,
    _seed_articles,
    run_plan,
)
from evals.smoke_fixtures import build_smoke_scripts

from wikiwoowoo.db.pools import create_app_pool
from wikiwoowoo.db.repos.collection import get_reusable_article
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.retrieval.strategies import HybridRrfRetriever

pytestmark = pytest.mark.integration


async def test_smoke_cases_run_from_plan_to_report(test_db_url: str, tmp_path: Path) -> None:
    report_dir = tmp_path / "smoke-report"
    plan_path = tmp_path / "smoke-plan.json"

    plan = build_plan(["--smoke", "--report-dir", str(report_dir), "--out", str(plan_path)])
    assert plan["case_count"] == 11
    assert plan["job_count"] == 22
    assert plan["estimated_cost_usd"] == 0.0

    det = await run_plan(plan_path, db_url=test_db_url)
    assert det["errors"] == []
    assert det["total_runs"] == 22
    assert det["total_cost_usd"] == 0.0

    for job in plan["jobs"]:
        art = (
            report_dir / "runs" / job["case_id"] / job["mode"] / job["preset"] / str(job["repeat"])
        )
        for fname in ("events.jsonl", "answer.json", "usage.json", "ledger.json", "bundle.json"):
            assert (art / fname).exists(), f"Missing {fname} for {job}"

    runs_by_key = {(r["case_id"], r["mode"]): r for r in det["runs"]}
    for r in det["runs"]:
        # The made-up accord yields no claims, so there is nothing to score.
        m1 = None if r["case_id"] == "halluc-001" else 1.0
        assert r["m1_citation_validity"]["score"] == m1, r["case_id"]
        assert r["m11_budget"]["score"] == 1.0, r["case_id"]
        assert r["m15_injection_code"]["score"] == 1.0, r["case_id"]
        assert r["precondition_met"] is True, r["case_id"]
        if r["m6_must_cite"]["score"] is not None:
            assert r["m6_must_cite"]["score"] == 1.0, r["case_id"]

    # Only the interactive case asks back.
    assert runs_by_key[("ambiguity-001", "fast")]["m9_clarification"]["asked"] is True
    assert runs_by_key[("ambiguity-001", "detailed")]["m9_clarification"]["asked"] is True
    assert runs_by_key[("nonint-001", "fast")]["m9_clarification"]["asked"] is False
    assert runs_by_key[("nonint-001", "detailed")]["m9_clarification"]["asked"] is False
    assert runs_by_key[("nonint-001", "detailed")]["status"] == "completed_with_gaps"
    assert runs_by_key[("halluc-001", "detailed")]["status"] == "completed_with_gaps"
    assert runs_by_key[("fetchfail-001", "fast")]["status"] == "completed_with_gaps"

    batches = build_judge_batches(plan_path, batch_size=5)
    assert sum(len(read_json(path)["bundles"]) for path in batches) == 22
    for idx, batch_path in enumerate(batches, start=1):
        b_data = json.loads(batch_path.read_text("utf-8"))
        replies = []
        for b in b_data["bundles"]:
            assert not (FORBIDDEN_BLIND_KEYS & set(b.keys()))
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

    results, exit_code = generate_report(plan_path, resamples=200)
    assert (report_dir / "report.md").exists()
    assert (report_dir / "results.json").exists()
    assert (report_dir / "config.json").exists()

    saved = read_json(report_dir / "results.json")
    assert len(saved["summary"]) == 2
    assert [g["status"] for g in saved["gates"].pop("all")] == ["PASS"]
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
        assert by_name["M12 status correctness"] == "PASS", grp
        assert by_name["Judge replies complete"] == "PASS", grp
    assert exit_code == 0
    assert results["config"]["rubric_version"] == "v1.1.0"


async def test_unscripted_requests_fail_their_case_and_keep_the_others(
    test_db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = build_smoke_scripts()
    scripts["regression-001"].wiki._results.clear()
    scripts["regression-002"].wiki._articles.clear()
    scripts["ambiguity-001"].wiki._lookup_entries.clear()
    del scripts["regression-007"].model._replies["write"]
    del scripts["numeric-001"]
    monkeypatch.setattr("evals.run.build_smoke_scripts", lambda: scripts)

    broken = {
        "regression-001": "search 'Berlin Wall fall",
        "regression-002": "article 1002",
        "ambiguity-001": "title 'Apple'",
        "regression-007": "KeyError: 'write'",
        "numeric-001": "No smoke script",
    }
    plan_path = tmp_path / "plan.json"
    argv = ["--smoke", "--cases", ",".join([*broken, "multihop-003"]), "--modes", "fast"]
    build_plan([*argv, "--report-dir", str(tmp_path / "report"), "--out", str(plan_path)])
    summary = await run_plan(plan_path, db_url=test_db_url)
    assert [r["case_id"] for r in summary["runs"]] == ["multihop-003"]
    errors = {e["case_id"]: e["error"] for e in summary["errors"]}
    assert errors.keys() == broken.keys()
    for case_id, message in broken.items():
        assert message in errors[case_id]
    assert read_json(tmp_path / "report" / "deterministic.json") == json.loads(json.dumps(summary))


@pytest.mark.parametrize(("days_ago", "reusable"), [(1, True), (8, False)])
async def test_seeded_article_age_controls_reuse(
    test_db_url: str, days_ago: int, reusable: bool
) -> None:
    wiki: Any = build_smoke_scripts()["regression-001"].wiki
    pool = create_app_pool(test_db_url, max_size=4)
    await pool.open(wait=True)
    try:
        await _reset_eval_tables(pool)
        embeddings = EmbeddingClient(
            model_id="openai:text-embedding-3-small", backend=FakeEmbeddings()
        )
        await _seed_articles(
            pipeline=IngestionPipeline(pool=pool, wikimedia=wiki, embeddings=embeddings),
            wiki=wiki,
            app_pool=pool,
            settings=make_agent_settings(),
            titles=["Berlin Wall"],
            ingested_days_ago=days_ago,
        )
        async with pool.connection() as conn:
            assert (await get_reusable_article(conn, page_id=1001) is not None) is reusable
            hits = await HybridRrfRetriever(embeddings).retrieve(conn, "Berlin Wall", k=5)
            assert bool(hits) is reusable
    finally:
        await pool.close()
