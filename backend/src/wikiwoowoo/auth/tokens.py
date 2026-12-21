"""JWT access tokens, opaque refresh/email tokens, personal API tokens, and revocation cache."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt

from wikiwoowoo.core.errors import UnauthorizedError
from wikiwoowoo.core.ids import new_uuid7

ACCESS_TOKEN_TTL_SECONDS = 600  # 10 minutes (D-69)
REFRESH_COOKIE_NAME = "wk_refresh"
REFRESH_COOKIE_PATH = "/v1/auth"
REFRESH_IDLE_DAYS = 7
REFRESH_ABSOLUTE_DAYS = 30
REVOCATION_CACHE_TTL_SECONDS = 30.0

PERSONAL_TOKEN_RE = re.compile(r"^wwt_([A-Za-z0-9]{8})_([A-Za-z0-9_-]{32,128})$")


def generate_url_token(nbytes: int = 32) -> str:
    """Generate a cryptographically random base64url token without padding."""
    return base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).rstrip(b"=").decode("ascii")


def sha256_bytes(value: str) -> bytes:
    """Hash an opaque high-entropy token using SHA-256."""
    return hashlib.sha256(value.encode("utf-8")).digest()


def hmac_personal_secret(pepper: str, secret: str) -> bytes:
    """Compute HMAC-SHA256(pepper, secret) for a personal API token (SEC-1)."""
    return hmac.new(pepper.encode("utf-8"), secret.encode("utf-8"), hashlib.sha256).digest()


def verify_personal_secret(pepper: str, secret: str, stored_hash: bytes) -> bool:
    """Constant-time verification of a personal API token secret."""
    expected = hmac_personal_secret(pepper, secret)
    return hmac.compare_digest(expected, bytes(stored_hash))


def generate_personal_token(pepper: str) -> tuple[str, str, bytes]:
    """Generate a personal API token ``wwt_<8-char prefix>_<32-byte base64url>``.

    Returns ``(full_token, prefix, secret_hmac_bytes)``.
    """
    # Use hex subset for strictly alphanumeric 8-char prefix matching PERSONAL_TOKEN_RE.
    prefix = secrets.token_hex(4)
    secret = generate_url_token(32)
    full_token = f"wwt_{prefix}_{secret}"
    return full_token, prefix, hmac_personal_secret(pepper, secret)


def parse_personal_token(raw_token: str) -> tuple[str, str] | None:
    """Parse ``wwt_<prefix>_<secret>`` into ``(prefix, secret)`` or None."""
    match = PERSONAL_TOKEN_RE.match(raw_token.strip())
    if not match:
        return None
    return match.group(1), match.group(2)


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    """Decoded claims from a validated session access JWT."""

    user_id: uuid.UUID
    session_family_id: uuid.UUID
    scopes: frozenset[str]
    jti: str
    iat: int
    exp: int
    kid: str | None = None


class JWTManager:
    """HS256 JWT issuer and verifier with ``kid`` support for key rotation (SEC-4)."""

    def __init__(self, signing_key: str, *, active_kid: str = "k1") -> None:
        if not signing_key:
            raise ValueError("JWT signing key must be non-empty")
        self._keys: dict[str, str] = {}
        # Support either a single key or comma-separated "kid:secret,kid2:secret2" for rotation.
        if ":" in signing_key and "," in signing_key:
            for item in signing_key.split(","):
                kid, secret = item.split(":", 1)
                self._keys[kid.strip()] = secret.strip()
            self._active_kid = next(iter(self._keys))
        else:
            self._keys[active_kid] = signing_key
            self._active_kid = active_kid

    @property
    def active_kid(self) -> str:
        return self._active_kid

    def add_verification_key(self, kid: str, secret: str) -> None:
        """Register an additional key during rotation."""
        self._keys[kid] = secret

    def issue(
        self,
        *,
        user_id: uuid.UUID,
        session_family_id: uuid.UUID,
        scopes: tuple[str, ...] = ("runs:read", "runs:write", "stream"),
        ttl_seconds: int = ACCESS_TOKEN_TTL_SECONDS,
        now: int | None = None,
    ) -> str:
        """Sign and return a short-lived session access JWT."""
        issued_at = int(time.time()) if now is None else now
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "sid": str(session_family_id),
            "scp": list(scopes),
            "iat": issued_at,
            "exp": issued_at + ttl_seconds,
            "jti": str(new_uuid7()),
        }
        return jwt.encode(
            payload,
            self._keys[self._active_kid],
            algorithm="HS256",
            headers={"kid": self._active_kid},
        )

    def decode(self, token: str) -> AccessTokenClaims:
        """Verify signature/expiry and return typed claims; raises UnauthorizedError."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise UnauthorizedError("Invalid access token.", code="unauthenticated") from exc

        kid = header.get("kid")
        if header.get("alg") != "HS256":
            raise UnauthorizedError("Unsupported token algorithm.", code="unauthenticated")

        secret = self._keys.get(kid) if isinstance(kid, str) else None
        if secret is None:
            # Reject unknown kid rather than falling back silently.
            raise UnauthorizedError("Unknown token signing key.", code="unauthenticated")

        try:
            payload = jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                options={"require": ["sub", "sid", "scp", "iat", "exp", "jti"]},
            )
            return AccessTokenClaims(
                user_id=uuid.UUID(str(payload["sub"])),
                session_family_id=uuid.UUID(str(payload["sid"])),
                scopes=frozenset(str(s) for s in payload["scp"]),
                jti=str(payload["jti"]),
                iat=int(payload["iat"]),
                exp=int(payload["exp"]),
                kid=kid if isinstance(kid, str) else None,
            )
        except jwt.ExpiredSignatureError as exc:
            raise UnauthorizedError("Access token expired.", code="token_expired") from exc
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise UnauthorizedError("Invalid access token.", code="unauthenticated") from exc


@dataclass(slots=True)
class RevocationCache:
    """In-memory revocation cache refreshed every 30 s (SEC-1 §3.2)."""

    ttl_seconds: float = REVOCATION_CACHE_TTL_SECONDS
    revoked_families: set[uuid.UUID] = field(default_factory=set)
    disabled_users: set[uuid.UUID] = field(default_factory=set)
    revoked_token_prefixes: set[str] = field(default_factory=set)
    _last_refresh: float = 0.0

    def is_stale(self, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        return (current - self._last_refresh) >= self.ttl_seconds

    def replace(
        self,
        *,
        revoked_families: set[uuid.UUID],
        disabled_users: set[uuid.UUID],
        revoked_token_prefixes: set[str],
        now: float | None = None,
    ) -> None:
        self.revoked_families = set(revoked_families)
        self.disabled_users = set(disabled_users)
        self.revoked_token_prefixes = set(revoked_token_prefixes)
        self._last_refresh = time.monotonic() if now is None else now

    def mark_family_revoked(self, family_id: uuid.UUID) -> None:
        self.revoked_families.add(family_id)

    def mark_user_disabled(self, user_id: uuid.UUID) -> None:
        self.disabled_users.add(user_id)

    def mark_token_prefix_revoked(self, prefix: str) -> None:
        self.revoked_token_prefixes.add(prefix)

    def is_family_revoked(self, family_id: uuid.UUID) -> bool:
        return family_id in self.revoked_families

    def is_user_disabled(self, user_id: uuid.UUID) -> bool:
        return user_id in self.disabled_users

    def is_token_prefix_revoked(self, prefix: str) -> bool:
        return prefix in self.revoked_token_prefixes
