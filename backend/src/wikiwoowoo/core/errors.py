"""Errors the API turns into HTTP responses."""

from __future__ import annotations

from typing import Any

from wikiwoowoo.core.ids import new_error_id


class AppError(Exception):
    """Base class: carries the HTTP status, a stable code and safe details for the client."""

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
    http_status = 400
    default_code = "invalid_request"


class UnauthorizedError(AppError):
    http_status = 401
    default_code = "unauthenticated"


class ForbiddenError(AppError):
    http_status = 403
    default_code = "forbidden"


class NotFoundError(AppError):
    """Also raised for things that belong to another user, so nobody learns that they exist."""

    http_status = 404
    default_code = "not_found"


class ConflictError(AppError):
    http_status = 409
    default_code = "invalid_state"


class ValidationAppError(AppError):
    http_status = 422
    default_code = "validation_error"


class RateLimitedError(AppError):
    http_status = 429
    default_code = "rate_limited"


class ServiceCapacityError(AppError):
    http_status = 503
    default_code = "service_capacity_reached"


class ConfigError(AppError):
    """A setting or config file is wrong; the process must not start."""

    http_status = 500
    default_code = "configuration_error"
