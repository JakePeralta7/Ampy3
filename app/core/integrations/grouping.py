"""Track and artist identity, unmatched grouping and threshold gate.

Everything here is pure: no database access, no network and no integration
imports. Rows are projected into :class:`TrackEntry` by the caller; the
functions in this module derive versioned identity keys, filter the eligible
unmatched tracks and group them by artist with the threshold applied to task
creation only. Shared by the Dispatch reconcile and the Lidarr preview/add
paths.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from app.constants import AD_HOC_INTERVAL
from app.core.matching import normalize_artist_name

TRACK_KEY_PREFIX = "ampy3-track:v1:"
ARTIST_KEY_PREFIX = "ampy3-artist:v1:"

MAX_ARTIST_DISPLAY = 255


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_track_key(
    *,
    source: str,
    item_id: str | None = None,
    title: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    duration_ms: int | None = None,
) -> str | None:
    """Return the versioned track key, or ``None`` when identity is unstable.

    ``item_id`` is preferred because it survives reorders and metadata edits.
    Without it the key is derived from the normalised metadata (using the one
    artist normaliser for every text field), and only a non-empty normalised
    title counts as usable metadata. A missing duration is represented by an
    empty segment so the key stays deterministic.
    """
    source_part = source or ""
    if item_id is not None and str(item_id).strip() != "":
        payload = f"{source_part}|item:{item_id}"
    else:
        norm_title = normalize_artist_name(title or "")
        if not norm_title:
            return None
        norm_artist = normalize_artist_name(artist or "")
        norm_album = normalize_artist_name(album or "")
        duration = "" if duration_ms is None else str(duration_ms)
        payload = f"{source_part}|meta:{norm_title}|{norm_artist}|{norm_album}|{duration}"
    return TRACK_KEY_PREFIX + _sha256(payload)


def make_artist_key(source_artist: str | None) -> str | None:
    """Return the versioned artist key, or ``None`` for a missing/blank artist."""
    normalized = normalize_artist_name(source_artist or "")
    if not normalized:
        return None
    return ARTIST_KEY_PREFIX + _sha256(normalized)


def is_eligible_sync(
    *,
    sync_user_id: str | None,
    connection_created_by: str | None,
    schedule_interval: str | None,
    include_ad_hoc: bool,
) -> bool:
    """Whether a ``scheduled_playlist_syncs`` row belongs to this connection."""
    return sync_user_id == connection_created_by and (
        include_ad_hoc or schedule_interval != AD_HOC_INTERVAL
    )


def is_unmatched_for_target(target_ids: Iterable[str], target_id: str) -> bool:
    """A track is unmatched for a target when no target row exists for it."""
    return target_id not in set(target_ids)


def run_triggers_reconcile(status: str | None) -> bool:
    """Only a completed sync run may trigger reconcile/auto-resolve."""
    return status == "completed"


@dataclass(frozen=True, slots=True)
class TrackOccurrence:
    """One source playlist row carrying a track."""

    sync_id: int
    playlist_track_id: int
    playlist_name: str = ""
    position: int = 0
    title: str = ""
    artist: str = ""
    album: str = ""
    duration_ms: int | None = None
    item_id: str | None = None
    recency: datetime | None = None


@dataclass(frozen=True, slots=True)
class TrackEntry:
    """One eligible ``PlaylistTrack`` row projected for grouping/reconcile."""

    sync_id: int
    playlist_track_id: int
    source: str
    playlist_name: str = ""
    position: int = 0
    item_id: str | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None
    matched: bool = False
    recency: datetime | None = None


@dataclass(frozen=True, slots=True)
class GroupedTrack:
    """One unique track (deduplicated by ``track_key``) under an artist."""

    track_key: str
    artist_key: str
    artist: str
    title: str
    album: str
    duration_ms: int | None
    sync_id: int
    playlist_name: str
    playlist_count: int
    occurrences: tuple[TrackOccurrence, ...]
    reappeared: bool = False


@dataclass(frozen=True, slots=True)
class ArtistGroup:
    """All currently eligible unmatched tracks for one artist."""

    artist_key: str
    artist_display: str
    tracks: tuple[GroupedTrack, ...]


@dataclass(frozen=True, slots=True)
class GroupingResult:
    """Result of grouping eligible unmatched tracks for one connection."""

    artists: tuple[ArtistGroup, ...]
    missing_artist: int
    missing_artist_sync_ids: tuple[int, ...]
    unstable: int
    unstable_sync_ids: tuple[int, ...]
    total_unmatched_entries: int


@dataclass(frozen=True, slots=True)
class ThresholdResult:
    """Artists split by the creation threshold."""

    eligible: tuple[ArtistGroup, ...]
    below_threshold: tuple[ArtistGroup, ...]

    @property
    def below_threshold_count(self) -> int:
        return len(self.below_threshold)

    @property
    def below_threshold_tracks(self) -> int:
        return sum(len(group.tracks) for group in self.below_threshold)


def _recency_key(entry: TrackEntry) -> tuple[float, int, int]:
    recency = entry.recency
    if recency is None:
        stamp = float("-inf")
    else:
        if recency.tzinfo is None:
            recency = recency.replace(tzinfo=UTC)
        stamp = recency.timestamp()
    return (stamp, entry.sync_id, entry.playlist_track_id)


def _occurrence_of(entry: TrackEntry) -> TrackOccurrence:
    return TrackOccurrence(
        sync_id=entry.sync_id,
        playlist_track_id=entry.playlist_track_id,
        playlist_name=entry.playlist_name,
        position=entry.position,
        title=entry.title or "",
        artist=entry.artist or "",
        album=entry.album or "",
        duration_ms=entry.duration_ms,
        item_id=entry.item_id,
        recency=entry.recency,
    )


def _display_artist(spellings: Counter[str]) -> str:
    # Most frequent raw spelling; ties resolve lexicographically ascending.
    winner = min(spellings.items(), key=lambda item: (-item[1], item[0]))[0]
    return winner[:MAX_ARTIST_DISPLAY]


def group_unmatched_tracks(entries: Sequence[TrackEntry]) -> GroupingResult:
    """Group currently unmatched eligible tracks by artist.

    Entries flagged ``matched`` are ignored. Entries with no usable metadata
    are counted as ``unstable``; entries with a missing/blank artist are
    counted as ``missing_artist``. Tracks are deduplicated by ``track_key``
    within an artist (a track in several playlists counts once) and the most
    recent occurrence supplies the displayed playlist link.
    """
    missing_artist = 0
    missing_artist_syncs: set[int] = set()
    unstable = 0
    unstable_syncs: set[int] = set()
    total = 0

    tracks_by_artist: dict[str, dict[str, list[TrackEntry]]] = {}
    spellings: dict[str, Counter[str]] = {}

    for entry in entries:
        if entry.matched:
            continue
        total += 1
        track_key = compute_track_key(
            source=entry.source,
            item_id=entry.item_id,
            title=entry.title,
            artist=entry.artist,
            album=entry.album,
            duration_ms=entry.duration_ms,
        )
        if track_key is None:
            unstable += 1
            unstable_syncs.add(entry.sync_id)
            continue
        artist_key = make_artist_key(entry.artist)
        if artist_key is None:
            missing_artist += 1
            missing_artist_syncs.add(entry.sync_id)
            continue
        raw_artist = (entry.artist or "").strip()
        spellings.setdefault(artist_key, Counter())[raw_artist] += 1
        tracks_by_artist.setdefault(artist_key, {}).setdefault(track_key, []).append(entry)

    artists: list[ArtistGroup] = []
    for artist_key in sorted(tracks_by_artist):
        by_track = tracks_by_artist[artist_key]
        grouped: list[GroupedTrack] = []
        for track_key, track_entries in by_track.items():
            ordered_entries = sorted(track_entries, key=_recency_key)
            primary = ordered_entries[-1]
            occurrences = tuple(
                sorted(
                    (_occurrence_of(entry) for entry in track_entries),
                    key=lambda occ: (occ.sync_id, occ.playlist_track_id),
                )
            )
            distinct_syncs = {entry.sync_id for entry in track_entries}
            grouped.append(
                GroupedTrack(
                    track_key=track_key,
                    artist_key=artist_key,
                    artist=primary.artist or "",
                    title=primary.title or "",
                    album=primary.album or "",
                    duration_ms=primary.duration_ms,
                    sync_id=primary.sync_id,
                    playlist_name=primary.playlist_name,
                    playlist_count=len(distinct_syncs),
                    occurrences=occurrences,
                )
            )
        grouped.sort(
            key=lambda track: (
                track.artist,
                track.title,
                track.album,
                track.sync_id,
                track.track_key,
            )
        )
        artists.append(
            ArtistGroup(
                artist_key=artist_key,
                artist_display=_display_artist(spellings[artist_key]),
                tracks=tuple(grouped),
            )
        )

    artists.sort(key=lambda group: (group.artist_display.casefold(), group.artist_key))
    return GroupingResult(
        artists=tuple(artists),
        missing_artist=missing_artist,
        missing_artist_sync_ids=tuple(sorted(missing_artist_syncs)),
        unstable=unstable,
        unstable_sync_ids=tuple(sorted(unstable_syncs)),
        total_unmatched_entries=total,
    )


def apply_threshold(
    groups: Sequence[ArtistGroup], min_unique_tracks_per_artist: int
) -> ThresholdResult:
    """Split groups by the creation threshold; already-created tasks are not affected."""
    threshold = max(1, int(min_unique_tracks_per_artist))
    eligible: list[ArtistGroup] = []
    below: list[ArtistGroup] = []
    for group in groups:
        if len(group.tracks) >= threshold:
            eligible.append(group)
        else:
            below.append(group)
    return ThresholdResult(eligible=tuple(eligible), below_threshold=tuple(below))
