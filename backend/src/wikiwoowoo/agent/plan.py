"""Splits a question into short parts, which are what the run looks up and shows to the user."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.progress import emit_run_event
from wikiwoowoo.core.text import one_line

MAX_SUB_QUESTIONS = 6
# A longer text covers too many things to find good passages with one lookup.
MAX_LOOKUP_CHARS = 300


def make_parts(
    drafts: Iterable[tuple[str, Sequence[str]]], *, fallback: str
) -> list[dict[str, Any]]:
    """Numbered sub-questions from ``(text, search queries)`` pairs, each short enough to look up.

    A model may copy the whole question into a part; its search queries take over then.
    """
    parts: dict[str, list[str]] = {}
    for text, queries in drafts:
        text = one_line(text)
        if len(text) > MAX_LOOKUP_CHARS:
            text = one_line(" ".join(queries))[:MAX_LOOKUP_CHARS]
        text = text or one_line(fallback)[:MAX_LOOKUP_CHARS]
        parts.setdefault(text, [q for q in queries if q.strip()] or [text])
    # Numbered here: an id repeated by the model would overwrite another sub-question.
    return [
        {"sq_id": f"sq{i}", "text": text, "queries": queries}
        for i, (text, queries) in enumerate(list(parts.items())[:MAX_SUB_QUESTIONS], 1)
    ]


async def announce_parts(
    deps: AgentDeps, run_id: uuid.UUID, parts: Sequence[dict[str, Any]], *, phase: str
) -> None:
    if len(parts) < 2:
        return
    await emit_run_event(
        deps,
        run_id,
        event_key="question:split",
        event_type="question.split",
        visibility="headline",
        phase=phase,
        headline=f"Split into {len(parts)} parts",
        payload={"parts": [part["text"] for part in parts]},
    )
