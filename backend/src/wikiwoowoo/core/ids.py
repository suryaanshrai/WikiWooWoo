"""UUIDv7 generation, error IDs, and deterministic request fingerprinting."""

from __future__ import annotations

import hashlib
import json
import uuid

import uuid_utils


def new_uuid7() -> uuid.UUID:
    """Generate a time-ordered UUIDv7 as a standard library uuid.UUID."""
    raw = uuid_utils.uuid7()
    return uuid.UUID(bytes=raw.bytes)


def new_error_id() -> str:
    """Generate a short correlated error identifier (e.g. 'err_019b41a2c3d4')."""
    return f"err_{new_uuid7().hex[:12]}"


def normalize_question(question: str) -> str:
    """Normalize whitespace in a user research question for fingerprinting."""
    return " ".join(question.split())


def compute_request_fingerprint(
    *,
    question: str,
    mode: str,
    interactive: bool,
    chat_id: uuid.UUID | None,
) -> bytes:
    """Compute a 32-byte SHA-256 fingerprint for idempotency checks (FR-1, NFR-2)."""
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
