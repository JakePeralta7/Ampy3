"""API presentation for sync responses.

The service layer returns transport-neutral domain objects
(:mod:`src.app.services.sync_domain`); this module is the only place they
become HTTP schemas.
"""

from __future__ import annotations

from src.app.models import SyncRun
from src.app.schemas.playlists import TrackDetail, TrackSource, TrackTarget
from src.app.schemas.syncs import (
    MatchTrackResponse,
    PipelineStatusResponse,
    PipelineTargetStatus,
    PipelineTaskStatus,
    SyncDiffItem,
    SyncDiffResponse,
    SyncRunOut,
    SyncTracksResponse,
    SyncTriggerResponse,
    TargetOpenUrlResponse,
    UnmatchedTrackOut,
)
from src.app.services import sync_presenters as domain_presenters
from src.app.services.sync_domain import (
    DiffEntry,
    MatchQueued,
    PipelineView,
    SyncDiffView,
    TargetUrl,
    TrackDetailView,
    TracksListing,
    TrackTargetView,
    TriggerOutcome,
    UnmatchedTrack,
)


def track_target_out(target: TrackTargetView) -> TrackTarget:
    return TrackTarget(
        target_id=target.target_id,
        item_id=target.item_id,
        title=target.title,
        artist_name=target.artist_name,
        album_name=target.album_name,
        duration=target.duration,
        score=target.score,
    )


def track_detail_out(detail: TrackDetailView) -> TrackDetail:
    source = detail.source
    return TrackDetail(
        source=(
            TrackSource(
                source_id=source.source_id,
                item_id=source.item_id,
                title=source.title,
                artist_name=source.artist_name,
                album_name=source.album_name,
                duration_ms=source.duration_ms,
            )
            if source is not None
            else None
        ),
        targets=[track_target_out(target) for target in detail.targets],
    )


def tracks_listing_out(listing: TracksListing) -> SyncTracksResponse:
    return SyncTracksResponse(
        playlist_id=listing.playlist_id,
        source=listing.source,
        tracks=listing.tracks,
        matched_tracks=listing.matched_tracks,
        unmatched_tracks=listing.unmatched_tracks,
        track_details=[track_detail_out(detail) for detail in listing.track_details],
        total_count=listing.total_count,
        matched_count=listing.matched_count,
        failed_count=listing.failed_count,
        total_source_tracks=listing.total_source_tracks,
        match_rate=listing.match_rate,
        match_percentage=listing.match_percentage,
    )


def target_open_url_out(target_url: TargetUrl) -> TargetOpenUrlResponse:
    return TargetOpenUrlResponse(url=target_url.url)


def unmatched_track_out(track: UnmatchedTrack) -> UnmatchedTrackOut:
    return UnmatchedTrackOut(
        sync_id=track.sync_id,
        sync_name=track.sync_name,
        source_title=track.source_title,
        source_artist=track.source_artist,
        source_album=track.source_album,
        source_duration_ms=track.source_duration_ms,
    )


def sync_run_out(run: SyncRun) -> SyncRunOut:
    return SyncRunOut(
        id=run.id,
        sync_id=run.sync_id,
        target_id=run.target_id,
        status=run.status,
        matched_count=run.matched_count,
        failed_count=run.failed_count,
        error=run.error_message,
        created_at=run.created_at.isoformat() if run.created_at else None,
    )


def pipeline_status_out(view: PipelineView) -> PipelineStatusResponse:
    source_label = domain_presenters.get_source_display_name(view.source)
    detail = f"{view.track_count} track{'s' if view.track_count != 1 else ''}"
    return PipelineStatusResponse(
        sync_id=view.sync_id,
        source=view.source,
        playlist_title=view.playlist_title,
        track_count=view.track_count,
        orchestrator=PipelineTaskStatus(
            status=view.orchestrator.status,
            label=f"Fetch {source_label}",
            detail=detail,
            started_at=view.orchestrator.started_at,
            completed_at=view.orchestrator.completed_at,
        ),
        targets=[
            PipelineTargetStatus(
                run_id=target.run_id,
                target_id=target.target_id,
                status=target.status,
                matched_count=target.matched_count,
                failed_count=target.failed_count,
                error=target.error,
                created_at=target.created_at,
            )
            for target in view.targets
        ],
    )


def diff_entry_out(entry: DiffEntry) -> SyncDiffItem:
    return SyncDiffItem(
        source_title=entry.source_title,
        source_artist=entry.source_artist,
        source_album=entry.source_album,
        targets=[track_target_out(target) for target in entry.targets],
    )


def sync_diff_out(view: SyncDiffView) -> SyncDiffResponse:
    return SyncDiffResponse(
        added=[diff_entry_out(entry) for entry in view.added],
        removed=[diff_entry_out(entry) for entry in view.removed],
        unchanged=[diff_entry_out(entry) for entry in view.unchanged],
        from_run_id=view.from_run_id,
        to_run_id=view.to_run_id,
    )


def match_track_out(queued: MatchQueued, title: str) -> MatchTrackResponse:
    return MatchTrackResponse(
        matched=False,
        message=f"Match queued for '{title}'",
        task_id=queued.task_id,
    )


def trigger_out(outcome: TriggerOutcome) -> SyncTriggerResponse:
    return SyncTriggerResponse(
        message=outcome.message,
        task_id=outcome.task_id,
        status_url=outcome.status_url,
        sync_id=outcome.sync_id,
    )
