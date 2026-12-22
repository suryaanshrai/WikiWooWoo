"""New ids, and the fingerprint that recognises a repeated request."""

from __future__ import annotations

import hashlib
import json
import uuid

import uuid_utils


def new_uuid7() -> uuid.UUID:
    """UUIDs of version 7 sort by creation time."""
    raw = uuid_utils.uuid7()
    return uuid.UUID(bytes=raw.bytes)


def new_error_id() -> str:
    return f"err_{new_uuid7().hex[:12]}"


def normalize_question(question: str) -> str:
    return " ".join(question.split())


def compute_request_fingerprint(
    *,
    question: str,
    mode: str,
    interactive: bool,
    chat_id: uuid.UUID | None,
) -> bytes:
    """Tell a retry of the same request from a different one with the same ``request_id``."""
    canonical = json.dumps(
        {
            "question": normalize_question(question),
            "mode": mode,
            "interactive": interactive,
            "chat_id": str(chat_id) if chat_id is not None else None,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).digest()
