"""Scheduled sync request/response schemas."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel, Field, field_validator

from src.app.constants import DEFAULT_TARGET

# Absolute ceiling for the bulk ID list shape (Settings.max_bulk_operations has
# le=1000). The live UI-owned limit is pushed in by the API dependency
# (``api.deps.apply_bulk_limit``) from the settings service, so changing the
# setting still applies without a restart while this module never reads the
# mutable settings singleton itself.
_BULK_IDS_HARD_MAX = 1000

_bulk_limit: ContextVar[int | None] = ContextVar("ampy3_bulk_limit", default=None)


@contextmanager
def bulk_limit_scope(limit: int) -> Iterator[None]:
    """Bind *limit* for bulk-schema validation in the current context."""
    token = _bulk_limit.set(limit)
    try:
        yield
    finally:
        _bulk_limit.reset(token)


def _check_bulk_limit(value: list[int]) -> list[int]:
    limit = _bulk_limit.get()
    if limit is not None and len(value) > limit:
        raise ValueError(f"At most {limit} schedule IDs can be selected per bulk action")
    return value


class CreateScheduledSyncInput(BaseModel):
    """Input schema for creating a scheduled sync."""

    source: str = Field(..., max_length=50, description="Source platform (e.g. youtube_music)")
    target_ids: list[str] = Field(
        default=[DEFAULT_TARGET],
        min_length=1,
        description="Target platforms (e.g. ['Plex', 'Jellyfin'])",
    )
    source_url: str = Field(..., max_length=2048, description="URL of the source playlist")
    target_playlist_name: str = Field(
        ..., min_length=1, max_length=255, description="Name for the playlist"
    )
    schedule_interval: str = Field(
        ..., max_length=20, description="Sync interval (e.g. daily, weekly, every_6h)"
    )


class UpdateScheduledSyncInput(BaseModel):
    """Input schema for updating a scheduled sync.

    ``target_ids`` must not be empty: an empty list would delete every target
    row and silently fall back to the default target at sync time.
    """

    target_ids: list[str] | None = Field(default=None, min_length=1)
    target_playlist_name: str | None = Field(default=None, min_length=1, max_length=255)
    schedule_interval: str | None = Field(default=None, max_length=20)
    is_active: bool | None = None


class ScheduledSyncOut(BaseModel):
    """Output schema for a scheduled sync."""

    id: int
    source: str
    target_ids: list[str]
    source_url: str
    target_playlist_name: str
    schedule_interval: str
    is_active: bool
    last_synced_at: str | None = None
    next_sync_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    error_message: str | None = None
    status: str | None = None


class SyncNowResponse(BaseModel):
    """Response after manually triggering a sync."""

    task_id: str
    message: str


class SchedulerReloadResponse(BaseModel):
    """Response after reloading the scheduler."""

    message: str


# ─── Bulk actions ────────────────────────────────────────────────


class BulkSyncNowInput(BaseModel):
    """Input for bulk sync-now action."""

    ids: list[int] = Field(
        ...,
        min_length=1,
        max_length=_BULK_IDS_HARD_MAX,
        description="Schedule IDs to sync",
    )

    @field_validator("ids")
    @classmethod
    def _within_bulk_limit(cls, value: list[int]) -> list[int]:
        return _check_bulk_limit(value)


class BulkToggleActiveInput(BaseModel):
    """Input for bulk toggle-active action."""

    ids: list[int] = Field(
        ...,
        min_length=1,
        max_length=_BULK_IDS_HARD_MAX,
        description="Schedule IDs to update",
    )
    is_active: bool = Field(..., description="New active state")

    @field_validator("ids")
    @classmethod
    def _within_bulk_limit(cls, value: list[int]) -> list[int]:
        return _check_bulk_limit(value)


class BulkDeleteInput(BaseModel):
    """Input for bulk delete action."""

    ids: list[int] = Field(
        ...,
        min_length=1,
        max_length=_BULK_IDS_HARD_MAX,
        description="Schedule IDs to delete",
    )

    @field_validator("ids")
    @classmethod
    def _within_bulk_limit(cls, value: list[int]) -> list[int]:
        return _check_bulk_limit(value)


class BulkResponse(BaseModel):
    """Response after a bulk action."""

    processed: int
    task_ids: list[str] | None = None
    skipped_ids: list[int] = []
