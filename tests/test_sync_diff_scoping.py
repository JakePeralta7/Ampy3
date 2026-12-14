"""Regression for A-04: sync diff must scope run lookups to the requested sync."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.dialects import postgresql

from src.app.api import syncs as syncs_api
from src.app.auth.dependencies import CurrentUser
from src.app.models import ScheduledPlaylistSync, SyncRun, SyncRunTrack
from src.app.services import sync_service as sync_service_module
from src.app.services.sync_service import SyncNotFoundError, SyncService


class FakeSyncResult:
    def scalar_one_or_none(self):
        class FakeSync:
            id = 1
            user_id = "u"

        return FakeSync()


class FakeRunsResult:
    def scalars(self):
        class _Scalars:
            def all(self):
                return []

        return _Scalars()


class FakeSession:
    def __init__(self):
        self.executed = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, stmt):
        self.executed.append(stmt)
        # First call is the sync existence check, second the runs lookup.
        return FakeSyncResult() if len(self.executed) == 1 else FakeRunsResult()


async def test_diff_requires_runs_of_the_same_sync(monkeypatch):
    """Cross-sync run IDs must not be resolvable via the diff endpoint."""
    fake = FakeSession()
    monkeypatch.setattr(sync_service_module, "AsyncSessionLocal", lambda: fake)

    with pytest.raises(SyncNotFoundError) as exc_info:
        await syncs_api.get_sync_diff(
            sync_id=5, db=None, from_run=100, to_run=101, user=CurrentUser(plex_user_id="u")
        )

    assert exc_info.value.status_code == 404
    assert "not found for this sync" in str(exc_info.value.message)

    runs_stmt = fake.executed[1]
    sql = str(runs_stmt.compile(dialect=postgresql.dialect()))
    assert "WHERE sync_runs.sync_id" in sql
    assert "sync_runs.id IN" in sql


@pytest.mark.parametrize("item_id", ["dup", None])
async def test_diff_does_not_collapse_duplicate_tracks(session, item_id):
    """Duplicate (or null-id) tracks at positions 0/1 must diff as 2 entries.

    History rows are written per playlist position (worker/pipeline.py),
    and the write path keys them by position (worker/phases.py); keying
    the read-side diff by item_id alone collapsed both rows onto one.
    """
    sync = ScheduledPlaylistSync(
        user_id="u",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name="Mix",
        schedule_interval="daily",
        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    session.add(sync)
    await session.flush()

    runs = []
    for _ in range(2):
        run = SyncRun(sync_id=sync.id, target_id="Plex", status="completed")
        session.add(run)
        await session.flush()
        runs.append(run)
        for position in (0, 1):
            session.add(
                SyncRunTrack(
                    run_id=run.id,
                    position=position,
                    item_id=item_id,
                    source_title="Song",
                )
            )
    await session.commit()

    result = await SyncService().get_sync_diff(
        sync.id, "u", runs[0].id, runs[1].id, session=session
    )

    assert len(result.added) + len(result.removed) + len(result.unchanged) == 2
    assert len(result.unchanged) == 2
