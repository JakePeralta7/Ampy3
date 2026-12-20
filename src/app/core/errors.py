"""Domain errors that carry the HTTP status the API must answer with.

Services raise these instead of ``HTTPException`` so the domain layer stays
independent of FastAPI, and the mapping to status codes lives in exactly one
place (:mod:`src.app.api.error_handlers`).
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class for errors that have a well-defined HTTP representation."""

    status_code: int = 500
    default_message: str = "Internal error"
    # Stable machine-readable code for the canonical problem envelope. When a
    # subclass leaves it unset the API derives one from the HTTP status.
    code: str | None = None

    def __init__(
        self,
        message: str | None = None,
        *,
        details: list[Any] | dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.details = details
        super().__init__(self.message)


class NotFoundError(AppError):
    """The requested resource does not exist (or is not visible to the caller)."""

    status_code = 404
    default_message = "Not found"


class ValidationFailedError(AppError):
    """The request is well-formed but its content is not acceptable."""

    status_code = 422
    default_message = "Validation failed"


class SyncValidationError(ValidationFailedError):
    """A sync request or pipeline input is permanently invalid.

    One class for both the API request path and the worker pipeline: a
    validation failure can never succeed on retry, so the worker's
    non-retry branch catches every instance instead of only its own copy.
    """


class BadRequestError(AppError):
    """The request cannot be processed as sent (malformed values, unknown keys)."""

    status_code = 400
    default_message = "Bad request"


class UnknownTargetError(ValidationFailedError):
    """A target id was supplied that is not a registered sync target."""

    default_message = "Unknown target"
    code = "unknown_target"


class UnauthorizedError(AppError):
    """The caller is not authenticated (no valid session / not configured)."""

    status_code = 401
    default_message = "Unauthorized"


class ForbiddenError(AppError):
    """The caller is authenticated but not allowed to perform this action."""

    status_code = 403
    default_message = "Forbidden"


class RateLimitedError(AppError):
    """The caller exceeded a rate-limit bucket."""

    status_code = 429
    default_message = "Too many requests. Try again shortly."


class ServiceUnavailableError(AppError):
    """A required dependency (e.g. the rate limiter's Valkey) is unavailable."""

    status_code = 503
    default_message = "Service unavailable. Try again shortly."


class ConflictError(AppError):
    """The request conflicts with the current state."""

    status_code = 409
    default_message = "Conflict"


class TargetNotConfiguredError(ConflictError):
    """The target exists but its required configuration is missing."""

    default_message = "Target not configured"
    code = "target_not_configured"


class UpstreamUnavailableError(AppError):
    """A dependency (Plex, Jellyfin, a music source, ...) could not answer."""

    status_code = 502
    default_message = "Upstream service unavailable"


class RuleConfigError(AppError):
    """A persisted match rule is invalid and can never succeed as-is.

    Recorded with the offending rule's identity so the sync failure points at
    the rule the user must fix.  Non-retryable: re-running the same sync
    against the same broken rule cannot succeed.
    """

    status_code = 422
    default_message = "Match rule configuration is invalid"
    code = "rule_config_error"

    def __init__(
        self,
        message: str | None = None,
        *,
        details: list[Any] | dict[str, Any] | None = None,
        rule_id: int | None = None,
        rule_name: str | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.rule_id = rule_id
        self.rule_name = rule_name
