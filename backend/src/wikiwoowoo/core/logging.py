"""Structured JSON logging with OBS-1 fields and SEC-4 / MU-1 redaction."""

from __future__ import annotations

import logging
import re
import socket
import sys
from collections.abc import MutableMapping
from datetime import UTC, datetime
from typing import Any

import structlog

REDACTED = "[REDACTED]"

# Keys that must never appear unredacted in logs (SEC-4, MU-1, OBS-1).
# Note: 'tokens' (e.g. token counts dict) and 'token_count'/'token_prefix' are allowed;
# 'token', 'access_token', 'refresh_token', 'personal_token', etc. are scrubbed.
SENSITIVE_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "question",
        "answer",
        "answers",
        "body_text",
        "body_html",
        "email_body",
        "passage",
        "passage_text",
        "passages",
        "password",
        "password_hash",
        "authorization",
        "cookie",
        "cookies",
        "set-cookie",
        "token",
        "access_token",
        "refresh_token",
        "personal_token",
        "verification_token",
        "reset_token",
        "secret",
        "secret_hash",
        "token_pepper",
        "api_key",
        "client_ip",
        "ip_address",
        "raw_ip",
        "raw_html",
        "wikitext",
        "db_app_url",
        "db_migrate_url",
        "jwt_signing_key",
        "selftest_key",
        "smtp_password",
        "turnstile_secret_key",
    }
)

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_WWT_TOKEN_RE = re.compile(r"\bwwt_[A-Za-z0-9_]+\b")
_URL_CREDS_RE = re.compile(r"(postgres(?:ql)?://[^:\s]+:)[^@\s]+(@)", re.IGNORECASE)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in SENSITIVE_EXACT_KEYS:
        return True
    if lowered.endswith(("_secret", "_password", "_api_key", "_raw_html")):
        return True
    if lowered.endswith("_token") and not lowered.startswith("total_"):
        return True
    return False


def _scrub_string(value: str) -> str:
    scrubbed = _BEARER_RE.sub(rf"\1{REDACTED}", value)
    scrubbed = _WWT_TOKEN_RE.sub(REDACTED, scrubbed)
    scrubbed = _URL_CREDS_RE.sub(rf"\1{REDACTED}\2", scrubbed)
    return scrubbed


def _redact_value(val: Any) -> Any:
    if isinstance(val, dict):
        return {
            k: REDACTED if isinstance(k, str) and _is_sensitive_key(k) else _redact_value(v)
            for k, v in val.items()
        }
    if isinstance(val, (list, tuple)):
        return [_redact_value(item) for item in val]
    if isinstance(val, str):
        return _scrub_string(val)
    return val


def redact_sensitive_fields(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> dict[str, Any]:
    """Structlog processor stripping forbidden SEC-4/MU-1 fields and inline credentials."""
    cleaned: dict[str, Any] = {}
    for key, value in event_dict.items():
        if _is_sensitive_key(key):
            cleaned[key] = REDACTED
        else:
            cleaned[key] = _redact_value(value)
    return cleaned


def _add_service_fields(service: str, instance_id: str) -> Any:
    def processor(
        _logger: Any, method_name: str, event_dict: dict[str, Any]
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        event_dict.setdefault(
            "ts", now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
        )
        event_dict.setdefault("level", method_name.upper())
        event_dict.setdefault("service", service)
        event_dict.setdefault("instance_id", instance_id)
        return event_dict

    return processor


def configure_logging(
    *,
    service: str = "api",
    instance_id: str | None = None,
    level: str = "INFO",
    stream: Any = None,
) -> None:
    """Configure structlog to emit single-line redacted JSON logs (OBS-1, SEC-4)."""
    resolved_instance = instance_id or socket.gethostname()
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    target_stream = stream if stream is not None else sys.stdout

    logging.basicConfig(
        format="%(message)s",
        stream=target_stream,
        level=numeric_level,
        force=True,
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_service_fields(service, resolved_instance),
            structlog.processors.format_exc_info,
            redact_sensitive_fields,
            structlog.processors.JSONRenderer(sort_keys=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=target_stream),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> Any:
    """Return a bound structlog logger."""
    return structlog.get_logger(name) if name else structlog.get_logger()
