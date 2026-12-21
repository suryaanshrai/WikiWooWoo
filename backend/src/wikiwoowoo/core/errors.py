"""Domain exception hierarchy mapped to the standard HTTP error envelope."""

from __future__ import annotations

from typing import Any

from wikiwoowoo.core.ids import new_error_id


class AppError(Exception):
    """Base domain error producing the standard API error envelope (SEC-4)."""

    http_status: int = 500
    default_code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
        details: dict[str, Any] | None = None,
        error_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        if http_status is not None:
            self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds
        self.details: dict[str, Any] = details if details is not None else {}
        self.error_id = error_id or new_error_id()

    def to_envelope(self) -> dict[str, Any]:
        """Serialize into the canonical JSON error envelope."""
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "error_id": self.error_id,
            "details": self.details,
        }
        if self.retry_after_seconds is not None:
            payload["retry_after_seconds"] = self.retry_after_seconds
        return {"error": payload}


class BadRequestError(AppError):
    """HTTP 400 error for malformed requests, cursors, or tokens."""

    http_status = 400
    default_code = "invalid_request"


class UnauthorizedError(AppError):
    """HTTP 401 error for missing, expired, or invalid credentials/tokens."""

    http_status = 401
    default_code = "unauthenticated"


class ForbiddenError(AppError):
    """HTTP 403 error for disabled/unverified accounts, missing scopes, or CSRF failures."""

    http_status = 403
    default_code = "forbidden"


class NotFoundError(AppError):
    """HTTP 404 error (also returned for foreign-owned resources per MU-1)."""

    http_status = 404
    default_code = "not_found"


class ConflictError(AppError):
    """HTTP 409 error for idempotency mismatches or invalid state transitions."""

    http_status = 409
    default_code = "invalid_state"


class ValidationAppError(AppError):
    """HTTP 422 error for schema/input validation failures."""

    http_status = 422
    default_code = "validation_error"


class RateLimitedError(AppError):
    """HTTP 429 error for rate limits, daily quotas, or concurrent stream caps."""

    http_status = 429
    default_code = "rate_limited"


class ServiceCapacityError(AppError):
    """HTTP 503 error for global spend cap or Postgres unavailability."""

    http_status = 503
    default_code = "service_capacity_reached"


class ConfigError(AppError):
    """Startup or configuration validation error."""

    http_status = 500
    default_code = "configuration_error"
