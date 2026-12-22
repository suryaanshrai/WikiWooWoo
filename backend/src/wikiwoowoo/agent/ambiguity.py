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


def _page_label(entry: Mapping[str, Any]) -> str:
    title, description = str(entry["title"]), entry.get("description")
    return f"{title} ({description})" if description else title


def evaluate_ambiguity(
    context_resolves_it: bool,
    interpretations: Sequence[Mapping[str, Any]],
    lookup_entries: Sequence[Mapping[str, Any]] = (),
    *,
    several_subjects: bool = False,
) -> tuple[bool, list[dict[str, Any]]]:
    """Whether the name is ambiguous (two likely meanings), and its distinct meanings.

    One article is one meaning, however many options the model made of it, and every article
    found by the title lookup is offered even if the model left it out. With several subjects
    that does not hold: "Microsoft" is no meaning of "Apple" in "compare Apple and Microsoft".
    """
    pages = {int(e["page_id"]): e for e in lookup_entries if e.get("page_id")}
    unscored = [
        {
            "label": _page_label(e),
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
        if page_id not in pages:
            page_id = 0
        likelihood = max(0.0, float(item.get("likelihood") or 0.0))
        same = next(
            (
                o
                for o in distinct
                if (page_id and o["page_id"] == page_id)
                # Two articles can share a label and still be two meanings.
                or (o["label"].lower() == label.lower() and not (page_id and o["page_id"]))
            ),
            None,
        )
        if same is not None:
            same["likelihood"] += likelihood
            continue
        distinct.append(
            {
                "label": label,
                "description": str(item.get("description") or ""),
                "page_id": page_id,
                "likelihood": likelihood,
            }
        )
    if len({o["label"].lower() for o in distinct}) < len(distinct):
        # The user picks by label, and only page titles are sure to differ.
        for o in distinct:
            if o["page_id"]:
                o["label"] = _page_label(pages[o["page_id"]])
    total = sum(o["likelihood"] for o in distinct)
    if total > 1:
        # The model sometimes scores in percent; a lower sum just means it is unsure.
        for o in distinct:
            o["likelihood"] /= total
    distinct.sort(key=lambda o: o["likelihood"], reverse=True)
    strong = [o for o in distinct if o["likelihood"] >= AMBIGUITY_LIKELIHOOD_THRESHOLD]
    # Numbered here because the model may repeat an id.
    options = [
        {"option_id": f"option_{n}", **o} for n, o in enumerate(distinct[:MAX_AMBIGUITY_OPTIONS], 1)
    ]
    return (not context_resolves_it) and len(strong) >= 2, options


def assume_meaning(options: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """State updates for an ambiguous question nobody is asked about."""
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
