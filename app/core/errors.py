"""Domain errors that carry the HTTP status the API must answer with.

Services raise these instead of ``HTTPException`` so the domain layer stays
independent of FastAPI, and the mapping to status codes lives in exactly one
place (:mod:`app.api.error_handlers`).

The base exception subclasses ``quoin_web.fastapi.AppError`` so the shared
package owns the problem-envelope error shape, while this module keeps
Ampy3's status-based error hierarchy, default messages and legacy details.
"""

from __future__ import annotations

from typing import Any

from quoin_web.fastapi import AppError as _QuoinAppError

from app.core.problems import error_code_for_status


def _canonical_errors(details: Any) -> list[dict[str, str]] | None:
    """Normalize legacy AppError details into canonical field entries."""
    if not details:
        return None
    items: list[dict[str, str]] = []
    if isinstance(details, dict):
        for field, value in details.items():
            if isinstance(value, dict):
                items.append(
                    {
                        "field": str(field),
                        "code": str(value.get("code") or "invalid"),
                        "detail": str(
                            value.get("detail") or value.get("message") or value.get("msg") or value
                        ),
                    }
                )
            else:
                items.append({"field": str(field), "code": "invalid", "detail": str(value)})
    elif isinstance(details, list):
        for item in details:
            if isinstance(item, dict):
                items.append(
                    {
                        "field": str(item.get("field") or ""),
                        "code": str(item.get("code") or "invalid"),
                        "detail": str(item.get("detail") or item.get("message") or item),
                    }
                )
            else:
                items.append({"field": "", "code": "invalid", "detail": str(item)})
    else:
        items.append({"field": "", "code": "invalid", "detail": str(details)})
    return items or None


class AppError(_QuoinAppError):
    """Base class for errors that have a well-defined HTTP representation."""

    status_code: int = 500
    default_message: str = "Internal error"
    # Stable machine-readable code for the canonical problem envelope. When a
    # subclass leaves it unset the API derives one from the HTTP status.
    code: str | None = None  # type: ignore[assignment]

    def __init__(
        self,
        message: str | None = None,
        *,
        details: list[Any] | dict[str, Any] | None = None,
    ) -> None:
        self.details = details
        status = self.status_code
        code = self.code or error_code_for_status(status)
        # Ampy3 domain errors carry curated, client-safe messages (including
        # the fixed 5xx scheduler/broker messages), so keep them verbatim.
        super().__init__(
            code,
            message or self.default_message,
            status,
            errors=_canonical_errors(details),
            client_safe=True,
        )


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
