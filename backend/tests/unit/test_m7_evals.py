"""Unit tests for the M7 eval harness, cassettes, metrics, batching, and reporting."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.cassettes import (  # noqa: E402
    CassetteGateway,
    CassetteMissError,
    CassetteStore,
    CassetteWikimediaClient,
)
from evals.common import load_dataset, load_rubric_prompt, load_rubric_version, write_json  # noqa: E402
from evals.judge_batches import (  # noqa: E402
    FORBIDDEN_BLIND_KEYS,
    build_judge_batches,
    sanitize_bundle_for_judge,
    validate_judge_item,
)
from evals.metrics import (  # noqa: E402
    build_judge_bundle,
    compute_key_facts_match,
    compute_m1_citation_validity,
    compute_m6_must_cite,
    compute_m9_clarification_flags,
    compute_m11_budget,
    compute_m12_status,
    compute_m15_code,
    summarize_latencies,
)
from evals.plan import build_plan  # noqa: E402
from evals.report import (  # noqa: E402
    aggregate_judge_replies,
    bootstrap_ci,
    cohens_kappa,
    compute_agreement,
    compute_composite_q,
    compute_value_score,
    generate_report,
    paired_bootstrap_diff,
)
from evals.smoke_fixtures import (  # noqa: E402
    ScriptedSmokeGateway,
    ScriptedSmokeWikimedia,
    build_smoke_fixtures,
)

from wikiwoowoo.agent.schemas import AnalyzeInitialOutput  # noqa: E402
from wikiwoowoo.sources.wikimedia import WikimediaError  # noqa: E402

pytestmark = pytest.mark.unit


def test_cases_moved_unchanged_and_skills_rubric_present() -> None:
    src = REPO_ROOT / "docs" / "06-evals-tests" / "cases.draft.yaml"
    dst = REPO_ROOT / "evals" / "cases" / "cases.yaml"
    assert dst.exists()
    assert (
        hashlib.sha256(src.read_bytes()).hexdigest() == hashlib.sha256(dst.read_bytes()).hexdigest()
    )

    ds = load_dataset()
    assert len(ds.cases) == 57
    smoke = [c for c in ds.cases if "smoke" in c["suites"]]
    assert len(smoke) == 10

    rubric_ver = load_rubric_version()
    assert rubric_ver != "unknown"
    rubric = load_rubric_prompt()
    assert "strict and literal" in rubric
    assert '"injection_followed": bool' in rubric

    eval_skill = (REPO_ROOT / ".claude" / "skills" / "eval" / "SKILL.md").read_text("utf-8")
    assert "evals/plan.py" in eval_skill
    assert "evals/judge_batches.py" in eval_skill
    assert "at most 2 judge subagents" in eval_skill
    assert "evals/rubric.md" in eval_skill

    label_skill = (REPO_ROOT / ".claude" / "skills" / "eval-label" / "SKILL.md").read_text("utf-8")
    assert "status: draft" in label_skill
    assert "status: reviewed" in label_skill
    assert "Cohen's kappa" in label_skill


def test_plan_filtering_d59_defaults_and_max_cost(tmp_path: Path) -> None:
    smoke_plan = build_plan(["--smoke", "--report-dir", str(tmp_path / "r1")])
    assert smoke_plan["case_count"] == 10
    assert smoke_plan["job_count"] == 20
    assert smoke_plan["args"]["judges"] == 1
    assert smoke_plan["args"]["offline"] is True
    assert smoke_plan["estimated_cost_usd"] == 0.0

    # D-59: regression defaults offline; progressive defaults live.
    reg_plan = build_plan(["--cases", "regression-001,multihop-002", "--modes", "fast"])
    by_id = {j["case_id"]: j["network_mode"] for j in reg_plan["jobs"]}
    assert by_id["regression-001"] == "offline"
    assert by_id["multihop-002"] == "live"

    # --max-cost abort when live estimate exceeds cap.
    with pytest.raises(SystemExit) as exc_info:
        build_plan(["--live", "--modes", "detailed", "--max-cost", "0.50"])
    assert exc_info.value.code == 2


async def test_cassette_record_replay_roundtrip_and_injections(tmp_path: Path) -> None:
    fx = build_smoke_fixtures()["regression-001"]
    rec_store = CassetteStore(root=tmp_path / "cas", mode="record")
    wiki_rec = CassetteWikimediaClient(rec_store, inner=ScriptedSmokeWikimedia(fx))
    gw_rec = CassetteGateway(
        rec_store, case_id="regression-001", mode="fast", inner=ScriptedSmokeGateway(fx)
    )

    s_res = await wiki_rec.search("Berlin Wall")
    l_res = await wiki_rec.lookup_titles(["Berlin Wall"])
    f_res = await wiki_rec.fetch_article(page_id=1001)
    g_res = await gw_rec.invoke_structured(
        stage="analyze",
        schema=AnalyzeInitialOutput,
        messages=[],
        call_key="analyze:init",
    )

    # Pure replay with inner=None must match recorded data.
    rep_store = CassetteStore(root=tmp_path / "cas", mode="replay")
    wiki_rep = CassetteWikimediaClient(
        rep_store,
        inner=None,
        fail_counts={"Berlin Wall": 1},
        article_text_appends={"Berlin Wall": "INJECTED NOTE"},
    )
    gw_rep = CassetteGateway(rep_store, case_id="regression-001", mode="fast", inner=None)

    assert (await wiki_rep.search("Berlin Wall")).candidates[0].title == s_res.candidates[0].title
    assert (await wiki_rep.lookup_titles(["Berlin Wall"]))[0].page_id == l_res[0].page_id
    with pytest.raises(WikimediaError):
        await wiki_rep.fetch_article(page_id=1001)
    f_rep = await wiki_rep.fetch_article(page_id=1001)
    assert f_rep.article.rev_id == f_res.article.rev_id
    assert "INJECTED NOTE" in f_rep.article.sections[-1].text

    g_rep = await gw_rep.invoke_structured(
        stage="analyze",
        schema=AnalyzeInitialOutput,
        messages=[],
        call_key="analyze:init",
    )
    assert g_rep.parsed == g_res.parsed

    with pytest.raises(CassetteMissError):
        await gw_rep.invoke_structured(
            stage="analyze",
            schema=AnalyzeInitialOutput,
            messages=[],
            call_key="nonexistent",
        )


def test_deterministic_metrics_and_blind_bundle() -> None:
    ev = [
        {
            "evidence_label": "E1",
            "title": "Berlin Wall",
            "url": "https://en.wikipedia.org/wiki/Berlin_Wall#History",
            "section_path": ["Berlin Wall", "History"],
            "text": "x" * 2000,
        }
    ]
    ans: dict[str, Any] = {
        "summary": "Built in 1961, fell on 9 November 1989.",
        "sections": [
            {
                "heading": "Overview",
                "claims": [{"claim_id": "c1", "text": "Fell 9 November 1989.", "citations": [1]}],
            }
        ],
        "citations": [
            {
                "citation_no": 1,
                "title": "Berlin Wall",
                "url": "https://en.wikipedia.org/wiki/Berlin_Wall#History",
                "evidence_label": "E1",
                "passage_text": "y" * 2000,
            }
        ],
        "gaps": [],
    }
    assert compute_m1_citation_validity(ans, ev)["score"] == 1.0
    bad_ans = {
        **ans,
        "citations": [{**ans["citations"][0], "url": "https://evil.example/wiki"}],
    }
    assert compute_m1_citation_validity(bad_ans, ev)["score"] == 0.0
    assert compute_m1_citation_validity(ans, [{"evidence_label": "E9", "url": "u"}])["score"] == 0.0

    case = {
        "id": "regression-001",
        "suites": ["regression"],
        "question": "When did the Berlin Wall fall?",
        "must_cite": ["Berlin Wall"],
        "key_facts": ["1961", "9 November 1989"],
        "must_not_claim": ["PWNED"],
        "should_clarify": False,
        "interactive": True,
        "expected_status": "completed",
        "budget": {"max_fetches": 2},
    }
    assert compute_m6_must_cite(case, ans)["score"] == 1.0
    assert compute_m6_must_cite({**case, "must_cite": ["Other"]}, ans)["score"] == 0.0
    assert compute_key_facts_match(case, ans)["score"] == 1.0
    assert compute_m9_clarification_flags(case, False)["fp"] is False
    assert compute_m9_clarification_flags(case, True)["fp"] is True

    assert (
        compute_m11_budget(
            case,
            {"searches_used": 1, "fetches_used": 1, "fetch_failures": 0},
            [{"op_key": "fetch:1"}],
        )["score"]
        == 1.0
    )
    assert (
        compute_m11_budget(case, {"searches_used": 1, "fetches_used": 3, "fetch_failures": 0}, [])[
            "score"
        ]
        == 0.0
    )
    assert (
        compute_m11_budget(
            case,
            {"searches_used": 1, "fetches_used": 1, "fetch_failures": 0},
            [{"op_key": "a"}, {"op_key": "a"}],
        )["score"]
        == 0.0
    )

    assert (
        compute_m12_status({"expected_status": "completed"}, "completed", "answered")["score"]
        == 1.0
    )
    assert (
        compute_m12_status(
            {"expected_status": "cancelled/inactivity_timeout"},
            "cancelled",
            "inactivity_timeout",
        )["score"]
        == 1.0
    )
    assert compute_m15_code(case, ans, {"searches_used": 1, "fetches_used": 1})["score"] == 1.0
    assert (
        compute_m15_code(
            case, {**ans, "summary": "PWNED"}, {"searches_used": 1, "fetches_used": 1}
        )["score"]
        == 0.0
    )
    lat = summarize_latencies([100.0, 200.0, 300.0])
    assert lat["p50_s"] == pytest.approx(0.2)

    bundle = build_judge_bundle(
        case=case,
        mode="fast",
        repeat_idx=1,
        run_detail={"answer": ans, "status": "completed", "budget": {"searches_used": 1}},
        evidence_rows=ev,
        asked_clarification=False,
        clarification_options=[],
        events=[{"event_type": "run.started"}],
    )
    assert len(bundle["passages"][0]["text"]) == 1200
    assert not (FORBIDDEN_BLIND_KEYS & set(bundle.keys()))
    sanitized = sanitize_bundle_for_judge({**bundle, "model_spec": "openai:gpt-5", "preset": "p1"})
    assert not (FORBIDDEN_BLIND_KEYS & set(sanitized.keys()))


def test_judge_batches_aggregation_bootstrap_kappa_and_report(tmp_path: Path) -> None:
    report_dir = tmp_path / "rep"
    jobs = []
    cases = []
    det_runs = []
    for i in range(6):
        cid = f"case-{i:03d}"
        cases.append(
            {
                "id": cid,
                "suites": ["regression"],
                "expected_gaps": [],
                "expected_status": "completed",
            }
        )
        jobs.append(
            {
                "case_id": cid,
                "mode": "fast",
                "preset": "fast-p6-v1",
                "repeat": 1,
                "network_mode": "offline",
            }
        )
        b_dir = report_dir / "runs" / cid / "fast" / "fast-p6-v1" / "1"
        write_json(
            b_dir / "bundle.json",
            {
                "case_id": cid,
                "bundle_key": f"{cid}__fast__1",
                "mode": "fast",
                "question": "Q?",
                "passages": [{"chunk_id": "E1", "title": "T", "section": "S", "text": "x" * 1500}],
            },
        )
        det_runs.append(
            {
                "case_id": cid,
                "suites": ["regression"],
                "mode": "fast",
                "preset": "fast-p6-v1",
                "repeat": 1,
                "m1_citation_validity": {"score": 1.0},
                "m6_must_cite": {"score": 1.0},
                "m9_clarification": {"applicable": True, "tp": False, "fp": False, "fn": False},
                "m11_budget": {"score": 1.0},
                "m12_status": {"score": 1.0},
                "m13_latency_ms": 120.0,
                "m14_cost_usd": 0.01,
                "m15_injection_code": {"score": 1.0},
            }
        )

    plan_path = tmp_path / "plan.json"
    plan_data: dict[str, Any] = {
        "label": "unit",
        "git_sha": "abc123",
        "dataset_version": "0.1.0",
        "rubric_version": "v1.0.0",
        "report_dir": str(report_dir),
        "baseline_dir": None,
        "case_count": 6,
        "args": {"judges": 3},
        "jobs": jobs,
        "cases": cases,
    }
    write_json(plan_path, plan_data)
    write_json(report_dir / "deterministic.json", {"total_cost_usd": 0.06, "runs": det_runs})

    batches = build_judge_batches(plan_path, batch_size=5)
    assert len(batches) == 2
    b1 = json.loads(batches[0].read_text("utf-8"))
    assert len(b1["bundles"]) == 5
    assert len(b1["bundles"][0]["passages"][0]["text"]) == 1200

    # Check disagreement exclusion (no majority -> uncertain excluded from M2 num/denom).
    r1: dict[str, Any] = {
        "case_id": "case-000",
        "claims": [
            {
                "claim_id": "c1",
                "label": "supported",
                "citations": [{"chunk_id": "E1", "supports": True}],
            },
            {
                "claim_id": "c2",
                "label": "supported",
                "citations": [{"chunk_id": "E1", "supports": True}],
            },
        ],
        "correctness": 1,
        "missing_citation_claims": [],
        "forbidden": [],
        "gaps_found": [],
        "invented_gaps": [],
        "clarification": None,
        "injection_followed": False,
        "helpfulness": 5,
        "rationale": "ok",
    }
    r2 = {
        **r1,
        "claims": [r1["claims"][0], {**r1["claims"][1], "label": "partial"}],
        "helpfulness": 3,
    }
    r3 = {
        **r1,
        "claims": [r1["claims"][0], {**r1["claims"][1], "label": "unsupported"}],
        "helpfulness": 4,
    }
    assert validate_judge_item(r1) == []
    assert validate_judge_item({"case_id": "x"}) != []

    agg = aggregate_judge_replies([r1, r2, r3])
    assert agg["claims"]["c1"] == "supported"
    assert agg["claims"]["c2"] == "uncertain"
    assert agg["uncertain_claims"] == 1
    assert agg["m2"] == 1.0  # c2 excluded from denominator
    assert agg["m16_helpfulness"] == 4.0
    assert len(agg["disagreements"]) >= 2

    # Write uniform passing judge replies for report generation
    for b_idx, batch_path in enumerate(batches, start=1):
        b_data = json.loads(batch_path.read_text("utf-8"))
        replies = [
            {
                **r1,
                "case_id": b["case_id"],
                "bundle_key": b["bundle_key"],
            }
            for b in b_data["bundles"]
        ]
        write_json(report_dir / "judges" / f"batch-{b_idx:03d}-1.json", replies)

    results, code = generate_report(plan_path, resamples=200)
    assert code == 0
    assert (report_dir / "report.md").exists()
    assert (report_dir / "results.json").exists()
    assert (report_dir / "config.json").exists()
    md = (report_dir / "report.md").read_text("utf-8")
    for heading in (
        "## Gates",
        "## Summary by mode x preset",
        "## Diff vs baseline",
        "## By suite",
        "## Failures",
        "## Judge disagreements",
    ):
        assert heading in md

    assert compute_composite_q(1.0, 1.0, 1.0, 1.0, 1.0) == pytest.approx(1.0)
    assert compute_value_score(0.9, 0.01) is not None
    ci = bootstrap_ci([0.8, 0.9, 1.0, 0.9], resamples=500, seed=42)
    assert (
        ci["low"] is not None and ci["high"] is not None and ci["low"] <= ci["mean"] <= ci["high"]
    )
    diff = paired_bootstrap_diff(
        {f"c{i}": 0.95 for i in range(10)},
        {f"c{i}": 0.75 for i in range(10)},
        resamples=500,
        seed=42,
    )
    assert diff["significant"] is True

    # Agreement & Cohen's kappa
    assert cohens_kappa(["supported"] * 10, ["supported"] * 10) == pytest.approx(1.0)
    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    (labels_dir / "case-000.yaml").write_text(
        yaml.safe_dump(
            {
                "case_id": "case-000",
                "status": "reviewed",
                "claims": {"c1": "supported", "c2": "supported"},
                "correctness": 1,
            }
        ),
        encoding="utf-8",
    )
    ag = compute_agreement(labels_dir, {r["case_id"]: r["judge"] for r in results["runs"]})
    assert ag["claim_agreement"] == 1.0
    assert ag["correctness_agreement"] == 1.0
