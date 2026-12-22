"""Password hashing and the checks for passwords, addresses and names."""

from __future__ import annotations

import re
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from wikiwoowoo.core.errors import ValidationAppError

# OWASP minimum argon2id parameters: 19 MiB memory, 2 iterations, 1 parallelism.
_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=19456,
    parallelism=1,
    hash_len=32,
    salt_len=16,
)

_DUMMY_HASH = _HASHER.hash("dummy-password-for-timing-equalization-only")

_EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

# In lower case.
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
    return _HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_password_constant_time(password: str, password_hash: str | None) -> bool:
    """Take the same time for an unknown user, so timing does not show which accounts exist."""
    if password_hash is None:
        verify_password(password, _DUMMY_HASH)
        return False
    return verify_password(password, password_hash)


def _field_error(field_name: str, message: str, field_message: str) -> ValidationAppError:
    field = {"loc": ["body", field_name], "msg": field_message, "type": "value_error"}
    return ValidationAppError(message, details={"fields": [field]})


def validate_password_policy(password: str, *, field_name: str = "password") -> None:
    if not 10 <= len(password) <= 128:
        raise _field_error(
            field_name,
            "Password must be between 10 and 128 characters.",
            "must be between 10 and 128 characters",
        )
    if password.lower() in COMMON_BREACHED_PASSWORDS:
        raise _field_error(
            field_name,
            "This password is too common or has appeared in known breaches.",
            "password is too common or breached",
        )


def normalize_email(email: str) -> str:
    """Trim and check an address and put its domain in lower case."""
    trimmed = email.strip()
    local, _, domain = trimmed.rpartition("@")
    too_long = len(trimmed) > 254 or len(local) > 64 or len(domain) > 253
    if too_long or not _EMAIL_RE.fullmatch(trimmed):
        raise _field_error("email", "Invalid email address.", "invalid email address")
    return f"{local}@{domain.lower()}"


def validate_clean_name(value: str, *, field_name: str, max_len: int) -> str:
    """Trim a name or title and refuse control characters."""
    cleaned = value.strip()
    if not 1 <= len(cleaned) <= max_len:
        raise _field_error(
            field_name,
            f"{field_name} must be between 1 and {max_len} characters.",
            f"must be between 1 and {max_len} characters",
        )
    if any(unicodedata.category(ch).startswith("C") for ch in cleaned):
        raise _field_error(
            field_name,
            f"{field_name} must not contain control characters.",
            "must not contain control characters",
        )
    return cleaned
