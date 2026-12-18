"""Shared match persistence for the bulk and manual matching paths.

Both MatchPhase (bulk pipeline) and TrackMatcher (single-track manual
re-match) build source metadata, run the rule engine and persist the
resulting PlaylistTrackTarget row.  Keeping that in one module is what
keeps the two paths from drifting: metadata mapping, duration derivation,
engine invocation, upsert and the no-match rule are defined once here.

No-match semantics (one rule, both paths)
-----------------------------------------
A genuine no-match DELETES this target's previous PlaylistTrackTarget row
for the track.  The row is what the UI and Finalize read, so keeping a
stale match after a failed re-match would show and sync the old result as
if it were current.  This is the documented default for the still-open
"delete or keep the last match?" decision; if that decision flips to
"keep", both paths flip together in clear_target_match.

Infrastructure failures are never a no-match: engine errors (target
unreachable/5xx/timeout, invalid rule configuration) propagate unchanged
from run_rules so callers retry or fail visibly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from src.app.core.models import TrackMetadata
from src.app.core.services.matcher import MatchEngine
from src.app.models import MatchRule, PlaylistTrack, PlaylistTrackTarget
from src.app.worker.session import run_async


def _track_metadata(
    *,
    title: str | None,
    artist_name: str | None,
    album_name: str | None,
    duration_ms: int | None,
    source_id: str | None,
    isrc: str | None,
) -> TrackMetadata:
    """The one field mapping both source shapes (ORM row / preloaded dict) use."""
    return TrackMetadata(
        title=title,
        artist_name=artist_name,
        album_name=album_name,
        duration_ms=duration_ms,
        source_id=source_id,
        isrc=isrc,
    )


def track_metadata_from_row(row: PlaylistTrack) -> TrackMetadata:
    """Build match input from a PlaylistTrack ORM row (manual path)."""
    return _track_metadata(
        title=row.source_title,
        artist_name=row.source_artist,
        album_name=row.source_album,
        duration_ms=row.source_duration_ms,
        source_id=row.item_id,
        isrc=getattr(row, "source_isrc", None),
    )


def track_metadata_from_snapshot(snapshot: Mapping[str, Any]) -> TrackMetadata:
    """Build match input from a preloaded track snapshot dict (bulk path)."""
    return _track_metadata(
        title=snapshot.get("source_title"),
        artist_name=snapshot.get("source_artist"),
        album_name=snapshot.get("source_album"),
        duration_ms=snapshot.get("source_duration_ms"),
        source_id=snapshot.get("item_id"),
        isrc=snapshot.get("source_isrc"),
    )


def duration_seconds(match: Mapping[str, Any]) -> int | None:
    """Derive the stored duration exactly as both paths did before sharing it."""
    return match.get("duration") or (
        match.get("duration_ms", 0) // 1000 if match.get("duration_ms") else None
    )


def run_rules(
    track: TrackMetadata,
    engine: MatchEngine | None,
    rules: list[MatchRule] | None,
) -> dict[str, Any] | None:
    """Run the engine once and return its first match, or None when empty.

    Only a genuine empty engine result returns None.  Engine/rule-config
    exceptions propagate unchanged: an unreachable target is not a
    "this track has no match".
    """
    if engine is None:
        return None
    matches = run_async(engine.run(track, rules=rules))
    if matches:
        return matches[0]
    return None


def upsert_target_match(
    db: Session,
    playlist_track_id: int,
    target_id: str,
    match: Mapping[str, Any],
) -> None:
    """Persist one successful match: the single PlaylistTrackTarget upsert.

    Values and the conflict update are shared by both paths so a match
    written manually and one written by the pipeline are byte-identical
    (item_id, title, artist, album, duration, rule_id, match_score).
    """
    match_item_id = match.get("item_id")
    duration = duration_seconds(match)
    insert_stmt = (
        pg_insert(PlaylistTrackTarget)
        .values(
            playlist_track_id=playlist_track_id,
            target_id=target_id,
            item_id=match_item_id,
            title=match.get("title"),
            artist_name=match.get("artist_name"),
            album_name=match.get("album_name"),
            duration=duration,
            rule_id=match.get("_rule_id"),
            match_score=match.get("score"),
        )
        .on_conflict_do_update(
            constraint="uq_playlist_track_target",
            set_={
                "item_id": match_item_id,
                "title": match.get("title"),
                "artist_name": match.get("artist_name"),
                "album_name": match.get("album_name"),
                "duration": duration,
                "rule_id": match.get("_rule_id"),
                "match_score": match.get("score"),
            },
        )
    )
    db.execute(insert_stmt)
    db.flush()


def clear_target_match(db: Session, playlist_track_id: int, target_id: str) -> None:
    """Apply the one no-match rule: delete the stale target row.

    Used by both paths on a genuine no-match.  The bulk path also uses it
    for a source row without item_id (it can never match): the manual path
    resolves its row by a non-empty item_id, so that missing-id branch is
    unreachable there by construction -- not a second rule.
    """
    db.execute(
        delete(PlaylistTrackTarget).where(
            PlaylistTrackTarget.playlist_track_id == playlist_track_id,
            PlaylistTrackTarget.target_id == target_id,
        )
    )
    db.flush()
