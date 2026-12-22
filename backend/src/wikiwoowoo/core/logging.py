"""JSON logs that never contain secrets, mail addresses or questions."""

from __future__ import annotations

import logging
import re
import socket
import sys
import traceback
from collections.abc import MutableMapping
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import structlog

from wikiwoowoo.core.errors import ConfigError

REDACTED = "[REDACTED]"

# Values under these keys never reach the logs.
# Token counts ('tokens', 'token_count') and 'token_prefix' are allowed.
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
    }
)

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_WWT_TOKEN_RE = re.compile(r"\bwwt_[A-Za-z0-9_]+\b")
_URL_CREDS_RE = re.compile(r"(postgres(?:ql)?://[^:\s]+:)[^@\s]+(@)", re.IGNORECASE)

_MAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

LOG_FILE_BYTES = 10_000_000
LOG_FILES_KEPT = 5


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
    return _MAIL_RE.sub(REDACTED, scrubbed)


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
    cleaned: dict[str, Any] = {}
    for key, value in event_dict.items():
        if _is_sensitive_key(key):
            cleaned[key] = REDACTED
        else:
            cleaned[key] = _redact_value(value)
    return cleaned


def _add_service_fields(service: str, instance_id: str) -> Any:
    def processor(_logger: Any, method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(UTC)
        event_dict.setdefault(
            "ts", now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
        )
        event_dict.setdefault("level", method_name.upper())
        event_dict.setdefault("service", service)
        event_dict.setdefault("instance_id", instance_id)
        return event_dict

    return processor


def _stack_without_messages(exc_info: Any) -> str:
    """Exception messages can quote a question or an answer; types and code lines cannot."""
    exc: BaseException | None = exc_info[1]
    parts: list[str] = []
    while exc is not None and len(parts) < 5:
        parts.append(f"{type(exc).__name__}\n{''.join(traceback.format_tb(exc.__traceback__))}")
        exc = exc.__cause__ or exc.__context__
    return "\n".join(parts)


def configure_logging(
    *,
    service: str = "api",
    instance_id: str | None = None,
    level: str = "INFO",
    stream: Any = None,
    log_dir: str = "",
) -> None:
    """Write JSON lines to stdout, and with ``log_dir`` also to ``<service>.log`` in it."""
    resolved_instance = instance_id or socket.gethostname()
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        _add_service_fields(service, resolved_instance),
        structlog.processors.ExceptionRenderer(_stack_without_messages),
        redact_sensitive_fields,
    ]
    # Lines of libraries, such as uvicorn's errors, get the same fields and the same redaction.
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    handlers: list[logging.Handler] = [
        logging.StreamHandler(stream if stream is not None else sys.stdout)
    ]
    if log_dir:
        # shortcut: one process per file, give each worker its own LOG_DIR when there are several.
        try:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            handlers.append(
                RotatingFileHandler(
                    Path(log_dir) / f"{service}.log",
                    maxBytes=LOG_FILE_BYTES,
                    backupCount=LOG_FILES_KEPT,
                    encoding="utf-8",
                )
            )
        except OSError as exc:
            raise ConfigError(f"Cannot write logs to LOG_DIR {log_dir}: {exc.strerror}") from exc
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(handlers=handlers, level=numeric_level, force=True)
    # It logs full addresses, and those of Wikipedia contain the search text.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    structlog.configure(
        processors=[*processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name) if name else structlog.get_logger()
