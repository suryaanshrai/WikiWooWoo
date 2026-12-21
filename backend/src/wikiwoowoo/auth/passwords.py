"""Password hashing (argon2id), validation policies, and email normalization (SEC-1, SEC-2)."""

from __future__ import annotations

import re
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from wikiwoowoo.core.errors import ValidationAppError

# OWASP minimum argon2id parameters: 19 MiB memory, 2 iterations, 1 parallelism.
_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=19456,
    parallelism=1,
    hash_len=32,
    salt_len=16,
)

# Pre-computed dummy hash for constant-time verification when an email is unknown.
_DUMMY_HASH = _HASHER.hash("dummy-password-for-timing-equalization-only")

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")

# Bundled list of common / breached passwords (lowercased).
COMMON_BREACHED_PASSWORDS: frozenset[str] = frozenset(
    {
        "1234567890",
        "12345678901",
        "123456789012",
        "0987654321",
        "password123",
        "password1234",
        "password123!",
        "p@ssw0rd123",
        "qwerty1234",
        "qwerty12345",
        "qwertyuiop",
        "letmein123",
        "letmein1234",
        "welcome123",
        "welcome1234",
        "admin12345",
        "iloveyou123",
        "football123",
        "baseball123",
        "dragon1234",
        "monkey1234",
        "master1234",
        "sunshine12",
        "princess12",
        "trustno123",
        "changeme12",
        "changeme123",
        "secret1234",
        "superman12",
        "starwars12",
        "passw0rd12",
        "aaaaaaaaaa",
        "0000000000",
        "1111111111",
    }
)


def hash_password(password: str) -> str:
    """Hash a plaintext password using argon2id (>=19 MiB, t=2, p=1)."""
    return _HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an argon2id hash."""
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password_constant_time(password: str, password_hash: str | None) -> bool:
    """Run argon2id verification even when no user record exists (timing safety)."""
    if password_hash is None:
        verify_password(password, _DUMMY_HASH)
        return False
    return verify_password(password, password_hash)


def needs_rehash(password_hash: str) -> bool:
    """Return True if an existing argon2id hash should be upgraded."""
    try:
        return _HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def validate_password_policy(password: str, *, field_name: str = "password") -> str:
    """Validate NIST-style password policy: 10..128 chars, not in breached list."""
    if not (10 <= len(password) <= 128):
        raise ValidationAppError(
            "Password must be between 10 and 128 characters.",
            details={
                "fields": [
                    {
                        "loc": ["body", field_name],
                        "msg": "must be between 10 and 128 characters",
                        "type": "value_error",
                    }
                ]
            },
        )
    if password.lower() in COMMON_BREACHED_PASSWORDS:
        raise ValidationAppError(
            "This password is too common or has appeared in known breaches.",
            details={
                "fields": [
                    {
                        "loc": ["body", field_name],
                        "msg": "password is too common or breached",
                        "type": "value_error",
                    }
                ]
            },
        )
    return password


def normalize_email(email: str) -> str:
    """Validate basic RFC 5322 email syntax, trim whitespace, and lowercase domain."""
    trimmed = email.strip()
    if not trimmed or len(trimmed) > 254 or "@" not in trimmed:
        raise ValidationAppError(
            "Invalid email address.",
            details={
                "fields": [
                    {
                        "loc": ["body", "email"],
                        "msg": "invalid email address",
                        "type": "value_error",
                    }
                ]
            },
        )
    if not _EMAIL_RE.match(trimmed):
        raise ValidationAppError(
            "Invalid email address.",
            details={
                "fields": [
                    {
                        "loc": ["body", "email"],
                        "msg": "invalid email address",
                        "type": "value_error",
                    }
                ]
            },
        )
    local, domain = trimmed.rsplit("@", 1)
    if not local or len(local) > 64 or not domain or len(domain) > 253:
        raise ValidationAppError(
            "Invalid email address.",
            details={
                "fields": [
                    {
                        "loc": ["body", "email"],
                        "msg": "invalid email address",
                        "type": "value_error",
                    }
                ]
            },
        )
    return f"{local}@{domain.lower()}"


def validate_clean_name(value: str, *, field_name: str, max_len: int = 60) -> str:
    """Validate a display or token name: 1..max_len chars, no control characters."""
    cleaned = value.strip()
    if not (1 <= len(cleaned) <= max_len):
        raise ValidationAppError(
            f"{field_name} must be between 1 and {max_len} characters.",
            details={
                "fields": [
                    {
                        "loc": ["body", field_name],
                        "msg": f"must be between 1 and {max_len} characters",
                        "type": "value_error",
                    }
                ]
            },
        )
    if any(unicodedata.category(ch).startswith("C") for ch in cleaned):
        raise ValidationAppError(
            f"{field_name} must not contain control characters.",
            details={
                "fields": [
                    {
                        "loc": ["body", field_name],
                        "msg": "must not contain control characters",
                        "type": "value_error",
                    }
                ]
            },
        )
    return cleaned
