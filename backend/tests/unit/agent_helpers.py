"""Shared setup: passages for drafts and prompts."""

from __future__ import annotations

import uuid

from wikiwoowoo.retrieval.snapshots import EvidenceItem


def make_evidence(
    label: str,
    text: str,
    *,
    page_id: int = 100,
    rev_id: int = 999,
    title: str = "Python",
) -> EvidenceItem:
    return EvidenceItem(
        run_id=uuid.uuid4(),
        label=label,
        chunk_id=int(label[1:]),
        page_id=page_id,
        rev_id=rev_id,
        title=title,
        url=f"https://en.wikipedia.org/wiki/{title}#History",
        section_path=(title, "History"),
        text=text,
        first_query="python",
        score=0.9,
    )
