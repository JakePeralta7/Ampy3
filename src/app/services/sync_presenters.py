"""Pure presenters for sync service results.

These functions do no I/O: they turn ORM rows already loaded by
:class:`~src.app.services.sync_service.SyncService` into transport-neutral
domain objects (:mod:`src.app.services.sync_domain`). The API layer maps
those to HTTP schemas; this module imports no ``src.app.schemas``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from src.app.constants import (
    SOURCE_DEEZER,
    SOURCE_DEEZER_DISPLAY,
    SOURCE_YOUTUBE_MUSIC,
    SOURCE_YOUTUBE_MUSIC_DISPLAY,
)
from src.app.models import PlaylistTrack, ScheduledPlaylistSync, SyncRun
from src.app.services.sync_domain import (
    DiffEntry,
    TrackDetailView,
    TracksListing,
    TrackSourceView,
    TrackTargetView,
)


class _TargetLike(Protocol):
    """A match row: PlaylistTrackTarget or SyncRunTrackTarget."""

    target_id: str
    item_id: str
    title: str | None
    artist_name: str | None
    album_name: str | None
    duration: int | None


class _TrackLike(Protocol):
    """A source track carrying match rows: PlaylistTrack or SyncRunTrack."""

    source_title: str | None
    source_artist: str | None
    source_album: str | None

    @property
    def targets(self) -> Sequence[_TargetLike]: ...


# A fetch phase that still says "running" after this long is stale: the worker
# that owned it died and no further update will arrive.
STALE_FETCH_PHASE_SECONDS = 1800

SOURCE_DISPLAY_NAMES = {
    SOURCE_YOUTUBE_MUSIC: SOURCE_YOUTUBE_MUSIC_DISPLAY,
    SOURCE_DEEZER: SOURCE_DEEZER_DISPLAY,
}


def get_source_display_name(source: str) -> str:
    return SOURCE_DISPLAY_NAMES.get(source, source)


def track_targets(track: _TrackLike) -> list[TrackTargetView]:
    return [
        TrackTargetView(
            target_id=t.target_id,
            item_id=t.item_id or "",
            title=t.title,
            artist_name=t.artist_name,
            album_name=t.album_name,
            duration=t.duration,
            score=getattr(t, "match_score", None),
        )
        for t in track.targets
    ]


def sync_diff_item(track: _TrackLike) -> DiffEntry:
    return DiffEntry(
        source_title=track.source_title,
        source_artist=track.source_artist,
        source_album=track.source_album,
        targets=track_targets(track),
    )


def build_tracks_listing(
    sync_record: ScheduledPlaylistSync,
    playlist_id: str,
    *,
    totals: tuple[int, int] | None = None,
    rows: Sequence[PlaylistTrack] | None = None,
) -> TracksListing:
    """Build the tracks listing from the loaded rows.

    ``totals=(total, matched)`` overrides the counts when only one page
    of tracks was loaded (paginated read): the per-track lists then hold
    just the page, while counts/rate describe the whole playlist.

    ``rows`` supplies the track rows explicitly for the paginated read.
    Callers must pass rows this way instead of assigning a page subset
    onto ``sync_record.tracks``: that collection is
    ``cascade="all, delete-orphan"``, so assigning a subset would mark
    every non-page track for deletion on the next flush -- a GET must
    never mutate the persistent collection.
    """
    all_rows = list(rows) if rows is not None else list(sync_record.tracks)
    matched_rows = [r for r in all_rows if r.targets]
    unmatched_rows = [r for r in all_rows if not r.targets]
    if totals is None:
        matched_count = len(matched_rows)
        failed_count = len(unmatched_rows)
    else:
        _total_override, matched_count = totals
        failed_count = max(0, _total_override - matched_count)

    track_details: list[TrackDetailView] = []
    formatted_all: list[dict[str, Any]] = []
    for r in all_rows:
        targets = track_targets(r)
        is_matched = len(targets) > 0
        if is_matched:
            first_target = targets[0]
            formatted_all.append(
                {
                    "item_id": first_target.item_id,
                    "title": first_target.title or r.source_title or "Unknown",
                    "artist_name": first_target.artist_name or r.source_artist or "Unknown",
                    "album_name": first_target.album_name or r.source_album or "Unknown",
                    "duration": (
                        first_target.duration
                        if first_target.duration is not None
                        else (r.source_duration_ms // 1000 if r.source_duration_ms else 0)
                    ),
                    "status": "matched",
                    "match_rate": "✓ Matched",
                }
            )
        else:
            formatted_all.append(
                {
                    "title": r.source_title or "Unknown",
                    "artist_name": r.source_artist or "Unknown",
                    "album_name": r.source_album or "Unknown",
                    "duration": (r.source_duration_ms // 1000) if r.source_duration_ms else 0,
                    "status": "unmatched",
                    "match_rate": "✗ Unmatched",
                }
            )
        track_details.append(
            TrackDetailView(
                source=TrackSourceView(
                    source_id=SOURCE_DISPLAY_NAMES.get(sync_record.source, sync_record.source),
                    item_id=r.item_id,
                    title=r.source_title,
                    artist_name=r.source_artist,
                    album_name=r.source_album,
                    duration_ms=r.source_duration_ms,
                ),
                targets=targets,
            )
        )

    formatted_matched = [t for t in formatted_all if t["status"] == "matched"]
    formatted_unmatched = [t for t in formatted_all if t["status"] == "unmatched"]

    total_tracks = totals[0] if totals is not None else matched_count + failed_count
    match_rate = f"{matched_count}/{total_tracks}" if total_tracks > 0 else "0/0"
    match_percentage = int(matched_count / total_tracks * 100) if total_tracks > 0 else 0

    return TracksListing(
        playlist_id=playlist_id,
        source=sync_record.source,
        tracks=formatted_all,
        matched_tracks=formatted_matched,
        unmatched_tracks=formatted_unmatched,
        track_details=track_details,
        total_count=total_tracks,
        matched_count=matched_count,
        failed_count=failed_count,
        total_source_tracks=total_tracks,
        match_rate=match_rate,
        match_percentage=match_percentage,
    )


def newest_run_per_target(runs: list[SyncRun]) -> list[SyncRun]:
    newest: dict[str, SyncRun] = {}
    for run in runs:
        current = newest.get(run.target_id)
        if current is None or run.id > current.id:
            newest[run.target_id] = run
    return [r for r in runs if newest.get(r.target_id) is r]


def select_execution(runs: list[SyncRun], run_id: int) -> list[SyncRun]:
    """Return the runs belonging to the execution that produced *run_id*.

    A run without an execution id stands alone (legacy rows); otherwise every
    run sharing the id is returned, newest per target.
    """
    for run in runs:
        if run.id == run_id:
            if not run.execution_id:
                return [run]
            matched = [r for r in runs if r.execution_id == run.execution_id]
            return newest_run_per_target(matched)
    return []


def parse_fetch_started(started_iso: str | None) -> datetime | None:
    if not started_iso:
        return None
    try:
        ts = datetime.fromisoformat(started_iso)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def is_stale_fetch_phase(fetch_phase: dict[str, Any] | None) -> bool:
    if not fetch_phase:
        return False
    phase_running = fetch_phase.get("status") == "running"
    phase_started = parse_fetch_started(fetch_phase.get("started_at"))
    return bool(
        phase_running
        and phase_started is not None
        and (datetime.now(UTC) - phase_started).total_seconds() > STALE_FETCH_PHASE_SECONDS
    )
