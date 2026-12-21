"""Authenticated user context enforced at the repository boundary (MU-1)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from wikiwoowoo.core.errors import ForbiddenError

DEFAULT_SESSION_SCOPES: frozenset[str] = frozenset({"runs:read", "runs:write", "stream"})


@dataclass(frozen=True, slots=True)
class UserContext:
    """Immutable caller identity passed to all private repository methods (MU-1)."""

    user_id: uuid.UUID
    auth_via: Literal["session", "personal_token"] = "session"
    scopes: frozenset[str] = DEFAULT_SESSION_SCOPES
    session_id: uuid.UUID | None = None
    token_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.user_id, uuid.UUID):
            raise TypeError(f"user_id must be a uuid.UUID, got {type(self.user_id).__name__}")
        if self.auth_via not in ("session", "personal_token"):
            raise ValueError(f"Invalid auth_via: {self.auth_via!r}")

    def has_scope(self, scope: str) -> bool:
        """Return True when the caller holds the requested permission scope."""
        return scope in self.scopes

    def require_scope(self, scope: str) -> None:
        """Raise ForbiddenError if the caller lacks ``scope``."""
        if scope not in self.scopes:
            raise ForbiddenError(
                f"Missing required scope: {scope}",
                code="insufficient_scope",
                details={"required_scope": scope},
            )
