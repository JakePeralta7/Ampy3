"""Errors raised by the sync service and its helpers."""

from src.app.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    SyncValidationError,
    UpstreamUnavailableError,
)


class SyncNotFoundError(NotFoundError):
    """Raised when a sync record is missing or not owned by the user."""

    default_message = "Sync not found"


class SyncConflictError(ConflictError):
    """Raised when an execution_id conflicts and no row can be resolved."""


class SyncEnqueueError(AppError):
    """Raised when the broker refuses the sync task."""

    status_code = 500
    default_message = "Failed to start sync job"


class SyncTargetUnavailableError(UpstreamUnavailableError):
    """Raised when the sync target cannot produce an answer (e.g. playlist URL)."""


__all__ = [
    "SyncConflictError",
    "SyncEnqueueError",
    "SyncNotFoundError",
    "SyncTargetUnavailableError",
    "SyncValidationError",
]
