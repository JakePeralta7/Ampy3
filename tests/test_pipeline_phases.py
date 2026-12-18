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
from src.app.worker import match_persist, phases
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
        monkeypatch.setattr(match_persist, "run_async", lambda coro: asyncio.run(coro))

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
        monkeypatch.setattr(match_persist, "run_async", lambda coro: asyncio.run(coro))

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


# ─── Real-DB scoping tests ───────────────────────────────────────────────────
# The fake-session tests above assert statement shapes and call wiring. The
# scoping-critical paths — which rows a phase may touch — run here against a
# real SQLite database (conftest `sync_db_factory`) so where-clauses are
# actually executed. (_update_stats stays fake-only above: it takes a
# Postgres advisory lock; the PG-gated Celery E2E covers it end to end.)


def _seed_sync(db, sync_id: int) -> None:
    from datetime import UTC, datetime

    db.add(
        ScheduledPlaylistSync(
            id=sync_id,
            user_id="local",
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Pl",
            schedule_interval="daily",
            next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )


def _seed_run(db, sync_id: int, target_id: str, execution_id: str, **kwargs) -> SyncRun:
    run = SyncRun(sync_id=sync_id, target_id=target_id, execution_id=execution_id, **kwargs)
    db.add(run)
    db.flush()
    return run


class TestPipelinePhasesRealDB:
    """Filter-blind fakes removed for these paths: real where-clauses run."""

    def test_set_counts_scopes_by_run_id_not_recency(self, sync_db_factory):
        with sync_db_factory() as db:
            _seed_sync(db, 1)
            mine = _seed_run(db, 1, "jellyfin", "e1", status="running")
            newer_sibling = _seed_run(
                db, 1, "jellyfin", "e2", status="running", matched_count=0, failed_count=0
            )
            db.commit()
            ctx = _FakeCtx(1, "jellyfin", db, sync_run_id=mine.id)
            FinalizePhase()._set_counts(db, ctx, 7, 2)
            db.commit()
            assert (mine.matched_count, mine.failed_count) == (7, 2)
            assert (newer_sibling.matched_count, newer_sibling.failed_count) == (0, 0)

    def test_set_counts_falls_back_to_execution_scope(self, sync_db_factory):
        with sync_db_factory() as db:
            _seed_sync(db, 1)
            mine = _seed_run(db, 1, "jellyfin", "e1", status="running")
            sibling = _seed_run(db, 1, "jellyfin", "e2", status="running")
            db.commit()
            ctx = _FakeCtx(1, "jellyfin", db, execution_id="e1")
            FinalizePhase()._set_counts(db, ctx, 3, 1)
            db.commit()
            assert (mine.matched_count, mine.failed_count) == (3, 1)
            assert (sibling.matched_count, sibling.failed_count) == (0, 0)

    def test_run_for_ctx_rejects_run_of_another_target(self, sync_db_factory):
        with sync_db_factory() as db:
            _seed_sync(db, 1)
            other = _seed_run(db, 1, "plex", "e1", status="running")
            db.commit()
            ctx = _FakeCtx(1, "jellyfin", db, sync_run_id=other.id)
            # No-op: the run belongs to a different target, counts untouched.
            FinalizePhase()._set_counts(db, ctx, 9, 9)
            db.commit()
            assert (other.matched_count, other.failed_count) == (0, 0)

    def test_mark_completed_only_completes_own_run(self, sync_db_factory):
        with sync_db_factory() as db:
            _seed_sync(db, 1)
            mine = _seed_run(db, 1, "jellyfin", "e1", status="running")
            sibling = _seed_run(db, 1, "jellyfin", "e2", status="running")
            db.commit()
            ctx = _FakeCtx(1, "jellyfin", db, sync_run_id=mine.id)
            FinalizePhase()._mark_completed(db, ctx)
            db.commit()
            assert mine.status == "completed"
            assert sibling.status == "running"

    def test_save_source_tracks_deletes_only_own_removed_positions(self, sync_db_factory):
        from sqlalchemy import select

        with sync_db_factory() as db:
            _seed_sync(db, 1)
            _seed_sync(db, 2)
            for pos in (0, 1, 2):
                db.add(
                    PlaylistTrack(
                        sync_id=1, position=pos, source_title=f"Old {pos}", item_id=f"old-{pos}"
                    )
                )
            db.add(PlaylistTrack(sync_id=2, position=5, source_title="Other", item_id="other-5"))
            db.commit()

            track_rows = [
                {"position": 0, "source_title": "New 0", "item_id": "new-0"},
                {"position": 1, "source_title": "New 1", "item_id": "new-1"},
            ]
            FetchPhase()._save_source_tracks(
                db,
                None,
                "https://www.deezer.com/playlist/1",
                "deezer",
                "Pl",
                track_rows,
                [],
                sync_id=1,
            )
            db.commit()

            sync1 = (
                db.execute(
                    select(PlaylistTrack)
                    .where(PlaylistTrack.sync_id == 1)
                    .order_by(PlaylistTrack.position)
                )
                .scalars()
                .all()
            )
            sync2 = (
                db.execute(select(PlaylistTrack).where(PlaylistTrack.sync_id == 2)).scalars().all()
            )
        assert [(t.position, t.source_title) for t in sync1] == [(0, "New 0"), (1, "New 1")]
        assert [(t.position, t.source_title) for t in sync2] == [(5, "Other")]

    def test_preload_snapshots_scopes_to_owning_sync(self, sync_db_factory):
        with sync_db_factory() as db:
            _seed_sync(db, 1)
            _seed_sync(db, 2)
            db.add(PlaylistTrack(sync_id=1, position=0, source_title="A", item_id="a"))
            db.add(PlaylistTrack(sync_id=1, position=1, source_title="B", item_id="b"))
            db.add(PlaylistTrack(sync_id=2, position=0, source_title="X", item_id="x"))
            db.commit()

            ctx = _FakeCtx(1, "jellyfin", db)
            snapshots = MatchPhase()._preload_track_snapshots(db, ctx)
        assert [(s["position"], s["item_id"]) for s in snapshots] == [(0, "a"), (1, "b")]

    def test_snapshot_history_scopes_to_own_run(self, sync_db_factory):
        from sqlalchemy import select

        with sync_db_factory() as db:
            _seed_sync(db, 1)
            mine = _seed_run(db, 1, "jellyfin", "e1", status="running")
            sibling = _seed_run(db, 1, "jellyfin", "e2", status="running")
            track = PlaylistTrack(sync_id=1, position=0, source_title="Song 1", item_id="src1")
            db.add(track)
            db.flush()
            db.add(
                PlaylistTrackTarget(
                    playlist_track_id=track.id,
                    target_id="jellyfin",
                    item_id="plex-1",
                    title="Song 1",
                )
            )
            mine_track = SyncRunTrack(
                run_id=mine.id, position=0, item_id="src1", source_title="Song 1"
            )
            sibling_track = SyncRunTrack(
                run_id=sibling.id, position=0, item_id="src1", source_title="Song 1"
            )
            db.add_all([mine_track, sibling_track])
            db.commit()

            ctx = _FakeCtx(1, "jellyfin", db, sync_run_id=mine.id)
            FinalizePhase()._snapshot_history(db, ctx, run_id=mine.id)
            db.commit()

            rows = db.execute(select(SyncRunTrackTarget)).scalars().all()
            assert len(rows) == 1
            assert rows[0].sync_run_track_id == mine_track.id
            assert rows[0].item_id == "plex-1"
