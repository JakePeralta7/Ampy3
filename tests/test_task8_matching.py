"""Task 8 matching tests: preloaded per-row matching, batched durability,
duplicate/missing-id counting, ordered finalize collection, snapshot
score parity, PlaylistSync reorder propagation, manual matcher parity."""

import asyncio
import re
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from src.app.core.errors import UpstreamUnavailableError
from src.app.models import (
    PlaylistTrack,
    PlaylistTrackTarget,
    SyncRun,
    SyncRunTrack,
)
from src.app.worker import match_persist, phases
from src.app.worker.matcher import TrackMatcher
from src.app.worker.phases import FinalizePhase, MatchPhase
from src.app.worker.playlist_sync import PlaylistSync


class _FakeResult:
    def __init__(self, rows) -> None:  # noqa: ANN001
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
    def __init__(self) -> None:
        self.calls: list = []
        self.by_entity: dict = {}

    def execute(self, stmt, _params=None, **_kwargs):
        self.calls.append(stmt)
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

    def flush(self):
        pass


def _inserts(db: _FakeDB) -> list[str]:
    return [
        str(call.compile(compile_kwargs={"literal_binds": True}))
        for call in db.calls
        if type(call).__name__ == "Insert"
    ]


class _FakeCtx:
    def __init__(self, db, sync_id: int = 1, target_id: str = "jellyfin") -> None:
        self.sync_id = sync_id
        self.target_id = target_id
        self.sync_run_id = None
        self.execution_id = None
        self.playlist_title = "Mix"
        self.source_url = "https://www.deezer.com/playlist/1"
        self.target = None
        self._db = db

    def session(self):
        return nullcontext(self._db)


def _make_track(position: int, title: str, item_id, track_id: int | None = None):  # noqa: ANN001
    track = PlaylistTrack(sync_id=1, position=position, source_title=title, item_id=item_id)
    track.id = track_id if track_id is not None else position + 100
    return track


class _TitleEngine:
    """Matches every track to item_id derived from its title."""

    async def run(self, track, rules=None):  # noqa: ANN001
        return [
            {
                "item_id": f"target-{track.title}",
                "title": track.title,
                "artist_name": track.artist_name,
                "_rule_id": 3,
                "score": 0.9,
            }
        ]


def _patch_engine(monkeypatch, engine) -> None:  # noqa: ANN001
    monkeypatch.setattr(phases, "get_active_rules_sync", lambda: [object()])
    monkeypatch.setattr(phases, "MatchEngine", lambda target: engine)
    monkeypatch.setattr(match_persist, "run_async", lambda coro: asyncio.run(coro))


def test_match_phase_duplicates_matched_per_position(monkeypatch):
    db = _FakeDB()
    db.by_entity[PlaylistTrack] = [
        _make_track(0, "First", "dup", track_id=100),
        _make_track(1, "Second", "dup", track_id=101),
    ]
    _patch_engine(monkeypatch, _TitleEngine())

    result = MatchPhase().execute(_FakeCtx(db), {"track_items": ["dup", "dup"]})

    assert result.data == {"matched": 2, "failed": 0}
    inserts = _inserts(db)
    assert len(inserts) == 2
    # Each duplicate position got its own PlaylistTrackTarget row.
    assert any("(100," in sql or "VALUES (100," in sql for sql in inserts)
    assert any("(101," in sql or "VALUES (101," in sql for sql in inserts)


def test_match_phase_missing_item_id_counted_failed_with_reason(monkeypatch):
    db = _FakeDB()
    db.by_entity[PlaylistTrack] = [
        _make_track(0, "Kept", "src1", track_id=100),
        _make_track(1, "No Id", None, track_id=101),
    ]
    _patch_engine(monkeypatch, _TitleEngine())

    result = MatchPhase().execute(_FakeCtx(db), {"track_items": ["src1", ""]})

    assert result.data == {"matched": 1, "failed": 1}
    # The missing-id row's stale target entry is removed by the batch.
    deletes = [c for c in db.calls if type(c).__name__ == "Delete"]
    assert len(deletes) == 1


def test_match_phase_unknown_track_item_counted_failed(monkeypatch):
    db = _FakeDB()
    db.by_entity[PlaylistTrack] = [_make_track(0, "Kept", "src1")]
    _patch_engine(monkeypatch, _TitleEngine())

    result = MatchPhase().execute(_FakeCtx(db), {"track_items": ["src1", "ghost"]})

    assert result.data == {"matched": 1, "failed": 1}


# ── Batched durability (savepoint + commit per batch) ─────────────


class _Savepoint:
    def __init__(self, db: _BatchDB) -> None:
        self._db = db
        self._mark = 0

    def __enter__(self):
        self._mark = len(self._db.buffer)
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            del self._db.buffer[self._mark :]
        return False


class _BatchDB:
    """Fake session modelling durable vs buffered (uncommitted) writes."""

    def __init__(self, rows) -> None:  # noqa: ANN001
        self._rows = rows
        self.buffer: list[tuple[str, int]] = []
        # Previous run's matches are already durable.
        self.durable: list[tuple[str, int]] = [("insert", row.id) for row in rows]

    def execute(self, stmt, _params=None, **_kwargs):
        name = type(stmt).__name__
        if name == "Select":
            return _FakeResult(self._rows)
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        if name == "Insert":
            match = re.search(r"VALUES \((\d+),", sql)
            self.buffer.append(("insert", int(match.group(1))))
        elif name == "Delete":
            match = re.search(r"playlist_track_id = (\d+)", sql)
            self.buffer.append(("delete", int(match.group(1))))
        return _FakeResult([])

    def begin_nested(self):
        return _Savepoint(self)

    def commit(self):
        self.durable.extend(self.buffer)
        self.buffer.clear()

    def flush(self):
        pass


class _FailOnT3Engine:
    async def run(self, track, rules=None):  # noqa: ANN001
        if track.title == "T3":
            raise UpstreamUnavailableError("target down")
        return [{"item_id": f"new-{track.title}", "title": track.title, "score": 0.9}]


def test_match_phase_mid_playlist_failure_leaves_durable_prior_state(monkeypatch):
    rows = [_make_track(i, f"T{i}", f"src{i}", track_id=100 + i) for i in range(5)]
    db = _BatchDB(rows)
    _patch_engine(monkeypatch, _FailOnT3Engine())

    phase = MatchPhase()
    phase.batch_size = 2
    with pytest.raises(UpstreamUnavailableError):
        phase.execute(_FakeCtx(db), {"track_items": [f"src{i}" for i in range(5)]})

    # Batch 1 (T0, T1) committed durably.
    assert ("insert", 100) in db.durable
    assert ("insert", 101) in db.durable
    # Batch 2 (T2 buffered, T3 failed) rolled back to its savepoint: T2's
    # new upsert is NOT durable — only its previous-run row remains.
    assert db.durable.count(("insert", 102)) == 1
    # Unprocessed tracks keep previous matches: never all-unmatched.
    assert db.durable.count(("insert", 103)) == 1
    assert db.durable.count(("insert", 104)) == 1


# ── Finalize ordering + snapshot parity ───────────────────────────


def test_collect_matched_ids_orders_by_position():
    db = _FakeDB()
    tracks = []
    for position, item in [(2, "c"), (0, "a"), (1, "b")]:
        track = _make_track(position, f"Song {item}", f"src-{item}", track_id=100 + position)
        target = PlaylistTrackTarget(
            playlist_track_id=track.id, target_id="jellyfin", item_id=f"target-{item}"
        )
        track.targets.append(target)
        tracks.append(track)
    db.by_entity[PlaylistTrack] = tracks

    ids = FinalizePhase()._collect_matched_ids(db, _FakeCtx(db))

    select_sql = "\n".join(str(c) for c in db.calls)
    assert "ORDER BY playlist_tracks.position" in select_sql
    assert sorted(ids) == ["target-a", "target-b", "target-c"]


def test_snapshot_history_keys_by_position_and_carries_score():
    db = _FakeDB()
    run = SyncRun(sync_id=1, target_id="jellyfin", status="running", execution_id="e1")
    run.id = 5
    # Duplicate source item_id at two positions -> two history rows.
    run_tracks = []
    for position in (0, 1):
        rt = SyncRunTrack(run_id=5, position=position, item_id="dup", source_title="Song")
        rt.id = 200 + position
        run_tracks.append(rt)
    tracks = []
    for position in (0, 1):
        track = _make_track(position, "Song", "dup", track_id=100 + position)
        target = PlaylistTrackTarget(
            playlist_track_id=track.id,
            target_id="jellyfin",
            item_id=f"plex-{position}",
            title="Song",
        )
        target.match_score = 0.91
        track.targets.append(target)
        tracks.append(track)
    db.by_entity[SyncRun] = [run]
    db.by_entity[SyncRunTrack] = run_tracks
    db.by_entity[PlaylistTrack] = tracks
    ctx = _FakeCtx(db)
    ctx.sync_run_id = 5

    FinalizePhase()._snapshot_history(db, ctx)

    insert_sql = _inserts(db)[-1]
    assert "match_score" in insert_sql
    assert "0.91" in insert_sql
    # Both positions snapshotted (sync_run_track_id is the first column).
    assert "(200," in insert_sql or "VALUES (200," in insert_sql
    assert "201" in insert_sql


# ── PlaylistSync ordered comparison ───────────────────────────────


class _SyncFakeTarget:
    def __init__(self, *, current, details=None, details_error=None) -> None:  # noqa: ANN001
        self.current = current
        self.details = details
        self.details_error = details_error
        self.updated_items = None
        self.created = False

    async def get_playlist_by_source_id(self, source_id: str):
        return None

    async def get_playlist_details(self, playlist_id: str):
        if self.details_error is not None:
            raise self.details_error
        return self.details

    async def get_items_in_playlist(self, playlist_id: str):
        return [{"item_id": item} for item in self.current]

    async def update_playlist(self, playlist_id: str, items: list[dict]) -> bool:
        self.updated_items = items
        return True

    async def create_playlist(self, title, items, custom_metadata=None):  # noqa: ANN001
        self.created = True
        return "pl-new"


class _SyncHarness(PlaylistSync):
    def __init__(self, ctx, existing: str | None = "pl-1") -> None:
        super().__init__(ctx)
        self._existing = existing

    def get_existing_playlist_id(self, sync_id: int):
        return self._existing

    def save_playlist_id(self, sync_id: int, playlist_id: str) -> None:
        return None


def _sync_ctx(target) -> SimpleNamespace:  # noqa: ANN001
    return SimpleNamespace(
        target=target,
        target_id="Plex",
        sync_id=1,
        playlist_title="Playlist",
        source_url="https://www.deezer.com/playlist/123",
    )


async def test_playlist_sync_reorder_only_change_propagates():
    target = _SyncFakeTarget(current=["a", "b"], details={"ratingKey": "pl-1"})
    sync = _SyncHarness(_sync_ctx(target))

    result = await sync.sync(1, "Playlist", ["b", "a"], "https://www.deezer.com/playlist/123")

    assert result == "pl-1"
    assert [i["item_id"] for i in target.updated_items] == ["b", "a"]
    assert target.created is False


async def test_playlist_sync_same_order_skips_update():
    target = _SyncFakeTarget(current=["a", "b"], details={"ratingKey": "pl-1"})
    sync = _SyncHarness(_sync_ctx(target))

    result = await sync.sync(1, "Playlist", ["a", "b"], "https://www.deezer.com/playlist/123")

    assert result == "pl-1"
    assert target.updated_items is None


async def test_playlist_sync_upstream_details_error_does_not_create_duplicate():
    target = _SyncFakeTarget(current=[], details_error=UpstreamUnavailableError("plex down"))
    sync = _SyncHarness(_sync_ctx(target))

    with pytest.raises(UpstreamUnavailableError):
        await sync.sync(1, "Playlist", ["a"], "https://www.deezer.com/playlist/123")
    assert target.created is False


# ── Manual matcher parity ─────────────────────────────────────────


class _MatcherDB:
    def __init__(self, row) -> None:  # noqa: ANN001
        self._row = row
        self.calls: list = []

    def execute(self, stmt, _params=None, **_kwargs):
        self.calls.append(stmt)
        return _FakeResult([self._row] if self._row else [])

    def flush(self):
        pass


class _MatcherCtx:
    def __init__(self, db) -> None:  # noqa: ANN001
        self.sync_id = 1
        self.target_id = "jellyfin"
        self.user_id = "user-1"
        self.target = None
        self._db = db

    def session(self):
        return nullcontext(self._db)


def test_manual_matcher_propagates_infra_errors(monkeypatch):
    import src.app.worker.matcher as matcher_mod

    row = _make_track(0, "Song", "src1")
    ctx = _MatcherCtx(_MatcherDB(row))

    class _DownEngine:
        def __init__(self, target) -> None:
            pass

        async def run(self, track, rules=None):  # noqa: ANN001
            raise UpstreamUnavailableError("target down")

    monkeypatch.setattr(matcher_mod, "get_active_rules_sync", lambda: [object()])
    monkeypatch.setattr(matcher_mod, "MatchEngine", _DownEngine)
    monkeypatch.setattr(match_persist, "run_async", lambda coro: asyncio.run(coro))

    with pytest.raises(UpstreamUnavailableError):
        TrackMatcher(ctx).match("src1")


def test_manual_matcher_persists_match_score_like_bulk(monkeypatch):
    import src.app.worker.matcher as matcher_mod

    row = _make_track(0, "Song", "src1")
    db = _MatcherDB(row)
    ctx = _MatcherCtx(db)

    class _OkEngine:
        def __init__(self, target) -> None:
            pass

        async def run(self, track, rules=None):  # noqa: ANN001
            return [
                {
                    "item_id": "target-1",
                    "title": "Song",
                    "artist_name": "Artist",
                    "_rule_id": 7,
                    "score": 0.87,
                }
            ]

    monkeypatch.setattr(matcher_mod, "get_active_rules_sync", lambda: [object()])
    monkeypatch.setattr(matcher_mod, "MatchEngine", _OkEngine)
    monkeypatch.setattr(matcher_mod, "log_event_sync", lambda **_kw: None)
    monkeypatch.setattr(match_persist, "run_async", lambda coro: asyncio.run(coro))

    result = TrackMatcher(ctx).match("src1")

    assert result.matched is True
    assert result.score == 0.87
    insert_sql = _inserts(db)[-1]
    assert "match_score" in insert_sql
    assert "0.87" in insert_sql


# ── PG-gated real-session durability (skipped without a test DB) ──


def _pg_batch_test(monkeypatch) -> None:  # noqa: ANN001
    # Deliberately synchronous: MatchPhase.execute is sync Celery-side code
    # whose run_async bridge is patched to asyncio.run(), which cannot be
    # called from inside a running loop.  (Production bridges via a
    # dedicated loop thread in worker/session.run_async instead.)  Keeping
    # this harness sync runs the phase exactly as the worker would, outside
    # any event loop, so the PG durability assertions genuinely execute.
    import os

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    url = os.environ["AMPY3_TEST_DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    from src.app.db import Base

    engine = create_engine(url)
    try:
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        with session_factory() as db:
            db.execute(
                text(
                    "INSERT INTO user_sessions "
                    "(id, plex_user_id, username, plex_token, expires_at) "
                    "VALUES ('s1', 'user1', 'U', 't', now())"
                )
            )
            db.execute(
                text(
                    "INSERT INTO scheduled_playlist_syncs (id, user_id, source, source_url, "
                    "target_playlist_name, schedule_interval, is_active, next_sync_at, "
                    "matched_count, failed_count) VALUES (1, 'user1', 'deezer', "
                    "'https://example.test/p', 'Mix', 'once', TRUE, now(), 0, 0)"
                )
            )
            for i in range(5):
                db.execute(
                    text(
                        "INSERT INTO playlist_tracks "
                        "(id, sync_id, position, source_title, item_id) "
                        "VALUES (:id, 1, :pos, :title, :item)"
                    ),
                    {"id": 100 + i, "pos": i, "title": f"T{i}", "item": f"src{i}"},
                )
                db.execute(
                    text(
                        "INSERT INTO playlist_track_targets "
                        "(playlist_track_id, target_id, item_id) "
                        "VALUES (:id, 'jellyfin', 'old-item')"
                    ),
                    {"id": 100 + i},
                )
            db.commit()

        class _Ctx:
            sync_id = 1
            target_id = "jellyfin"
            target = None
            user_id = "user1"
            execution_id = None
            sync_run_id = None

            def session(self):  # noqa: ANN202
                from contextlib import contextmanager

                @contextmanager
                def _scope():
                    session = session_factory()
                    try:
                        yield session
                        session.commit()
                    except Exception:
                        session.rollback()
                        raise
                    finally:
                        session.close()

                return _scope()

        _patch_engine(monkeypatch, _FailOnT3Engine())
        phase = MatchPhase()
        phase.batch_size = 2
        with pytest.raises(UpstreamUnavailableError):
            phase.execute(_Ctx(), {"track_items": [f"src{i}" for i in range(5)]})

        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT playlist_track_id, item_id FROM playlist_track_targets "
                    "ORDER BY playlist_track_id"
                )
            ).all()
        by_id = dict(rows)
        assert by_id[100] == "new-T0"
        assert by_id[101] == "new-T1"
        # Batch 2 rolled back; unprocessed tracks keep previous matches.
        assert by_id[102] == "old-item"
        assert by_id[103] == "old-item"
        assert by_id[104] == "old-item"
    finally:
        engine.dispose()


def test_match_phase_durability_postgres(monkeypatch):
    import os

    if not os.environ.get("AMPY3_TEST_DATABASE_URL"):
        pytest.skip("AMPY3_TEST_DATABASE_URL not set: PG-gated durability test")
    _pg_batch_test(monkeypatch)


def test_sync_run_track_target_model_has_match_score():
    assert "match_score" in PlaylistTrackTarget.__table__.columns
    from src.app.models import SyncRunTrackTarget

    assert "match_score" in SyncRunTrackTarget.__table__.columns
