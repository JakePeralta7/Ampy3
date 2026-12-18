"""Parity tests for shared match persistence (OOP-05).

Bulk MatchPhase and manual TrackMatcher must persist identical
PlaylistTrackTarget rows and apply one no-match rule.  These run against
the real sync SQLite session fixture so the UPSERT/DELETE where-clauses
actually execute (the existing fake-session tests only assert statement
shapes).
"""

import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from src.app.core.errors import UpstreamUnavailableError
from src.app.models import PlaylistTrack, PlaylistTrackTarget, ScheduledPlaylistSync
from src.app.worker import match_persist, phases
from src.app.worker import matcher as matcher_mod
from src.app.worker.matcher import TrackMatcher
from src.app.worker.phases import MatchPhase


class _Ctx:
    """Minimal SyncContext stand-in bridging to the real test session."""

    def __init__(self, db, sync_id: int, *, target_id: str = "jellyfin", user_id=None) -> None:  # noqa: ANN001
        self.sync_id = sync_id
        self.target_id = target_id
        self.user_id = user_id
        self.target = None
        self.sync_run_id = None
        self.execution_id = None
        self.playlist_title = "Mix"
        self.source_url = "https://www.deezer.com/playlist/1"
        self._db = db

    def session(self):
        return nullcontext(self._db)


class _FixedEngine:
    """Returns the configured match (or nothing for a genuine no-match)."""

    def __init__(self, match) -> None:  # noqa: ANN001
        self._match = match

    async def run(self, track, rules=None):  # noqa: ANN001
        return [dict(self._match)] if self._match else []


class _ExplodingEngine:
    async def run(self, track, rules=None):  # noqa: ANN001
        raise UpstreamUnavailableError("target down")


def _patch_paths(monkeypatch, engine) -> None:  # noqa: ANN001
    """Point both paths at one engine and a sync-friendly run_async."""
    monkeypatch.setattr(phases, "get_active_rules_sync", lambda: [object()])
    monkeypatch.setattr(phases, "MatchEngine", lambda target: engine)
    monkeypatch.setattr(matcher_mod, "get_active_rules_sync", lambda: [object()])
    monkeypatch.setattr(matcher_mod, "MatchEngine", lambda target: engine)
    monkeypatch.setattr(match_persist, "run_async", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(matcher_mod, "log_event_sync", lambda **_kw: None)


def _seed_sync(db, sync_id: int) -> None:  # noqa: ANN001
    db.add(
        ScheduledPlaylistSync(
            id=sync_id,
            user_id="local",
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Mix",
            schedule_interval="daily",
            next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )


def _seed_track(db, sync_id: int, position: int, item_id: str):  # noqa: ANN001, ANN202
    track = PlaylistTrack(
        sync_id=sync_id,
        position=position,
        source_title="Song",
        source_artist="Artist",
        source_album="Album",
        source_duration_ms=123_000,
        item_id=item_id,
    )
    db.add(track)
    db.flush()
    return track


def _seed_stale_target(db, track) -> None:  # noqa: ANN001
    db.add(
        PlaylistTrackTarget(
            playlist_track_id=track.id,
            target_id="jellyfin",
            item_id="stale-item",
            title="Old Song",
            match_score=0.1,
        )
    )


def _run_bulk(db, sync_id: int, item_id: str):  # noqa: ANN001, ANN202
    return MatchPhase().execute(_Ctx(db, sync_id), {"track_items": [item_id]})


def _run_manual(db, sync_id: int, item_id: str):  # noqa: ANN001, ANN202
    return TrackMatcher(_Ctx(db, sync_id, user_id="user-1")).match(item_id)


def test_bulk_and_manual_persist_identical_target_columns(sync_db_factory, monkeypatch):
    match = {
        "item_id": "target-1",
        "title": "Song",
        "artist_name": "Artist",
        "album_name": "Album",
        "duration_ms": 123_456,
        "_rule_id": 7,
        "score": 0.87,
    }
    _patch_paths(monkeypatch, _FixedEngine(match))
    with sync_db_factory() as db:
        _seed_sync(db, 1)
        _seed_sync(db, 2)
        _seed_track(db, 1, 0, "src-bulk")
        _seed_track(db, 2, 0, "src-manual")
        db.commit()

        _run_bulk(db, 1, "src-bulk")
        manual = _run_manual(db, 2, "src-manual")
        db.commit()

        rows = (
            db.execute(select(PlaylistTrackTarget).order_by(PlaylistTrackTarget.id)).scalars().all()
        )

    assert manual.matched is True
    assert len(rows) == 2
    bulk_row, manual_row = rows
    for column in (
        "target_id",
        "item_id",
        "title",
        "artist_name",
        "album_name",
        "duration",
        "rule_id",
        "match_score",
    ):
        assert getattr(bulk_row, column) == getattr(manual_row, column), column
    # Duration derivation is the documented expression shared by both paths.
    assert bulk_row.duration == 123
    assert bulk_row.match_score == 0.87
    assert bulk_row.rule_id == 7


def test_genuine_no_match_clears_stale_target_on_both_paths(sync_db_factory, monkeypatch):
    _patch_paths(monkeypatch, _FixedEngine(None))
    with sync_db_factory() as db:
        _seed_sync(db, 1)
        _seed_sync(db, 2)
        bulk_track = _seed_track(db, 1, 0, "src-bulk")
        manual_track = _seed_track(db, 2, 0, "src-manual")
        _seed_stale_target(db, bulk_track)
        _seed_stale_target(db, manual_track)
        db.commit()

        bulk = _run_bulk(db, 1, "src-bulk")
        manual = _run_manual(db, 2, "src-manual")
        db.commit()

        rows = db.execute(select(PlaylistTrackTarget)).scalars().all()

    assert bulk.data == {"matched": 0, "failed": 1}
    assert manual.matched is False
    # One rule for both paths: after a genuine no-match nothing stale is left
    # for the UI or Finalize to read.
    assert rows == []


def test_engine_error_propagates_and_prior_target_survives_on_both_paths(
    sync_db_factory, monkeypatch
):
    _patch_paths(monkeypatch, _ExplodingEngine())
    with sync_db_factory() as db:
        _seed_sync(db, 1)
        _seed_sync(db, 2)
        bulk_track = _seed_track(db, 1, 0, "src-bulk")
        manual_track = _seed_track(db, 2, 0, "src-manual")
        _seed_stale_target(db, bulk_track)
        _seed_stale_target(db, manual_track)
        db.commit()

        with pytest.raises(UpstreamUnavailableError):
            _run_bulk(db, 1, "src-bulk")
        with pytest.raises(UpstreamUnavailableError):
            _run_manual(db, 2, "src-manual")

        rows = (
            db.execute(select(PlaylistTrackTarget).order_by(PlaylistTrackTarget.id)).scalars().all()
        )

    # Infrastructure failures are never "no match": the previous match is
    # untouched and the caller sees the error.
    assert [row.item_id for row in rows] == ["stale-item", "stale-item"]


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        ({"duration": 180}, 180),
        ({"duration": 180, "duration_ms": 999_999}, 180),
        ({"duration_ms": 123_456}, 123),
        ({"duration_ms": 0}, None),
        ({}, None),
    ],
)
def test_duration_seconds(match, expected):
    assert match_persist.duration_seconds(match) == expected


def test_match_phase_has_no_dead_match_track():
    assert not hasattr(MatchPhase, "_match_track")
