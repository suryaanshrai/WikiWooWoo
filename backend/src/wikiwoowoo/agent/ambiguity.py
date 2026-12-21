"""Rules for a name with several meanings: when to ask, what to assume."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

AMBIGUITY_LIKELIHOOD_THRESHOLD = 0.20
MAX_AMBIGUITY_OPTIONS = 5
NON_INTERACTIVE_WINNER_THRESHOLD = 0.55
NON_INTERACTIVE_LEAD_THRESHOLD = 0.20


def resolve_interpretation(reply: Mapping[str, Any], options: Sequence[Mapping[str, Any]]) -> str:
    opt_id = reply.get("option_id")
    if opt_id:
        for opt in options:
            if str(opt.get("option_id")) == str(opt_id):
                return str(opt.get("label") or opt_id)
    free_text = reply.get("free_text")
    if free_text:
        return str(free_text).strip()
    if options:
        return str(options[0].get("label") or "")
    return ""


def evaluate_ambiguity(
    context_resolves_it: bool,
    interpretations: Sequence[Mapping[str, Any]],
    lookup_entries: Sequence[Mapping[str, Any]] = (),
    *,
    several_subjects: bool = False,
) -> tuple[bool, list[dict[str, Any]]]:
    """Trigger ambiguity iff !context_resolves_it and >=2 distinct options >=0.20 (D-35).

    One article is one meaning, however many options the model made of it, and every article
    found by the title lookup is offered even if the model left it out. With several subjects
    that does not hold: "Microsoft" is no meaning of "Apple" in "compare Apple and Microsoft".
    """
    pages = {int(e["page_id"]): e for e in lookup_entries if e.get("page_id")}
    unscored = [
        {
            "label": f"{e['title']} ({e['description']})" if e.get("description") else e["title"],
            "description": str(e.get("description") or ""),
            "page_id": pid,
            "likelihood": 0.0,
        }
        for pid, e in pages.items()
    ]
    distinct: list[dict[str, Any]] = []
    for item in [*interpretations, *([] if several_subjects else unscored)]:
        label = str(item.get("label") or item.get("option_id") or "").strip()
        page_id = int(item.get("page_id") or 0)
        if not label or pages.get(page_id, {}).get("is_disambiguation"):
            continue
        if pages and page_id not in pages:
            page_id = 0
        likelihood = float(item.get("likelihood") or 0.0)
        same = next(
            (
                o
                for o in distinct
                if o["label"].lower() == label.lower() or (page_id and o["page_id"] == page_id)
            ),
            None,
        )
        if same is not None:
            same["likelihood"] += likelihood
            continue
        option_id = str(item.get("option_id") or "")
        if not option_id or any(o["option_id"] == option_id for o in distinct):
            option_id = f"option_{len(distinct) + 1}"
        distinct.append(
            {
                "option_id": option_id,
                "label": label,
                "description": str(item.get("description") or ""),
                "page_id": page_id,
                "likelihood": likelihood,
            }
        )
    distinct.sort(key=lambda o: o["likelihood"], reverse=True)
    strong = [o for o in distinct if o["likelihood"] >= AMBIGUITY_LIKELIHOOD_THRESHOLD]
    return (not context_resolves_it) and len(strong) >= 2, distinct[:MAX_AMBIGUITY_OPTIONS]


def assume_meaning(options: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """State updates for an ambiguous question nobody is asked about (FR-8, D-46)."""
    top, second = options[0], options[1]
    lead = float(top["likelihood"]) - float(second["likelihood"])
    if float(second["likelihood"]) < AMBIGUITY_LIKELIHOOD_THRESHOLD or (
        float(top["likelihood"]) >= NON_INTERACTIVE_WINNER_THRESHOLD
        and lead >= NON_INTERACTIVE_LEAD_THRESHOLD
    ):
        return {
            "interpretation": top["label"],
            "assumptions": [f"Assumed you meant {str(top['label']).rstrip('.')}."],
            "other_interpretations": [o["label"] for o in options[1:]],
            "pinned_page_ids": option_page_ids([top]),
        }
    top_two = [str(top["label"]), str(second["label"])]
    return {
        "interpretation": " / ".join(top_two),
        "assumptions": [
            "Your question is ambiguous and interactive clarification was disabled, "
            "so this answer briefly covers the top two likely meanings. "
            "Resubmit with a specific meaning for a deeper dive."
        ],
        "other_interpretations": top_two,
        "non_interactive_dual": True,
        "pinned_page_ids": option_page_ids([top, second]),
    }


def option_page_ids(options: Sequence[Mapping[str, Any]]) -> list[int]:
    return [int(o["page_id"]) for o in options if o.get("page_id")]


def other_subjects(page_ids: Sequence[int], options: Sequence[Mapping[str, Any]]) -> list[int]:
    """Compared subjects that are not one of the ambiguous name's meanings."""
    meanings = option_page_ids(options)
    return [pid for pid in page_ids if pid not in meanings]
