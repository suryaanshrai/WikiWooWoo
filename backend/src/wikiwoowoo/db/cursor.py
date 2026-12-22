"""Opaque cursors for paging through rows ordered by time and id."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from uuid import UUID

from wikiwoowoo.core.errors import BadRequestError


def encode_cursor(sort_time: datetime, row_id: UUID) -> str:
    raw = json.dumps({"ts": sort_time.isoformat(), "id": str(row_id)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        return datetime.fromisoformat(str(payload["ts"])), UUID(str(payload["id"]))
    except Exception as exc:
        raise BadRequestError("Invalid pagination cursor.", code="invalid_cursor") from exc
