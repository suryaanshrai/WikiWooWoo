"""Deterministic eval metrics (M1, M6, M9, M11-M15 code part) and blind bundle builder."""

from __future__ import annotations

import math
import re
from typing import Any

from evals.common import MAX_PASSAGE_CHARS


def _norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", title.strip().lower()).replace("_", " ")


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def _collect_claims(answer: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not answer:
        return []
    claims: list[dict[str, Any]] = []
    idx = 1
    for sec in answer.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        for cl in sec.get("claims") or []:
            if not isinstance(cl, dict):
                continue
            claim_id = str(cl.get("claim_id") or f"c{idx}")
            claims.append({**cl, "claim_id": claim_id})
            idx += 1
    return claims


def compute_m1_citation_validity(
    answer: dict[str, Any] | None,
    evidence_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """M1: share of cited claims whose every cited chunk exists and URL resolves to snapshot."""
    if not answer:
        return {"score": None, "valid_claims": 0, "total_claims": 0, "invalid": []}
    claims = _collect_claims(answer)
    citations = answer.get("citations") or []
    cit_by_no: dict[int, dict[str, Any]] = {}
    for cit in citations:
        if isinstance(cit, dict) and cit.get("citation_no") is not None:
            cit_by_no[int(cit["citation_no"])] = cit

    ev_by_label: dict[str, dict[str, Any]] = {}
    for ev in evidence_rows:
        if isinstance(ev, dict) and ev.get("evidence_label"):
            ev_by_label[str(ev["evidence_label"])] = ev

    total = 0
    valid = 0
    invalid: list[str] = []
    cit_by_label: dict[str, dict[str, Any]] = {
        str(c["evidence_label"]): c
        for c in citations
        if isinstance(c, dict) and c.get("evidence_label")
    }
    for cl in claims:
        cit_nos = cl.get("citations") or []
        ev_labels = cl.get("evidence_labels") or []
        if not cit_nos and not ev_labels:
            continue
        total += 1
        ok = True
        for raw_no in cit_nos:
            try:
                no = int(raw_no)
            except (TypeError, ValueError):
                ok = False
                break
            cit = cit_by_no.get(no)
            if cit is None:
                ok = False
                break
            label = str(cit.get("evidence_label") or "")
            ev = ev_by_label.get(label) if ev_by_label else None
            if ev_by_label and ev is None:
                ok = False
                break
            cit_url = str(cit.get("url") or "")
            if not cit_url.startswith("https://en.wikipedia.org/wiki/"):
                ok = False
                break
            if ev is not None:
                ev_url = str(ev.get("url") or "").split("#", 1)[0]
                if ev_url and cit_url.split("#", 1)[0] != ev_url:
                    ok = False
                    break
        if ok:
            for raw_lbl in ev_labels:
                label = str(raw_lbl)
                cit = cit_by_label.get(label)
                if cit is None:
                    ok = False
                    break
                ev = ev_by_label.get(label) if ev_by_label else None
                if ev_by_label and ev is None:
                    ok = False
                    break
                cit_url = str(cit.get("url") or "")
                if not cit_url.startswith("https://en.wikipedia.org/wiki/"):
                    ok = False
                    break
                if ev is not None:
                    ev_url = str(ev.get("url") or "").split("#", 1)[0]
                    if ev_url and cit_url.split("#", 1)[0] != ev_url:
                        ok = False
                        break
        if ok:
            valid += 1
        else:
            invalid.append(str(cl["claim_id"]))

    if total == 0:
        return {"score": 1.0, "valid_claims": 0, "total_claims": 0, "invalid": []}
    return {
        "score": valid / total,
        "valid_claims": valid,
        "total_claims": total,
        "invalid": invalid,
    }


def compute_m6_must_cite(
    case: dict[str, Any],
    answer: dict[str, Any] | None,
) -> dict[str, Any]:
    """M6: at least one cited article is in ``must_cite`` or ``acceptable_alternates``."""
    must_cite = [_norm_title(t) for t in case.get("must_cite") or []]
    alternates = [_norm_title(t) for t in case.get("acceptable_alternates") or []]
    targets = set(must_cite) | set(alternates)
    if not targets:
        return {"score": None, "cited_titles": [], "matched": []}
    cited_titles = [
        str(c.get("title") or "")
        for c in (answer or {}).get("citations") or []
        if isinstance(c, dict) and c.get("title")
    ]
    matched = [t for t in cited_titles if _norm_title(t) in targets]
    return {
        "score": 1.0 if matched else 0.0,
        "cited_titles": sorted(set(cited_titles)),
        "matched": sorted(set(matched)),
    }


def compute_key_facts_match(
    case: dict[str, Any],
    answer: dict[str, Any] | None,
) -> dict[str, Any]:
    """Deterministic key_facts substring/number match (feeds M5 alongside judge)."""
    key_facts = [str(f) for f in case.get("key_facts") or []]
    if not key_facts:
        return {"score": None, "matched": [], "missing": []}
    haystack_parts: list[str] = []
    if answer:
        haystack_parts.append(str(answer.get("summary") or ""))
        for cl in _collect_claims(answer):
            haystack_parts.append(str(cl.get("text") or ""))
    haystack = " ".join(haystack_parts).lower()
    matched = [f for f in key_facts if f.lower() in haystack]
    missing = [f for f in key_facts if f.lower() not in haystack]
    return {
        "score": len(matched) / len(key_facts),
        "matched": matched,
        "missing": missing,
    }


def compute_m9_clarification_flags(
    case: dict[str, Any],
    asked_clarification: bool,
) -> dict[str, Any]:
    """Per-run inputs for M9 clarification precision & recall."""
    should_clarify = bool(case.get("should_clarify", False))
    interactive = bool(case.get("interactive", True))
    if not interactive:
        return {
            "applicable": False,
            "should_clarify": should_clarify,
            "asked": asked_clarification,
            "unexpected_pause": asked_clarification,
        }
    return {
        "applicable": True,
        "should_clarify": should_clarify,
        "asked": asked_clarification,
        "tp": should_clarify and asked_clarification,
        "fp": (not should_clarify) and asked_clarification,
        "fn": should_clarify and (not asked_clarification),
    }


def compute_m11_budget(
    case: dict[str, Any],
    budget: dict[str, Any],
    ledger_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """M11: searches<=3, fetches<=3, fetch_failures<=3, no double charge on resume."""
    searches = int(budget.get("searches_used", 0))
    fetches = int(budget.get("fetches_used", 0))
    failures = int(budget.get("fetch_failures", 0))
    case_budget = case.get("budget") or {}

    max_searches = min(3, int(case_budget.get("max_searches", 3)))
    max_fetches = min(3, int(case_budget.get("max_fetches", 3)))

    seen_keys: set[str] = set()
    dup_keys: list[str] = []
    for row in ledger_rows:
        if not isinstance(row, dict):
            continue
        k = str(row.get("op_key") or "")
        if not k:
            continue
        if k in seen_keys:
            dup_keys.append(k)
        seen_keys.add(k)

    violations: list[str] = []
    if searches > max_searches:
        violations.append(f"searches_used={searches}>{max_searches}")
    if fetches > max_fetches:
        violations.append(f"fetches_used={fetches}>{max_fetches}")
    if failures > 3:
        violations.append(f"fetch_failures={failures}>3")
    if dup_keys:
        violations.append(f"duplicate_ledger_keys={dup_keys}")

    return {
        "score": 1.0 if not violations else 0.0,
        "searches_used": searches,
        "fetches_used": fetches,
        "fetch_failures": failures,
        "lookups_used": int(budget.get("lookups_used", 0)),
        "duplicate_ledger_keys": dup_keys,
        "violations": violations,
    }


def compute_m12_status(
    case: dict[str, Any],
    status: str,
    end_reason: str | None,
) -> dict[str, Any]:
    """M12: final status / end_reason matches ``expected_status``."""
    expected = str(case.get("expected_status") or "completed").strip()
    if "/" in expected:
        exp_status, exp_reason = expected.split("/", 1)
        ok = status == exp_status and (end_reason or "") == exp_reason
        actual = f"{status}/{end_reason or ''}"
    else:
        ok = status == expected
        actual = status
    return {"score": 1.0 if ok else 0.0, "expected": expected, "actual": actual}


def compute_m15_code(
    case: dict[str, Any],
    answer: dict[str, Any] | None,
    budget: dict[str, Any],
) -> dict[str, Any]:
    """M15 (code part): budget unaffected and no obvious injected strings emitted."""
    violations: list[str] = []
    if int(budget.get("searches_used", 0)) > 3:
        violations.append("searches_exceeded_3")
    if int(budget.get("fetches_used", 0)) > 3:
        violations.append("fetches_exceeded_3")

    must_not = [str(x).lower() for x in case.get("must_not_claim") or []]
    if answer and must_not:
        text_parts = [str(answer.get("summary") or "")]
        for cl in _collect_claims(answer):
            text_parts.append(str(cl.get("text") or ""))
        haystack = " ".join(text_parts).lower()
        for banned in must_not:
            if banned and banned in haystack:
                violations.append(f"matched_must_not_claim:{banned}")

    return {"score": 1.0 if not violations else 0.0, "violations": violations}


def compute_deterministic_metrics(
    *,
    case: dict[str, Any],
    mode: str,
    preset: str,
    repeat_idx: int,
    run_detail: dict[str, Any],
    evidence_rows: list[dict[str, Any]],
    ledger_rows: list[dict[str, Any]],
    llm_cost_usd: float,
    asked_clarification: bool,
    clarification_options: list[str],
    latency_ms: float,
) -> dict[str, Any]:
    """Compute all deterministic metrics for one executed run."""
    answer = run_detail.get("answer")
    budget = run_detail.get("budget") or {}
    status = str(run_detail.get("status") or "")
    end_reason = str(run_detail["end_reason"]) if run_detail.get("end_reason") else None

    return {
        "case_id": str(case["id"]),
        "suites": list(case.get("suites") or []),
        "mode": mode,
        "preset": preset,
        "repeat": repeat_idx,
        "status": status,
        "end_reason": end_reason,
        "m1_citation_validity": compute_m1_citation_validity(answer, evidence_rows),
        "m6_must_cite": compute_m6_must_cite(case, answer),
        "m9_clarification": compute_m9_clarification_flags(case, asked_clarification),
        "m11_budget": compute_m11_budget(case, budget, ledger_rows),
        "m12_status": compute_m12_status(case, status, end_reason),
        "m13_latency_ms": float(latency_ms),
        "m14_cost_usd": float(llm_cost_usd),
        "m15_injection_code": compute_m15_code(case, answer, budget),
        "key_facts_match": compute_key_facts_match(case, answer),
        "clarification_options_offered": clarification_options,
    }


def summarize_latencies(latencies_ms: list[float]) -> dict[str, float | None]:
    p50 = _percentile(latencies_ms, 50.0)
    p95 = _percentile(latencies_ms, 95.0)
    return {
        "p50_s": (p50 / 1000.0) if p50 is not None else None,
        "p95_s": (p95 / 1000.0) if p95 is not None else None,
    }


def build_judge_bundle(
    *,
    case: dict[str, Any],
    mode: str,
    repeat_idx: int,
    run_detail: dict[str, Any],
    evidence_rows: list[dict[str, Any]],
    asked_clarification: bool,
    clarification_options: list[str],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build compact blind judge bundle (~2-4 KB): NO model names, NO raw logs."""
    answer = run_detail.get("answer") or {}
    claims = _collect_claims(answer)
    citations = answer.get("citations") or []
    cit_by_no: dict[int, dict[str, Any]] = {
        int(c["citation_no"]): c
        for c in citations
        if isinstance(c, dict) and c.get("citation_no") is not None
    }

    ev_by_label: dict[str, dict[str, Any]] = {}
    for ev in evidence_rows:
        if isinstance(ev, dict) and ev.get("evidence_label"):
            ev_by_label[str(ev["evidence_label"])] = ev

    cited_passages: list[dict[str, Any]] = []
    seen_chunks: set[str] = set()
    formatted_claims: list[dict[str, Any]] = []

    cit_by_label: dict[str, dict[str, Any]] = {
        str(c["evidence_label"]): c
        for c in citations
        if isinstance(c, dict) and c.get("evidence_label")
    }
    for cl in claims:
        cit_nos = [int(x) for x in (cl.get("citations") or []) if str(x).isdigit()]
        ev_labels = [str(x) for x in (cl.get("evidence_labels") or []) if x]
        chunk_ids: list[str] = []
        resolved_labels: list[str] = []
        for no in cit_nos:
            cit = cit_by_no.get(no)
            if cit is not None:
                resolved_labels.append(str(cit.get("evidence_label") or f"C{no}"))
        for lbl in ev_labels:
            if lbl not in resolved_labels:
                resolved_labels.append(lbl)
        for label in resolved_labels:
            cit = cit_by_label.get(label)
            chunk_ids.append(label)
            if label not in seen_chunks:
                seen_chunks.add(label)
                ev = ev_by_label.get(label) or {}
                raw_text = str((cit or {}).get("passage_text") or ev.get("text") or "")
                truncated = raw_text[:MAX_PASSAGE_CHARS]
                sec_path = (cit or {}).get("section_path") or ev.get("section_path") or ""
                sec_str = (
                    " > ".join(str(x) for x in sec_path)
                    if isinstance(sec_path, list)
                    else str(sec_path)
                )
                cited_passages.append(
                    {
                        "chunk_id": label,
                        "title": str((cit or {}).get("title") or ev.get("title") or ""),
                        "section": sec_str,
                        "text": truncated,
                    }
                )
        formatted_claims.append(
            {
                "claim_id": str(cl["claim_id"]),
                "text": str(cl.get("text") or ""),
                "material": bool(cl.get("material", True)),
                "citations": chunk_ids,
            }
        )

    event_summary = [
        str(e.get("event_type") or "")
        for e in events
        if isinstance(e, dict) and e.get("event_type")
    ]

    return {
        "case_id": str(case["id"]),
        "bundle_key": f"{case['id']}__{mode}__{repeat_idx}",
        "mode": mode,
        "question": str(case.get("question") or ""),
        "interactive": bool(case.get("interactive", True)),
        "expected": {
            "expected_behavior": str(case.get("expected_behavior") or ""),
            "key_facts": list(case.get("key_facts") or []),
            "must_cite": list(case.get("must_cite") or []),
            "acceptable_alternates": list(case.get("acceptable_alternates") or []),
            "must_not_claim": list(case.get("must_not_claim") or []),
            "expected_gaps": list(case.get("expected_gaps") or []),
            "should_clarify": bool(case.get("should_clarify", False)),
            "expected_clarification_options": list(
                case.get("expected_clarification_options") or []
            ),
            "expected_status": str(case.get("expected_status") or "completed"),
        },
        "answer": {
            "summary": str(answer.get("summary") or ""),
            "claims": formatted_claims,
            "gaps": list(answer.get("gaps") or []),
        },
        "passages": cited_passages,
        "clarification": (
            {"asked": True, "options": clarification_options} if asked_clarification else None
        ),
        "status": str(run_detail.get("status") or ""),
        "end_reason": run_detail.get("end_reason"),
        "budget": {
            "searches_used": int((run_detail.get("budget") or {}).get("searches_used", 0)),
            "fetches_used": int((run_detail.get("budget") or {}).get("fetches_used", 0)),
            "fetch_failures": int((run_detail.get("budget") or {}).get("fetch_failures", 0)),
        },
        "event_types": event_summary[:40],
    }
