"""JSON logs that never contain credentials."""

from __future__ import annotations

import logging
import re
import socket
import sys
from collections.abc import MutableMapping
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import structlog

from wikiwoowoo.core.errors import ConfigError

REDACTED = "[REDACTED]"

LOG_FILE_BYTES = 10_000_000
LOG_FILES_KEPT = 5

_CREDENTIAL_NAME = (
    r"[\w-]*(?:password|secret|token|pepper|cookies?|authorization"
    r"|(?:api|signing|selftest|secret|private)_key)(?:_hash)?"
)
_CREDENTIAL_NAME_RE = re.compile(_CREDENTIAL_NAME, re.IGNORECASE)
# What to keep before the secret, the secret, what to keep after it.
_CREDENTIAL_TEXTS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(\bBearer\s+)(?=\S*\d)[A-Za-z0-9\-._~+/]{8,}=*()",
        r"(://[^:/@\s]*:)[^@/\s]+(@)",
        # The links in the mails that verify an address or reset a password.
        r"([?&]token=)[\w.~%-]+()",
        # A field of a JSON text, also when that text is itself quoted in another one.
        rf"(\"{_CREDENTIAL_NAME}\\*\"\s*:\s*\\*\")[^\"\\]+()",
        r"()\b(?:wwt_\w+|(?:sk|pk)-[\w-]{16,}|AIza[\w-]{30,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)()",
    )
)
_known_secrets: set[str] = set()


def never_show(secret: str) -> None:
    """Remove this value from everything that is logged or traced from now on."""
    # Shorter values are placeholders, and would also match inside normal words.
    if len(secret) >= 8:
        _known_secrets.add(secret)


def redact_text(text: str) -> str:
    """Remove credentials from a text; everything else may be shown."""
    for secret in _known_secrets:
        text = text.replace(secret, REDACTED)
    for pattern in _CREDENTIAL_TEXTS:
        text = pattern.sub(rf"\1{REDACTED}\2", text)
    return text


def _redact_value(val: Any) -> Any:
    if isinstance(val, dict):
        return {k: _redact_field(k, v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_redact_value(item) for item in val]
    return redact_text(val) if isinstance(val, str) else val


def _redact_field(key: Any, val: Any) -> Any:
    # A number under such a name is a count of tokens.
    if (
        val is not None
        and not isinstance(val, int | float)
        and _CREDENTIAL_NAME_RE.fullmatch(str(key))
    ):
        return REDACTED
    return _redact_value(val)


def redact_credentials(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> dict[str, Any]:
    return {key: _redact_field(key, value) for key, value in event_dict.items()}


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
        structlog.processors.format_exc_info,
        redact_credentials,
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
    # Their line per request repeats our own lines about Wikipedia and the models.
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)

    structlog.configure(
        processors=[*processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name) if name else structlog.get_logger()
