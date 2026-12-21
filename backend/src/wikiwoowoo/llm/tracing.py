"""Langfuse Cloud tracing with mandatory SEC-4 pre-export redaction (OBS-3, D-72)."""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from uuid import UUID

from wikiwoowoo.core.logging import REDACTED, get_logger, redact_sensitive_fields

logger = get_logger(__name__)

LANGFUSE_TIMEOUT_SECONDS = 5

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_WWT_TOKEN_RE = re.compile(r"\bwwt_[A-Za-z0-9_]+\b")
_URL_CREDS_RE = re.compile(r"(postgres(?:ql)?://[^:\s]+:)[^@\s]+(@)", re.IGNORECASE)
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9\-_]{16,}|tvly-[A-Za-z0-9\-_]{12,}|AIza[0-9A-Za-z\-_]{20,})\b"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

_SENSITIVE_TRACE_KEYS: frozenset[str] = frozenset(
    {
        "email",
        "user_email",
        "authorization",
        "cookie",
        "cookies",
        "set-cookie",
        "password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "personal_token",
        "verification_token",
        "reset_token",
        "turnstile_token",
        "turnstile_secret_key",
        "secret",
        "token_pepper",
        "jwt_signing_key",
        "selftest_key",
        "api_key",
        "smtp_password",
        "db_app_url",
        "db_migrate_url",
        "client_ip",
        "ip_address",
        "raw_ip",
    }
)


def _is_sensitive_trace_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _SENSITIVE_TRACE_KEYS:
        return True
    if lowered.endswith(("_secret", "_password", "_api_key", "_email")):
        return True
    if lowered.endswith("_token") and not lowered.startswith("total_"):
        return True
    return False


def _mask_ipv4(match: re.Match[str]) -> str:
    candidate = match.group(0)
    try:
        ipaddress.IPv4Address(candidate)
    except ValueError:
        return candidate
    return REDACTED


def redact_trace_string(value: str) -> str:
    """Scrub emails, tokens, API keys, credentials, and IPv4s from trace text."""
    text = _BEARER_RE.sub(rf"\1{REDACTED}", value)
    text = _WWT_TOKEN_RE.sub(REDACTED, text)
    text = _URL_CREDS_RE.sub(rf"\1{REDACTED}\2", text)
    text = _API_KEY_RE.sub(REDACTED, text)
    text = _EMAIL_RE.sub(REDACTED, text)
    text = _IPV4_RE.sub(_mask_ipv4, text)
    return text


def redact_trace_data(data: Any, **_kwargs: Any) -> Any:
    """Pre-export Langfuse masking function enforcing SEC-4 and D-72.

    Strips emails, authorization/cookie headers, passwords, bearer/refresh/personal
    tokens (``wwt_*``), Turnstile tokens, secrets, API keys, and raw IPs.
    """
    if isinstance(data, dict):
        cleaned: dict[Any, Any] = {}
        for k, v in data.items():
            if isinstance(k, str) and _is_sensitive_trace_key(k):
                cleaned[k] = REDACTED
            else:
                cleaned[k] = redact_trace_data(v)
        return redact_sensitive_fields(None, "info", cleaned)
    if isinstance(data, list):
        return [redact_trace_data(item) for item in data]
    if isinstance(data, tuple):
        return tuple(redact_trace_data(item) for item in data)
    if isinstance(data, str):
        return redact_trace_string(data)
    return data


class LangfuseTracer:
    """Fault-isolated Langfuse Cloud client wrapper (ADR-008, D-72).

    All tracing/flush errors are caught and logged at WARNING; they never fail or
    stall a research run. Postgres remains the billing authority.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        host: str = "https://cloud.langfuse.com",
        public_key: str | None = None,
        secret_key: str | None = None,
        timeout_seconds: int = LANGFUSE_TIMEOUT_SECONDS,
        client: Any | None = None,
    ) -> None:
        self._enabled = bool(enabled and ((public_key and secret_key) or client is not None))
        self._host = host
        self._timeout_seconds = timeout_seconds
        self._client: Any | None = client

        if self._enabled and self._client is None:
            try:
                from langfuse import Langfuse

                self._client = Langfuse(
                    public_key=public_key,
                    secret_key=secret_key,
                    host=host,
                    timeout=timeout_seconds,
                    mask=redact_trace_data,
                )
            except Exception as exc:
                logger.warning(
                    "langfuse_init_failed",
                    host=host,
                    error_type=type(exc).__name__,
                )
                self._enabled = False
                self._client = None

    @property
    def enabled(self) -> bool:
        return self._enabled and self._client is not None

    def create_callback_handler(
        self,
        *,
        run_id: UUID,
        chat_id: UUID,
        user_id: UUID,
        mode: str,
        preset_id: str,
        flow_version: int,
    ) -> Any | None:
        """Create a per-run Langfuse CallbackHandler tagged with opaque IDs (never email)."""
        if not self.enabled:
            return None
        try:
            from langfuse.langchain import CallbackHandler

            return CallbackHandler(
                public_key=getattr(self._client, "public_key", None),
                update_trace=True,
            )
        except Exception as exc:
            logger.warning(
                "langfuse_callback_init_failed",
                run_id=str(run_id),
                chat_id=str(chat_id),
                user_id=str(user_id),
                mode=mode,
                preset_id=preset_id,
                flow_version=flow_version,
                error_type=type(exc).__name__,
            )
            return None

    def trace_metadata(
        self,
        *,
        run_id: UUID,
        chat_id: UUID,
        user_id: UUID,
        mode: str,
        preset_id: str,
        flow_version: int,
    ) -> dict[str, Any]:
        """Build LangChain ``config['metadata']`` payload with opaque identifiers only."""
        return {
            "langfuse_trace_id": str(run_id),
            "langfuse_session_id": str(chat_id),
            "langfuse_user_id": str(user_id),
            "langfuse_tags": [mode, preset_id, f"flow-v{flow_version}"],
            "run_id": str(run_id),
            "chat_id": str(chat_id),
            "user_id": str(user_id),
            "mode": mode,
            "preset_id": preset_id,
            "flow_version": flow_version,
        }

    def flush_safely(self) -> bool:
        """Flush pending Langfuse spans; drops on error without raising (ADR-008)."""
        if not self.enabled or self._client is None:
            return False
        try:
            self._client.flush()
            return True
        except Exception as exc:
            logger.warning(
                "langfuse_flush_failed",
                error_type=type(exc).__name__,
            )
            return False
