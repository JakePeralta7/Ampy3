"""Celery E2E: parent dispatch and child sync through the real pipeline.

Exercises ``sync_playlists_task`` (fetch once, claim, dispatch) and
``sync_target_task`` (match + finalize) against a real PostgreSQL database
with a fake source, fake target, and fake match engine — every other layer
(real ``SyncPipeline`` phases, real claim/dispatch bookkeeping, real
``_update_stats`` advisory lock) is production code.

PostgreSQL-only because the pipeline takes ``pg_advisory_xact_lock`` and uses
Postgres upserts in its claim path. Gated on ``AMPY3_TEST_DATABASE_URL``
(the Task 6/13 pattern); the CI migration-tests job sets it and runs this
file. A dedicated throwaway database is created and dropped per test.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.models import PlaylistMetadata, TrackMetadata
from app.db import Base
from app.models import (
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
    UserSession,
)
from app.worker import phases, tasks
from tests.postgres import (
    guard_database_name,
    is_configured,
    quote_identifier,
    require_sync_database_url,
)

TEST_DB_NAME = "ampy3_e2e_test"

pytestmark = pytest.mark.skipif(
    not is_configured(),
    reason="AMPY3_TEST_DATABASE_URL not set: Celery E2E needs PostgreSQL (CI migration job)",
)


def _sync_url(database: str) -> str:
    url = make_url(require_sync_database_url()).set(
        drivername="postgresql+psycopg", database=database
    )
    return url.render_as_string(hide_password=False)


def _admin_engine():
    return create_engine(_sync_url("postgres"), isolation_level="AUTOCOMMIT")


@pytest.fixture
def e2e_factory(monkeypatch):
    """Fresh throwaway Postgres DB with every production SessionLocal pointed at it."""
    guard_database_name(TEST_DB_NAME)
    quoted_name = quote_identifier(TEST_DB_NAME)
    admin = _admin_engine()
    with admin.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {quoted_name}"))
        conn.execute(text(f"CREATE DATABASE {quoted_name}"))
    admin.dispose()

    engine = create_engine(_sync_url(TEST_DB_NAME))
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    recorded: dict = {"audit": [], "registered": [], "fetch_phases": []}

    def _log_event_sync(**kwargs):
        recorded["audit"].append(kwargs)

    monkeypatch.setattr("app.db.SessionLocal", factory)
    monkeypatch.setattr("app.worker.session.SessionLocal", factory)
    monkeypatch.setattr("app.services.config_fingerprint.SessionLocal", factory)
    monkeypatch.setattr(tasks, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(tasks, "log_event_sync", _log_event_sync)
    monkeypatch.setattr(
        tasks, "register_sync_task", lambda sync_id, task_id: recorded["registered"].append(task_id)
    )
    monkeypatch.setattr(tasks, "unregister_sync_task", lambda *args: None)
    monkeypatch.setattr(
        tasks, "set_fetch_phase", lambda *args, **kw: recorded["fetch_phases"].append(args)
    )
    factory.recorded = recorded  # type: ignore[attr-defined]
    yield factory
    engine.dispose()
    guard_database_name(TEST_DB_NAME)
    quoted_name = quote_identifier(TEST_DB_NAME)
    admin = _admin_engine()
    with admin.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :name AND pid <> pg_backend_pid()"
            ),
            {"name": TEST_DB_NAME},
        )
        conn.execute(text(f"DROP DATABASE IF EXISTS {quoted_name}"))
    admin.dispose()


# ─── Fakes at the seams (source, target, engine, target playlist write) ─────


class _FakeSource:
    source_id = "deezer"
    display_name = "Deezer"

    @classmethod
    def supports_url(cls, url):
        return True

    async def get_playlist(self, url):
        return PlaylistMetadata(
            source_id="deezer-1",
            source="deezer",
            title="E2E Playlist",
            tracks=[
                TrackMetadata(
                    title="Song 1", artist_name="Artist", duration_ms=1000, source_id="src-1"
                ),
                TrackMetadata(
                    title="Song 2", artist_name="Artist", duration_ms=2000, source_id="src-2"
                ),
            ],
            external_url=url,
        )


_MATCHES = {"src-1": "plex-1", "src-2": "plex-2"}


class _FakeEngine:
    def __init__(self, target):
        self.target = target

    async def run(self, track, rules=None):
        return [
            {
                "item_id": _MATCHES[track.source_id],
                "title": track.title,
                "artist_name": track.artist_name,
                "_rule_id": 3,
                "score": 0.91,
            }
        ]


class _FakeTarget:
    async def test_connection(self):
        return None


class _FakePlaylistSync:
    """Captures the finalize write instead of talking to a media server."""

    captured: list = []

    def __init__(self, ctx):
        self.ctx = ctx

    async def sync(self, sync_id, title, item_ids, source_url):
        type(self).captured.append(list(item_ids))
        return "pl-fake-1"

    def get_existing_playlist_id(self, sync_id):
        return "pl-fake-1"


@pytest.fixture
def fake_io(monkeypatch):
    _FakePlaylistSync.captured = []
    monkeypatch.setattr(phases.SourceRegistry, "get", lambda source_id: _FakeSource)
    monkeypatch.setattr(phases, "get_active_rules_sync", lambda: [object()])
    monkeypatch.setattr(phases, "MatchEngine", _FakeEngine)
    monkeypatch.setattr(
        "app.services.get_sync_target",
        AsyncMock(return_value=_FakeTarget()),
    )
    monkeypatch.setattr("app.worker.playlist_sync.PlaylistSync", _FakePlaylistSync)
    return _FakePlaylistSync


def _seed_sync(factory) -> int:
    with factory() as db:
        db.add(
            UserSession(
                id="e2e-session",
                plex_user_id="local",
                username="local",
                plex_token="",
                expires_at=datetime(2099, 1, 1, tzinfo=UTC),
            )
        )
        db.flush()
        sync = ScheduledPlaylistSync(
            user_id="local",
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="E2E Playlist",
            schedule_interval="once",
            next_sync_at=datetime.now(UTC),
        )
        db.add(sync)
        db.commit()
        return sync.id


def test_parent_dispatch_runs_child_through_real_pipeline(e2e_factory, fake_io):
    sync_id = _seed_sync(e2e_factory)

    def fake_delay(**kwargs):
        # In-process broker: run the child task synchronously with the exact
        # kwargs the parent dispatch produced.
        result = tasks.sync_target_task.run(**kwargs)
        assert result["status"] == "SUCCESS"
        return SimpleNamespace(id="child-task-1")

    original_delay = tasks.sync_target_task.delay
    tasks.sync_target_task.delay = fake_delay
    try:
        result = tasks.sync_playlists_task.run(
            playlist_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex"],
            sync_id=sync_id,
            user_id="local",
            execution_id="exec-e2e-1",
        )
    finally:
        tasks.sync_target_task.delay = original_delay

    assert result == {"status": "DISPATCHED", "sync_id": sync_id, "execution_id": "exec-e2e-1"}

    with e2e_factory() as db:
        run = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalars().one()
        assert run.status == "completed"
        assert run.matched_count == 2
        assert run.failed_count == 0
        assert run.execution_id == "exec-e2e-1"

        tracks = (
            db.execute(select(PlaylistTrack).where(PlaylistTrack.sync_id == sync_id))
            .scalars()
            .all()
        )
        assert [t.position for t in tracks] == [0, 1]

        targets = (
            db.execute(
                select(PlaylistTrackTarget).where(
                    PlaylistTrackTarget.playlist_track_id.in_([t.id for t in tracks])
                )
            )
            .scalars()
            .all()
        )
        assert {t.item_id for t in targets} == {"plex-1", "plex-2"}

        sync_row = db.get(ScheduledPlaylistSync, sync_id)
        assert sync_row.matched_count == 2
        assert sync_row.failed_count == 0

    # Finalize wrote the matched ids to the target in source order.
    assert fake_io.captured == [["plex-1", "plex-2"]]
    completed = [e for e in e2e_factory.recorded["audit"] if e["event_type"] == "sync.completed"]
    assert len(completed) == 1
    assert completed[0]["actor_user_id"] == "local"


def test_sync_target_task_direct_through_real_pipeline(e2e_factory, fake_io):
    sync_id = _seed_sync(e2e_factory)
    with e2e_factory() as db:
        db.add_all(
            [
                PlaylistTrack(sync_id=sync_id, position=0, source_title="Song 1", item_id="src-1"),
                PlaylistTrack(sync_id=sync_id, position=1, source_title="Song 2", item_id="src-2"),
            ]
        )
        db.commit()

    result = tasks.sync_target_task.run(
        sync_id=sync_id,
        target_id="Plex",
        playlist_title="E2E Playlist",
        track_items=["src-1", "src-2"],
        source="deezer",
        playlist_url="https://www.deezer.com/playlist/1",
        execution_id="exec-direct-1",
        user_id="local",
    )

    assert result["status"] == "SUCCESS"
    assert result["stats"]["matched"] == 2
    assert result["stats"]["failed"] == 0
    with e2e_factory() as db:
        run = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalars().one()
        assert run.status == "completed"
        assert run.matched_count == 2
    assert fake_io.captured == [["plex-1", "plex-2"]]
