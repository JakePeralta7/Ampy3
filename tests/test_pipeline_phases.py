"""Unit tests for sync pipeline phases (FetchPhase, MatchPhase, FinalizePhase).

These tests exercise the phase logic with a fake session object -- no real
database is required.
"""

import asyncio
from contextlib import nullcontext
from unittest.mock import MagicMock

import httpx
import pytest

from src.app.core.models import PlaylistMetadata, TrackMetadata
from src.app.models import (
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
    SyncRunTrack,
    SyncRunTrackTarget,
)
from src.app.worker import phases
from src.app.worker.errors import FinalizeError
from src.app.worker.phases import FetchPhase, FinalizePhase, MatchPhase


class _FakeResult:
    """Mimics the ``scalars()`` result chain."""

    def __init__(self, rows: list):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def unique(self):
        return self


class _FakeDB:
    """Paper stand-in for a SQLAlchemy session.

    ``by_entity`` maps a mapped class to the rows every select on that class
    should return (where-clauses are ignored).
    """

    def __init__(self):
        self.calls: list = []
        self.added: list = []
        self.deleted: list = []
        self.by_entity: dict = {}

    def execute(self, stmt, _params=None, **_kwargs):
        self.calls.append(stmt)
        entity = None
        try:
            entity = stmt.column_descriptions[0]["type"]
        except Exception:
            entity = None
        return _FakeResult(self.by_entity.get(entity, []))

    def get(self, model, pk):
        for row in self.by_entity.get(model, []):
            if getattr(row, "id", None) == pk:
                return row
        return None

    def add(self, obj):
        if isinstance(obj, ScheduledPlaylistSync) and obj.id is None:
            obj.id = 42
        self.added.append(obj)

    def add_all(self, objs):
        self.added.extend(objs)

    def delete(self, obj):
        self.deleted.append(obj)

    def flush(self):
        pass


def _compiled_insert(fake_db: _FakeDB) -> str:
    """Render the last INSERT the fake session received, with literal values."""
    inserts = [call for call in fake_db.calls if type(call).__name__ == "Insert"]
    assert inserts, "expected an INSERT statement"
    return str(inserts[-1].compile(compile_kwargs={"literal_binds": True}))


class _FakeCtx:
    """Minimal SyncContext stand-in for the session bridge."""

    def __init__(
        self, sync_id: int, target_id: str, db: _FakeDB, *, sync_run_id=None, execution_id=None
    ):
        self.sync_id = sync_id
        self.target_id = target_id
        self.sync_run_id = sync_run_id
        self.execution_id = execution_id
        self.playlist_title = None
        self.source_url = "https://www.deezer.com/playlist/1"
        self.target = None
        self._db = db

    def session(self):
        return nullcontext(self._db)


class _FakeSource:
    """Fake source adapter returning a canned playlist."""

    source_id = "deezer"
    display_name = "Deezer"

    @classmethod
    def supports_url(cls, url):  # noqa: ANN001
        return True

    async def get_playlist(self, url):  # noqa: ANN001
        raise AssertionError("get_playlist must not be called")


class _FakeSourceBad:
    """Fake source that rejects every URL."""

    source_id = "deezer"
    display_name = "Deezer"

    @classmethod
    def supports_url(cls, url):  # noqa: ANN001
        return False


class _FakeEngine:
    """Fake MatchEngine with a single built-in match."""

    async def run(self, track, rules=None):  # noqa: ANN001
        return [
            {
                "item_id": "plex-1",
                "title": "Song 1",
                "artist_name": "Artist",
                "_rule_id": 3,
                "score": 0.93,
            }
        ]


def _make_track(position: int, title: str, item_id: str, **kwargs):
    track = PlaylistTrack(
        sync_id=1, position=position, source_title=title, item_id=item_id, **kwargs
    )
    track.id = position + 100
    return track


def _async_stub(result):
    """``run_async`` replacement: return ``result``, discard the coroutine."""

    def _run(coro):
        if asyncio.iscoroutine(coro):
            coro.close()
        return result

    return _run


class TestFetchPhase:
    """Tests for FetchPhase."""

    def test_valid_url_persists_tracks(self, monkeypatch):
        fake_db = _FakeDB()
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)
        playlist = PlaylistMetadata(
            source_id="deezer-1",
            source="deezer",
            title="Test Pl",
            tracks=[
                TrackMetadata(
                    title="Song 1",
                    artist_name="Artist",
                    duration_ms=120_000,
                    source_id="src-item-1",
                ),
                TrackMetadata(
                    title="Song 2",
                    artist_name="Artist",
                    duration_ms=180_000,
                    source_id="src-item-2",
                ),
            ],
            external_url="https://www.deezer.com/playlist/1",
        )

        monkeypatch.setattr(phases, "run_async", _async_stub(playlist))
        monkeypatch.setattr(phases, "session_scope", lambda: nullcontext(fake_db))
        monkeypatch.setattr(phases.SourceRegistry, "get", lambda source_id: _FakeSource)

        result = FetchPhase().execute(
            ctx,
            {
                "source_url": "https://www.deezer.com/playlist/1",
                "source": "deezer",
                "target_ids": ["jellyfin"],
            },
        )

        assert result.success
        assert result.data["track_items"] == ["src-item-1", "src-item-2"]
        assert [r["position"] for r in result.data["track_rows"]] == [0, 1]
        assert any(isinstance(obj, ScheduledPlaylistSync) for obj in fake_db.added)
        # Tracks are written with an upsert, not ORM adds, so two concurrent
        # fetches cannot insert competing rows for one position.
        assert any(type(call).__name__ == "Insert" for call in fake_db.calls)

    def test_invalid_url_fails_phase(self, monkeypatch):
        fake_db = _FakeDB()
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)
        monkeypatch.setattr(phases.SourceRegistry, "get", lambda source_id: _FakeSourceBad)

        result = FetchPhase().execute(
            ctx,
            {"source_url": "not-a-url", "source": "deezer", "target_ids": ["jellyfin"]},
        )

        assert not result.success
        assert result.error is not None
        assert "Invalid" in result.error

    def test_save_source_tracks_updates_existing(self):
        fake_db = _FakeDB()
        old_0 = _make_track(0, "Old Title", "old-item-0")
        old_1 = _make_track(1, "Old Two", "old-item-1")
        fake_db.by_entity[PlaylistTrack] = [old_0, old_1]

        track_rows = [
            {"position": 0, "source_title": "New Title", "item_id": "new-item-0"},
            {"position": 1, "source_title": "New Two", "item_id": "new-item-1"},
        ]

        FetchPhase()._save_source_tracks(
            fake_db, None, "https://www.deezer.com/playlist/1", "deezer", "Pl", track_rows, []
        )

        upsert_sql = _compiled_insert(fake_db)
        assert "ON CONFLICT (sync_id, position) DO UPDATE" in upsert_sql
        assert "'New Title'" in upsert_sql
        assert "'New Two'" in upsert_sql
        assert fake_db.deleted == []

    def test_save_source_tracks_deletes_removed_positions(self):
        fake_db = _FakeDB()
        old_0 = _make_track(0, "Keep", "item-0")
        old_1 = _make_track(1, "Keep", "item-1")
        old_2 = _make_track(2, "Gone", "item-2")
        fake_db.by_entity[PlaylistTrack] = [old_0, old_1, old_2]

        track_rows = [
            {"position": 0, "source_title": "Keep", "item_id": "item-0"},
            {"position": 1, "source_title": "Keep", "item_id": "item-1"},
        ]

        FetchPhase()._save_source_tracks(
            fake_db, None, "https://www.deezer.com/playlist/1", "deezer", "Pl", track_rows, []
        )

        assert fake_db.deleted == [old_2]

    def test_save_source_tracks_inserts_new(self):
        fake_db = _FakeDB()
        old_0 = _make_track(0, "Keep", "item-0")
        fake_db.by_entity[PlaylistTrack] = [old_0]

        track_rows = [
            {"position": 0, "source_title": "Keep", "item_id": "item-0"},
            {"position": 1, "source_title": "Brand New", "item_id": "item-new"},
        ]

        FetchPhase()._save_source_tracks(
            fake_db, None, "https://www.deezer.com/playlist/1", "deezer", "Pl", track_rows, []
        )

        upsert_sql = _compiled_insert(fake_db)
        assert "'Brand New'" in upsert_sql
        # The new position is inserted by the same upsert statement.
        assert "position" in upsert_sql
        assert fake_db.deleted == []


class TestMatchPhase:
    """Tests for MatchPhase."""

    def test_empty_rules_marks_all_failed(self, monkeypatch):
        fake_db = _FakeDB()
        row = _make_track(0, "Song 1", "src1")
        fake_db.by_entity[PlaylistTrack] = [row]
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)

        monkeypatch.setattr(phases, "get_active_rules_sync", lambda: [])

        result = MatchPhase().execute(ctx, {"track_items": ["src1", "src2"]})

        assert result.success
        assert result.data == {"matched": 0, "failed": 2}

    def test_loads_rules_once(self, monkeypatch):
        fake_db = _FakeDB()
        row = _make_track(0, "Song 1", "src1")
        fake_db.by_entity[PlaylistTrack] = [row]
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)

        rules_mock = MagicMock(return_value=[])
        monkeypatch.setattr(phases, "get_active_rules_sync", rules_mock)

        MatchPhase().execute(ctx, {"track_items": ["src1", "src2"]})

        assert rules_mock.call_count == 1

    def test_successful_match_persists_target(self, monkeypatch):
        fake_db = _FakeDB()
        row = _make_track(0, "Song 1", "src1", source_artist="Artist")
        fake_db.by_entity[PlaylistTrack] = [row]
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)

        monkeypatch.setattr(phases, "get_active_rules_sync", lambda: [object()])
        monkeypatch.setattr(phases, "MatchEngine", lambda target: _FakeEngine())
        monkeypatch.setattr(phases, "run_async", lambda coro: asyncio.run(coro))

        result = MatchPhase().execute(ctx, {"track_items": ["src1"]})

        assert result.success
        assert result.data == {"matched": 1, "failed": 0}
        assert any(type(call).__name__ == "Insert" for call in fake_db.calls)
        # The confidence travels with the match into the stored row.
        insert_sql = _compiled_insert(fake_db)
        assert "match_score" in insert_sql
        assert "0.93" in insert_sql

    def test_engine_connection_error_is_not_reported_as_unmatched(self, monkeypatch):
        fake_db = _FakeDB()
        fake_db.by_entity[PlaylistTrack] = [_make_track(0, "Song 1", "src1")]
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)

        class _UnreachableEngine:
            async def run(self, *args, **kwargs):  # noqa: ANN002, ANN003
                raise httpx.ConnectError("target unreachable")

        monkeypatch.setattr(phases, "get_active_rules_sync", lambda: [object()])
        monkeypatch.setattr(phases, "MatchEngine", lambda target: _UnreachableEngine())
        monkeypatch.setattr(phases, "run_async", lambda coro: asyncio.run(coro))

        # An unreachable target must fail the phase, not silently turn every
        # track into "no match".
        with pytest.raises(httpx.ConnectError):
            MatchPhase().execute(ctx, {"track_items": ["src1"]})


class TestFinalizePhase:
    """Tests for FinalizePhase."""

    def test_set_counts_records_without_completing(self):
        fake_db = _FakeDB()
        run = SyncRun(sync_id=1, target_id="jellyfin", status="running", execution_id="e1")
        run.id = 5
        fake_db.by_entity[SyncRun] = [run]

        FinalizePhase()._set_counts(fake_db, _FakeCtx(1, "jellyfin", fake_db, sync_run_id=5), 3, 1)

        assert run.matched_count == 3
        assert run.failed_count == 1
        # A run is only completed once the target write is confirmed.
        assert run.status == "running"

    def test_mark_completed_sets_status(self):
        fake_db = _FakeDB()
        run = SyncRun(sync_id=1, target_id="jellyfin", status="running", execution_id="e1")
        run.id = 5
        fake_db.by_entity[SyncRun] = [run]

        FinalizePhase()._mark_completed(fake_db, _FakeCtx(1, "jellyfin", fake_db, sync_run_id=5))

        assert run.status == "completed"

    def test_set_counts_scopes_by_run_id_not_recency(self):
        """A newer sibling execution's run must not receive this run's counts."""
        fake_db = _FakeDB()
        mine = SyncRun(sync_id=1, target_id="jellyfin", status="running", execution_id="e1")
        mine.id = 5
        newer_sibling = SyncRun(
            sync_id=1,
            target_id="jellyfin",
            status="running",
            execution_id="e2",
            matched_count=0,
            failed_count=0,
        )
        newer_sibling.id = 9
        fake_db.by_entity[SyncRun] = [mine, newer_sibling]

        FinalizePhase()._set_counts(fake_db, _FakeCtx(1, "jellyfin", fake_db, sync_run_id=5), 7, 2)

        assert (mine.matched_count, mine.failed_count) == (7, 2)
        assert (newer_sibling.matched_count, newer_sibling.failed_count) == (0, 0)

    def test_snapshot_history_builds_target_rows(self):
        fake_db = _FakeDB()
        run = SyncRun(sync_id=1, target_id="jellyfin", status="running", execution_id="e1")
        run.id = 5
        run_track = SyncRunTrack(run_id=5, position=0, item_id="src1", source_title="Song 1")
        run_track.id = 100
        track = _make_track(0, "Song 1", "src1")
        target = PlaylistTrackTarget(
            playlist_track_id=track.id, target_id="jellyfin", item_id="plex-1", title="Song 1"
        )
        track.targets.append(target)
        fake_db.by_entity[SyncRun] = [run]
        fake_db.by_entity[SyncRunTrack] = [run_track]
        fake_db.by_entity[PlaylistTrack] = [track]

        FinalizePhase()._snapshot_history(fake_db, _FakeCtx(1, "jellyfin", fake_db, sync_run_id=5))

        # Snapshot rows are written with an upsert on
        # uq_sync_run_track_target, not ORM adds, so a second finalize of
        # the same run updates instead of violating the constraint.
        assert not any(isinstance(obj, SyncRunTrackTarget) for obj in fake_db.added)
        insert_sql = _compiled_insert(fake_db)
        assert "INSERT INTO sync_run_track_targets" in insert_sql
        assert "ON CONFLICT ON CONSTRAINT uq_sync_run_track_target DO UPDATE" in insert_sql
        assert "'plex-1'" in insert_sql
        assert "'jellyfin'" in insert_sql

    def test_execute_wiring(self, monkeypatch):
        fake_db = _FakeDB()
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)

        phase = FinalizePhase()
        for name in ("_set_counts", "_snapshot_history", "_mark_completed", "_update_stats"):
            monkeypatch.setattr(phase, name, MagicMock())
        monkeypatch.setattr(phase, "_collect_matched_ids", MagicMock(return_value=[]))
        monkeypatch.setattr(phase, "_get_playlist_id", MagicMock(return_value="plex-list-1"))
        monkeypatch.setattr(phase, "_sync_target_playlist", MagicMock(return_value=None))

        result = phase.execute(ctx, {"matched": 2, "failed": 1})

        assert result.success
        assert result.data["matched"] == 2
        assert result.data["failed"] == 1
        assert result.data["target_playlist_id"] == "plex-list-1"
        phase._set_counts.assert_called_once_with(fake_db, ctx, 2, 1, run_id=None)
        phase._mark_completed.assert_called_once()

    def test_execute_does_not_complete_when_target_write_fails(self, monkeypatch):
        fake_db = _FakeDB()
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=fake_db)

        phase = FinalizePhase()
        for name in ("_set_counts", "_snapshot_history", "_mark_completed", "_update_stats"):
            monkeypatch.setattr(phase, name, MagicMock())
        monkeypatch.setattr(phase, "_collect_matched_ids", MagicMock(return_value=["src1"]))

        def _fail(*args, **kwargs):
            raise FinalizeError("target did not confirm the playlist")

        monkeypatch.setattr(phase, "_sync_target_playlist", _fail)

        with pytest.raises(FinalizeError):
            phase.execute(ctx, {"matched": 1, "failed": 0})

        # Counts are recorded, but the run must not be reported as completed.
        phase._set_counts.assert_called_once()
        phase._mark_completed.assert_not_called()
        phase._update_stats.assert_not_called()

    def test_sync_target_playlist_returns_confirmed_id(self, monkeypatch):
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=_FakeDB())

        class _FakePlaylistSync:
            def __init__(self, ctx):  # noqa: ANN001
                pass

            async def sync(self, *args):  # noqa: ANN002
                return "pl-1"

        monkeypatch.setattr("src.app.worker.playlist_sync.PlaylistSync", _FakePlaylistSync)
        monkeypatch.setattr(phases, "run_async", lambda coro: asyncio.run(coro))

        assert FinalizePhase()._sync_target_playlist(ctx, ["src1"]) == "pl-1"

    def test_sync_target_playlist_raises_when_target_confirms_nothing(self, monkeypatch):
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=_FakeDB())

        class _FakePlaylistSync:
            def __init__(self, ctx):  # noqa: ANN001
                pass

            async def sync(self, *args):  # noqa: ANN002
                return None

        monkeypatch.setattr("src.app.worker.playlist_sync.PlaylistSync", _FakePlaylistSync)
        monkeypatch.setattr(phases, "run_async", lambda coro: asyncio.run(coro))

        with pytest.raises(FinalizeError):
            FinalizePhase()._sync_target_playlist(ctx, ["src1"])

    def test_sync_target_playlist_skips_without_matches(self):
        ctx = _FakeCtx(sync_id=1, target_id="jellyfin", db=_FakeDB())

        # Nothing to write is not a failure — the run may still complete.
        assert FinalizePhase()._sync_target_playlist(ctx, []) is None

    def test_update_stats_ignores_running_sibling_and_keeps_error(self):
        fake_db = _FakeDB()
        record = MagicMock()
        record.schedule_interval = None
        record.error_message = "earlier failure"
        completed = SyncRun(sync_id=1, target_id="plex", status="completed", execution_id="e1")
        completed.matched_count = 5
        completed.failed_count = 0
        running = SyncRun(sync_id=1, target_id="jellyfin", status="running", execution_id="e2")
        running.matched_count = 99
        running.failed_count = 99
        fake_db.by_entity[ScheduledPlaylistSync] = [record]
        fake_db.by_entity[SyncRun] = [completed, running]

        FinalizePhase()._update_stats(fake_db, _FakeCtx(1, "plex", fake_db))

        assert record.matched_count == 5
        assert record.failed_count == 0
        assert record.error_message == "earlier failure"

    def test_update_stats_clears_error_when_all_targets_completed(self):
        fake_db = _FakeDB()
        record = MagicMock()
        record.schedule_interval = None
        record.error_message = "earlier failure"
        plex = SyncRun(sync_id=1, target_id="plex", status="completed", execution_id="e1")
        plex.matched_count = 3
        plex.failed_count = 0
        jellyfin = SyncRun(sync_id=1, target_id="jellyfin", status="completed", execution_id="e2")
        jellyfin.matched_count = 2
        jellyfin.failed_count = 0
        fake_db.by_entity[ScheduledPlaylistSync] = [record]
        fake_db.by_entity[SyncRun] = [plex, jellyfin]

        FinalizePhase()._update_stats(fake_db, _FakeCtx(1, "plex", fake_db))

        assert record.matched_count == 5
        assert record.error_message is None
