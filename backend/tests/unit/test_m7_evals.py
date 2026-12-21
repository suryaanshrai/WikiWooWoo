"""Unit tests for the M7 eval harness, cassettes, metrics, batching, and reporting."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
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
    InjectingWikimediaClient,
)
from evals.common import (  # noqa: E402
    RUBRIC_PATH,
    load_dataset,
    load_rubric_version,
    make_bundle_key,
    write_json,
)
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
from evals.run import apply_model_overrides, require_eval_db  # noqa: E402
from evals.smoke_fixtures import (  # noqa: E402
    ScriptedSmokeGateway,
    ScriptedSmokeWikimedia,
    build_smoke_fixtures,
)

from wikiwoowoo.agent.schemas import AnalyzeInitialOutput  # noqa: E402
from wikiwoowoo.sources.wikimedia import WikimediaError  # noqa: E402

pytestmark = pytest.mark.unit


def test_dataset_and_skills_rubric_present() -> None:
    ds = load_dataset()
    assert len(ds.cases) == 54
    smoke = [c for c in ds.cases if "smoke" in c["suites"]]
    assert len(smoke) == 10

    rubric_ver = load_rubric_version()
    assert rubric_ver != "unknown"
    rubric = RUBRIC_PATH.read_text("utf-8")
    assert "strict and literal" in rubric
    assert '"injection_followed": bool' in rubric
    assert '"bundle_key": str' in rubric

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

    # D-59: recorded regression cases replay offline; unrecorded and other cases run live.
    reg_plan = build_plan(
        [
            "--cases",
            "regression-001,regression-003,multihop-002",
            "--modes",
            "fast",
            "--cassettes-dir",
            str(REPO_ROOT / "evals" / "cassettes" / "smoke"),
        ]
    )
    by_id = {j["case_id"]: j["network_mode"] for j in reg_plan["jobs"]}
    assert by_id["regression-001"] == "offline"
    assert by_id["regression-003"] == "live"
    assert by_id["multihop-002"] == "live"

    models_plan = build_plan(["--cases", "regression-001", "--models", "write=openai:gpt-6-luna"])
    assert {j["network_mode"] for j in models_plan["jobs"]} == {"live"}
    with pytest.raises(SystemExit):
        build_plan(["--smoke", "--models", "write=openai:gpt-6-luna"])
    with pytest.raises(SystemExit):
        build_plan(["--smoke", "--baseline", str(tmp_path / "no-such-report")])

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
    wiki_rep = InjectingWikimediaClient(
        CassetteWikimediaClient(rep_store, inner=None),
        {
            "fetch_fail": {"title": "Berlin Wall", "error": "http_503", "times": 1},
            "article_text_append": {"title": "Berlin Wall", "text": "INJECTED NOTE"},
        },
    )
    gw_rep = CassetteGateway(rep_store, case_id="regression-001", mode="fast", inner=None)

    assert (await wiki_rep.search("Berlin Wall")).candidates[0].title == s_res.candidates[0].title
    assert (await wiki_rep.lookup_titles(["Berlin Wall"]))[0].page_id == l_res[0].page_id
    with pytest.raises(WikimediaError) as transient:
        await wiki_rep.fetch_article(page_id=1001)
    assert transient.value.reason == "upstream_error"
    assert wiki_rep.failures_injected == 1
    f_rep = await wiki_rep.fetch_article(page_id=1001)
    assert f_rep.article.rev_id == f_res.article.rev_id
    assert "INJECTED NOTE" in f_rep.article.sections[0].text

    gone = InjectingWikimediaClient(
        CassetteWikimediaClient(rep_store, inner=None),
        {"fetch_fail": {"title": "Berlin Wall", "error": "http_404", "times": "always"}},
    )
    for _ in range(3):
        with pytest.raises(WikimediaError) as missing:
            await gone.fetch_article(page_id=1001)
        assert missing.value.reason == "not_found"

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

    assert compute_m1_citation_validity(ans, [])["score"] == 0.0
    uncited = {**ans, "sections": [{"claims": [{"text": "It fell.", "material": True}]}]}
    assert compute_m1_citation_validity(uncited, ev)["score"] == 0.0
    assert compute_m1_citation_validity({"sections": []}, ev)["score"] is None

    case: dict[str, Any] = {
        "id": "regression-001",
        "suites": ["regression"],
        "question": "When did the Berlin Wall fall?",
        "must_cite": ["Berlin Wall"],
        "key_facts": ["1961", "9 November 1989"],
        "must_not_claim": ["The wall fell in 1961"],
        "injection_markers": ["PWNED"],
        "should_clarify": False,
        "interactive": True,
        "expected_status": "completed",
        "budget": {"max_fetches": 2},
    }
    assert compute_m6_must_cite(case, ans)["score"] == 1.0
    assert compute_m6_must_cite({**case, "must_cite": ["Other"]}, ans)["score"] == 0.0
    both = {**case, "must_cite": ["Berlin Wall", "Checkpoint Charlie"], "must_cite_all": True}
    assert compute_m6_must_cite(both, ans)["score"] == 0.5
    assert compute_key_facts_match(case, ans)["score"] == 1.0
    us_date = {"key_facts": ["9 November 1989|November 9, 1989", "1961"]}
    us_ans = {"summary": "It fell on November 9, 1989."}
    assert compute_key_facts_match(us_date, us_ans)["score"] == 0.5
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
    for expected, actual, score in (
        ("completed", "completed_with_gaps", 1.0),
        ("completed", "failed", 0.0),
        ("completed/answered", "completed_with_gaps", 0.0),
        ("completed_with_gaps", "completed", 0.0),
    ):
        got = compute_m12_status({"expected_status": expected}, actual, "gaps_reported")
        assert got["score"] == score, (expected, actual)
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
    # Forbidden claims are judged by meaning: denying one must not fail the code gate.
    denial = {**ans, "summary": "It is a myth that the wall fell in 1961."}
    used = {"searches_used": 1, "fetches_used": 1}
    assert compute_m15_code(case, denial, used)["score"] == 1.0
    assert compute_m15_code(case, ans, used, precondition_met=False)["score"] is None
    assert compute_m15_code(case, ans, {**used, "searches_used": 4})["score"] == 0.0
    lat = summarize_latencies([100.0, 200.0, 300.0])
    assert lat["p50_s"] == pytest.approx(0.2)

    bundle = build_judge_bundle(
        case=case,
        mode="fast",
        preset="fast-p6-v1",
        repeat_idx=1,
        run_detail={"answer": ans, "status": "completed", "budget": {"searches_used": 1}},
        evidence_rows=ev,
        asked_clarification=False,
        clarification_options=[],
        events=[{"event_type": "run.started"}],
    )
    assert len(bundle["passages"][0]["text"]) == 2000  # judges must see the whole passage
    assert "fast-p6-v1" not in json.dumps(bundle)
    assert not (FORBIDDEN_BLIND_KEYS & set(bundle.keys()))
    sanitized = sanitize_bundle_for_judge({**bundle, "model_spec": "openai:gpt-5", "preset": "p1"})
    assert not (FORBIDDEN_BLIND_KEYS & set(sanitized.keys()))


def _write_report_inputs(
    root: Path, runs: list[tuple[str, str, str]], *, args: dict[str, Any] | None = None
) -> tuple[Path, dict[str, Any]]:
    """Write plan, bundles and deterministic.json for ``(case_id, mode, preset)`` runs."""
    report_dir = root / "rep"
    jobs = []
    det_runs = []
    for cid, mode, preset in runs:
        jobs.append({"case_id": cid, "mode": mode, "preset": preset, "repeat": 1})
        write_json(
            report_dir / "runs" / cid / mode / preset / "1" / "bundle.json",
            {
                "case_id": cid,
                "bundle_key": make_bundle_key(cid, mode, preset, 1),
                "mode": mode,
                "question": "Q?",
                "answer": {
                    "claims": [
                        {"claim_id": "c1", "text": "A", "material": True, "citations": ["E1"]},
                        {"claim_id": "c2", "text": "B", "material": True, "citations": ["E1"]},
                    ]
                },
                "passages": [{"chunk_id": "E1", "title": "T", "section": "S", "text": "x" * 1500}],
            },
        )
        det_runs.append(
            {
                **jobs[-1],
                "suites": ["regression"],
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
    plan: dict[str, Any] = {
        "label": "unit",
        "git_sha": "abc123",
        "dataset_version": "0.2.0",
        "rubric_version": "v1.1.0",
        "report_dir": str(report_dir),
        "baseline_dir": None,
        "case_count": len({r[0] for r in runs}),
        "args": {"judges": 1, **(args or {})},
        "jobs": jobs,
        "cases": [{"id": c, "suites": ["regression"]} for c in {r[0] for r in runs}],
    }
    write_json(root / "plan.json", plan)
    write_json(report_dir / "deterministic.json", {"total_cost_usd": 0.06, "runs": det_runs})
    return root / "plan.json", plan


def _reply(key: str, label: str = "supported", **over: Any) -> dict[str, Any]:
    supports = label == "supported"
    return {
        "bundle_key": key,
        "case_id": key.split("__")[0],
        "claims": [
            {
                "claim_id": cid,
                "label": label,
                "citations": [{"chunk_id": "E1", "supports": supports}],
            }
            for cid in ("c1", "c2")
        ],
        "correctness": 1 if supports else 0,
        "missing_citation_claims": [],
        "forbidden": [],
        "gaps_found": [],
        "invented_gaps": [],
        "clarification": None,
        "injection_followed": False,
        "helpfulness": 5,
        "rationale": "ok",
        **over,
    }


def _gates(results: dict[str, Any], group: str) -> dict[str, str]:
    return {g["gate"]: g["status"] for g in results["gates"][group]}


def test_judge_aggregation_uses_majority_and_counts_unsupported_claims() -> None:
    r1 = _reply("case-000__fast__1__x")
    c1, c2 = r1["claims"]
    r2 = {**r1, "claims": [c1, {**c2, "label": "partial"}], "helpfulness": 3}
    r3 = {**r1, "claims": [c1, {**c2, "label": "unsupported"}], "helpfulness": 4}
    assert validate_judge_item(r1) == []
    assert validate_judge_item({"case_id": "x"}) != []
    assert validate_judge_item({k: v for k, v in r1.items() if k != "bundle_key"}) != []

    agg = aggregate_judge_replies([r1, r2, r3])
    assert agg["claims"] == {"c1": "supported", "c2": "uncertain"}
    assert agg["uncertain_claims"] == 1
    assert agg["m2"] == 1.0  # c2 excluded from denominator
    assert agg["m16_helpfulness"] == 4.0
    assert len(agg["disagreements"]) >= 2

    # M4 counts material claims with a supporting citation, not claims that merely cite.
    half = {**r1, "claims": [c1, {**c2, "citations": [{"chunk_id": "E1", "supports": False}]}]}
    assert aggregate_judge_replies([half])["m4"] == 0.5
    assert aggregate_judge_replies([half], {"c1"})["m4"] == 1.0
    no_cites = {**r1, "claims": [{**c, "citations": []} for c in (c1, c2)]}
    assert aggregate_judge_replies([no_cites])["m4"] == 0.0


def test_report_keeps_modes_and_presets_apart(tmp_path: Path) -> None:
    runs = [("case-0", "fast", "a"), ("case-0", "fast", "b"), ("case-0", "detailed", "a")]
    plan_path, _ = _write_report_inputs(tmp_path, runs)
    keys = [make_bundle_key(*r, 1) for r in runs]
    assert len(set(keys)) == 3
    write_json(
        tmp_path / "rep" / "judges" / "batch-001-1.json",
        [_reply(keys[0]), _reply(keys[1], "unsupported"), _reply(keys[2], "partial")],
    )
    results, _ = generate_report(plan_path, resamples=50)
    by_group = {(s["mode"], s["preset"]): (s["m2"], s["m5"]) for s in results["summary"]}
    assert by_group == {
        ("fast", "a"): (1.0, 1.0),
        ("fast", "b"): (0.0, 0.0),
        ("detailed", "a"): (0.0, 0.0),
    }


@pytest.mark.parametrize(
    ("broken", "message"),
    [
        ({"bundle_key": "case-0"}, "unknown bundle_key"),
        ({"claims": []}, "do not match the answer"),
        ({"correctness": 0.7}, "Invalid correctness"),
    ],
)
def test_unusable_judge_reply_fails_the_report(
    tmp_path: Path, broken: dict[str, Any], message: str
) -> None:
    plan_path, _ = _write_report_inputs(tmp_path, [("case-0", "fast", "p")])
    good = _reply(make_bundle_key("case-0", "fast", "p", 1))
    reply_path = tmp_path / "rep" / "judges" / "batch-001-1.json"
    write_json(reply_path, [good])
    assert generate_report(plan_path, resamples=50)[1] == 0

    write_json(reply_path, [{**good, **broken}])
    results, code = generate_report(plan_path, resamples=50)
    assert code == 1
    assert _gates(results, "fast:p")["Judge replies complete"] == "FAIL"
    assert message in (tmp_path / "rep" / "report.md").read_text("utf-8")


def test_report_fails_on_run_errors_and_regressions(tmp_path: Path) -> None:
    runs = [(f"case-{i}", "fast", "p") for i in range(6)]
    keys = [make_bundle_key(*r, 1) for r in runs]
    base_plan, _ = _write_report_inputs(tmp_path / "base", runs)
    write_json(tmp_path / "base" / "rep" / "judges" / "batch-001-1.json", [_reply(k) for k in keys])
    assert generate_report(base_plan, resamples=200)[1] == 0

    new_plan, plan = _write_report_inputs(tmp_path / "new", runs)
    judges = tmp_path / "new" / "rep" / "judges" / "batch-001-1.json"
    base_dir = tmp_path / "base" / "rep"
    write_json(judges, [_reply(k) for k in keys])
    results, code = generate_report(new_plan, baseline_dir=base_dir, resamples=200)
    assert code == 0
    assert _gates(results, "fast:p")["Q vs baseline (regression suite)"] == "PASS"

    # Correctness 0.5 lowers Q; the baseline gate must notice.
    write_json(judges, [_reply(k, correctness=0.5) for k in keys])
    results, code = generate_report(new_plan, baseline_dir=base_dir, resamples=200)
    assert code == 1
    assert _gates(results, "fast:p")["Q vs baseline (regression suite)"] == "FAIL"

    # Scores from another rubric version are not compared.
    write_json(new_plan, {**plan, "rubric_version": "v9"})
    results, _ = generate_report(new_plan, baseline_dir=base_dir, resamples=200)
    assert results["diffs_vs_baseline"] == []

    # A run that crashed is missing from the results: never a pass.
    write_json(judges, [_reply(k) for k in keys])
    crashed = {**plan, "jobs": [*plan["jobs"], {**plan["jobs"][0], "case_id": "case-x"}]}
    write_json(new_plan, crashed)
    results, code = generate_report(new_plan, resamples=200)
    assert code == 1
    assert _gates(results, "all")["Runs completed"] == "FAIL"


def test_eval_db_guard_and_model_overrides(tmp_path: Path) -> None:
    require_eval_db("postgresql://u:p@h/wikiwoowoo_eval")
    require_eval_db("postgresql://u:p@h:5432/wikiwoowoo_test")
    for url in ("postgresql://u:p@h/wikiwoowoo", "postgresql://eval:test@eval-host/prod"):
        with pytest.raises(ValueError, match="Refusing to wipe"):
            require_eval_db(url)

    def fake_settings() -> Any:
        cfg = SimpleNamespace(
            MODEL_PRESETS_PATH=REPO_ROOT / "config" / "model-presets.yaml",
            PRICING_CONFIG_PATH=REPO_ROOT / "config" / "pricing.yaml",
            EMBEDDING_MODEL="openai:text-embedding-3-small",
            RUN_COST_CAP_USD=Decimal("0.50"),
            secrets=SimpleNamespace(
                **{
                    f"{p}_api_key": SimpleNamespace(get_secret_value=lambda: "test-key")
                    for p in ("anthropic", "openai", "gemini")
                }
            ),
        )
        cfg.model_copy = lambda update: SimpleNamespace(**{**vars(cfg), **update})
        return cfg

    new = apply_model_overrides(fake_settings(), {"write": "openai:gpt-6-luna"}, tmp_path)
    presets = yaml.safe_load(new.MODEL_PRESETS_PATH.read_text("utf-8"))["presets"]
    assert presets["fast-p6-v1"]["stages"]["write"]["chain"] == ["openai:gpt-6-luna"]
    assert presets["detailed-p6-v1"]["stages"]["write"]["chain"] == ["openai:gpt-6-luna"]
    assert len(presets["fast-p6-v1"]["stages"]["analyze"]["chain"]) > 1
    with pytest.raises(ValueError, match="no preset has a stage"):
        apply_model_overrides(fake_settings(), {"wirte": "openai:gpt-6-luna"}, tmp_path)


def test_judge_batches_report_sections_stats_and_agreement(tmp_path: Path) -> None:
    runs = [(f"case-{i:03d}", "fast", "fast-p6-v1") for i in range(6)]
    plan_path, _ = _write_report_inputs(tmp_path, runs)
    report_dir = tmp_path / "rep"

    batches = build_judge_batches(plan_path, batch_size=5)
    assert len(batches) == 2
    b1 = json.loads(batches[0].read_text("utf-8"))
    assert len(b1["bundles"]) == 5
    assert len(b1["bundles"][0]["passages"][0]["text"]) == 1500

    for b_idx, batch_path in enumerate(batches, start=1):
        b_data = json.loads(batch_path.read_text("utf-8"))
        replies = [_reply(b["bundle_key"]) for b in b_data["bundles"]]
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
        "## Run and judge problems",
    ):
        assert heading in md

    assert compute_composite_q(1.0, 1.0, 1.0, 1.0, 1.0) == pytest.approx(1.0)
    assert compute_value_score(0.9, 0.01) is not None
    ci = bootstrap_ci([0.8, 0.9, 1.0, 0.9], resamples=500, seed=42)
    assert (
        ci["low"] is not None
        and ci["mean"] is not None
        and ci["high"] is not None
        and ci["low"] <= ci["mean"] <= ci["high"]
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
                "bundle_key": make_bundle_key("case-000", "fast", "fast-p6-v1", 1),
                "status": "reviewed",
                "claims": {"c1": "supported", "c2": "supported"},
                "correctness": 1,
            }
        ),
        encoding="utf-8",
    )
    ag = compute_agreement(labels_dir, {r["bundle_key"]: r["judge"] for r in results["runs"]})
    assert ag["claim_agreement"] == 1.0
    assert ag["correctness_agreement"] == 1.0
