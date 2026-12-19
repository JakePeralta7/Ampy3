"""Sync request/response schemas."""

from typing import Any

from pydantic import BaseModel, Field

from src.app.constants import DEFAULT_SOURCE, DEFAULT_TARGET
from src.app.schemas.playlists import TrackDetail, TrackTarget


class SyncTriggerRequest(BaseModel):
    """Request body for triggering a sync."""

    playlist_url: str = Field(..., max_length=2048, description="URL of the source playlist")
    source: str = Field(default=DEFAULT_SOURCE, max_length=50, description="Source platform")
    target_id: str = Field(default=DEFAULT_TARGET, max_length=50, description="Target platform")
    target_playlist_name: str | None = Field(
        default=None, max_length=255, description="Name for the target playlist"
    )
    schedule_id: int | None = Field(
        default=None,
        description="Link result to an existing scheduled sync record",
    )
    execution_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "Idempotency key (UUID). If provided with same user, "
            "returns existing sync (200 OK). Omit to auto-generate."
        ),
    )


class SyncTriggerResponse(BaseModel):
    """Response after triggering a sync."""

    message: str
    task_id: str | None = None  # None if returning existing sync (idempotent)
    status_url: str | None = None  # None if returning existing sync
    sync_id: int | None = None  # Set when returning existing sync


class TaskStatusResponse(BaseModel):
    """Celery status payload for a sync task.

    The task id is the caller's; the result is the Celery payload, which is
    opaque here (None until the task is ready).
    """

    task_id: str
    status: str
    ready: bool
    result: Any = None


class SyncTracksResponse(BaseModel):
    """Full track listing for a sync record."""

    playlist_id: str
    source: str
    tracks: list[dict[str, Any]]
    matched_tracks: list[dict[str, Any]]
    unmatched_tracks: list[dict[str, Any]]
    track_details: list[TrackDetail]
    total_count: int
    matched_count: int
    failed_count: int
    total_source_tracks: int
    match_rate: str
    match_percentage: int


class MatchTrackInput(BaseModel):
    """Input for matching a track to a target library."""

    # Bounds mirror the String(255) track columns these values are
    # persisted into by the match worker.
    title: str = Field(max_length=255)
    artist_name: str = Field(default="", max_length=255)
    album_name: str | None = Field(default=None, max_length=255)


class MatchTrackResponse(BaseModel):
    """Response after matching a track."""

    matched: bool
    message: str
    track: dict[str, Any] | None = None
    task_id: str | None = None


class UnmatchedTrackOut(BaseModel):
    """An unmatched track from a recent sync."""

    sync_id: int
    sync_name: str
    source_title: str | None = None
    source_artist: str | None = None
    source_album: str | None = None
    source_duration_ms: int | None = None


class SyncRunOut(BaseModel):
    """A single sync run record."""

    id: int
    sync_id: int
    target_id: str
    status: str
    matched_count: int
    failed_count: int
    error: str | None = None
    created_at: str | None = None


class TargetOpenUrlResponse(BaseModel):
    """URL to open a synced playlist in the target's web app."""

    url: str | None = None


class SyncDiffItem(BaseModel):
    """A single track in a sync diff."""

    source_title: str | None = None
    source_artist: str | None = None
    source_album: str | None = None
    targets: list[TrackTarget] = []


class SyncDiffResponse(BaseModel):
    """Diff between two sync runs."""

    added: list[SyncDiffItem]
    removed: list[SyncDiffItem]
    unchanged: list[SyncDiffItem]
    from_run_id: int
    to_run_id: int


class PipelineTaskStatus(BaseModel):
    """Pipeline phase status for the fetch (orchestrator) stage."""

    task_id: str | None = None
    status: str
    label: str
    detail: str | None = None
    started_at: str | None = None
    completed_at: str | None = None


class PipelineTargetStatus(BaseModel):
    """Per-target pipeline status (match + finalize stage)."""

    run_id: int
    target_id: str
    status: str
    matched_count: int = 0
    failed_count: int = 0
    error: str | None = None
    created_at: str | None = None


class PipelineStatusResponse(BaseModel):
    """Full pipeline view for a single sync execution."""

    sync_id: int
    source: str
    playlist_title: str | None = None
    track_count: int = 0
    orchestrator: PipelineTaskStatus
    targets: list[PipelineTargetStatus]
