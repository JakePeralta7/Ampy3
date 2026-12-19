"""Transport-neutral domain objects returned by the sync service.

The API layer maps these to HTTP schemas (:mod:`src.app.api.presenters.syncs`);
services never import ``src.app.schemas``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.app.constants import DEFAULT_SOURCE, DEFAULT_TARGET


@dataclass(slots=True)
class TrackTargetView:
    """Matched track in a target media library."""

    target_id: str
    item_id: str
    title: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration: int | None = None
    score: float | None = None


@dataclass(slots=True)
class TrackSourceView:
    """Source track metadata."""

    source_id: str
    item_id: str | None = None
    title: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration_ms: int | None = None


@dataclass(slots=True)
class TrackDetailView:
    """Detailed track info with source and targets."""

    source: TrackSourceView | None = None
    targets: list[TrackTargetView] = field(default_factory=list)


@dataclass(slots=True)
class TracksListing:
    """Full track listing for a sync record."""

    playlist_id: str
    source: str
    tracks: list[dict[str, Any]]
    matched_tracks: list[dict[str, Any]]
    unmatched_tracks: list[dict[str, Any]]
    track_details: list[TrackDetailView]
    total_count: int
    matched_count: int
    failed_count: int
    total_source_tracks: int
    match_rate: str
    match_percentage: int


@dataclass(slots=True)
class UnmatchedTrack:
    """An unmatched track from a recent sync."""

    sync_id: int
    sync_name: str
    source_title: str | None = None
    source_artist: str | None = None
    source_album: str | None = None
    source_duration_ms: int | None = None


@dataclass(slots=True)
class TargetUrl:
    """URL to open a synced playlist in the target's web app."""

    url: str | None = None


@dataclass(slots=True)
class DiffEntry:
    """A single track in a sync diff."""

    source_title: str | None = None
    source_artist: str | None = None
    source_album: str | None = None
    targets: list[TrackTargetView] = field(default_factory=list)


@dataclass(slots=True)
class SyncDiffView:
    """Diff between two sync runs."""

    added: list[DiffEntry]
    removed: list[DiffEntry]
    unchanged: list[DiffEntry]
    from_run_id: int
    to_run_id: int


@dataclass(slots=True)
class PipelineTaskView:
    """Pipeline phase status for the fetch (orchestrator) stage."""

    status: str
    started_at: str | None = None
    completed_at: str | None = None


@dataclass(slots=True)
class PipelineTargetView:
    """Per-target pipeline status (match + finalize stage)."""

    run_id: int
    target_id: str
    status: str
    matched_count: int = 0
    failed_count: int = 0
    error: str | None = None
    created_at: str | None = None


@dataclass(slots=True)
class PipelineView:
    """Full pipeline view for a single sync execution."""

    sync_id: int
    source: str
    playlist_title: str | None
    track_count: int
    orchestrator: PipelineTaskView
    targets: list[PipelineTargetView]


@dataclass(slots=True)
class MatchQueued:
    """A match task accepted by the dispatcher."""

    task_id: str


@dataclass(frozen=True, slots=True)
class TriggerSyncCommand:
    """Caller-supplied trigger parameters (the API request, transport-free)."""

    playlist_url: str
    source: str = DEFAULT_SOURCE
    target_id: str = DEFAULT_TARGET
    target_playlist_name: str | None = None
    schedule_id: int | None = None
    execution_id: str | None = None


@dataclass(slots=True)
class TriggerOutcome:
    """Result of a sync trigger, mapped to the API response by the router."""

    message: str
    task_id: str | None = None
    status_url: str | None = None
    sync_id: int | None = None
