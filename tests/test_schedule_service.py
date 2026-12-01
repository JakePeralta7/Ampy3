"""Service-level tests for schedule CRUD and bulk actions.

The router is now a thin wrapper, so these exercise the logic that used to live
inside it (validation, target replacement, scheduling, bulk ownership scoping).
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.app.core.errors import BadRequestError, ConflictError, NotFoundError
from src.app.db import Base
from src.app.models import ScheduledPlaylistSync, ScheduleTarget
from src.app.services import schedule_service


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


@pytest.fixture(autouse=True)
def _no_scheduler(monkeypatch):
    """Keep the scheduler out of these tests; it is asserted separately."""

    async def _reload():
        return None

    async def _trigger(sync):  # noqa: ANN001
        return SimpleNamespace(id=f"task-{sync.id}")

    monkeypatch.setattr(
        "src.app.services.scheduler.SchedulerService.reload_schedules",
        staticmethod(_reload),
    )
    monkeypatch.setattr(
        "src.app.services.scheduler.SchedulerService.trigger_sync_now",
        staticmethod(_trigger),
    )


async def _seed(db: AsyncSession, user_id: str = "u", name: str = "Mix") -> int:
    sync = ScheduledPlaylistSync(
        user_id=user_id,
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name=name,
        schedule_interval="daily",
        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    db.add(sync)
    await db.flush()
    db.add(ScheduleTarget(sync_id=sync.id, target_id="Plex"))
    await db.commit()
    return sync.id


async def _targets(db: AsyncSession, sync_id: int) -> list[str]:
    result = await db.execute(select(ScheduleTarget).where(ScheduleTarget.sync_id == sync_id))
    return sorted(st.target_id for st in result.scalars().all())


async def test_create_persists_targets_and_arms_the_scheduler(session):
    sync = await schedule_service.create_schedule(
        session,
        user_id="u",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name="Mix",
        schedule_interval="daily",
        target_ids=["Plex", "Jellyfin"],
    )

    assert sync.id is not None
    assert sync.user_id == "u"
    assert sorted(sync.target_ids) == ["Jellyfin", "Plex"]
    assert await _targets(session, sync.id) == ["Jellyfin", "Plex"]


async def test_create_rejects_an_invalid_interval(session):
    with pytest.raises(BadRequestError):
        await schedule_service.create_schedule(
            session,
            user_id="u",
            source="youtube_music",
            source_url="https://music.youtube.com/playlist?list=PL1",
            target_playlist_name="Mix",
            schedule_interval="fortnightly",
            target_ids=["Plex"],
        )


async def test_create_rejects_a_bad_youtube_url(session):
    with pytest.raises(BadRequestError):
        await schedule_service.create_schedule(
            session,
            user_id="u",
            source="youtube_music",
            source_url="https://example.com/not-a-playlist",
            target_playlist_name="Mix",
            schedule_interval="daily",
            target_ids=["Plex"],
        )


async def test_create_rejects_an_unknown_target(session):
    with pytest.raises(BadRequestError):
        await schedule_service.create_schedule(
            session,
            user_id="u",
            source="youtube_music",
            source_url="https://music.youtube.com/playlist?list=PL1",
            target_playlist_name="Mix",
            schedule_interval="daily",
            target_ids=["NotATarget"],
        )


async def test_update_replaces_targets_and_recomputes_next_run(session):
    sync_id = await _seed(session)

    updated = await schedule_service.update_schedule(
        session,
        sync_id=sync_id,
        user_id="u",
        target_ids=["Jellyfin"],
        schedule_interval="weekly",
        target_playlist_name="Renamed",
    )

    assert updated.target_playlist_name == "Renamed"
    assert updated.schedule_interval == "weekly"
    # SQLite drops tzinfo on read, so compare against "now" instead of the
    # seeded row: a weekly interval must land ~7 days ahead.
    remaining = updated.next_sync_at - datetime.now(UTC)
    assert timedelta(days=6, hours=23) < remaining < timedelta(days=7, hours=1)
    assert await _targets(session, sync_id) == ["Jellyfin"]


async def test_update_is_scoped_to_the_owner(session):
    sync_id = await _seed(session, user_id="owner")

    with pytest.raises(NotFoundError):
        await schedule_service.update_schedule(
            session, sync_id=sync_id, user_id="other", target_playlist_name="Hijacked"
        )


async def test_delete_removes_the_row_and_reports_the_name(session):
    sync_id = await _seed(session, name="To delete")

    name = await schedule_service.delete_schedule(session, sync_id=sync_id, user_id="u")

    assert name == "To delete"
    assert await schedule_service.fetch_schedules(session, [sync_id], user_id="u") == []


async def test_bulk_toggle_sets_active_for_owned_rows_only(session):
    mine = await _seed(session, user_id="u", name="Mine")
    theirs = await _seed(session, user_id="elsewhere", name="Theirs")

    with pytest.raises(NotFoundError):
        await schedule_service.bulk_toggle_active(
            session, user_id="u", sync_ids=[theirs], is_active=False
        )

    changed = await schedule_service.bulk_toggle_active(
        session, user_id="u", sync_ids=[mine], is_active=False
    )

    assert [s.id for s in changed] == [mine]
    refreshed = await schedule_service.fetch_schedule(session, mine, user_id="u", with_runs=False)
    assert refreshed.is_active is False


async def test_bulk_delete_removes_every_owned_row(session):
    first = await _seed(session, name="One")
    second = await _seed(session, name="Two")

    deleted = await schedule_service.bulk_delete(session, user_id="u", sync_ids=[first, second])

    assert sorted(s.id for s in deleted) == sorted([first, second])
    assert await schedule_service.fetch_schedules(session, [first, second], user_id="u") == []


async def test_bulk_sync_now_skips_rows_already_running(session, monkeypatch):
    first = await _seed(session, name="One")
    second = await _seed(session, name="Two")

    async def _trigger(sync):  # noqa: ANN001
        return None if sync.id == first else SimpleNamespace(id=f"task-{sync.id}")

    monkeypatch.setattr(
        "src.app.services.scheduler.SchedulerService.trigger_sync_now",
        staticmethod(_trigger),
    )

    task_ids, skipped, syncs = await schedule_service.bulk_sync_now(
        session, user_id="u", sync_ids=[first, second]
    )

    assert task_ids == [f"task-{second}"]
    assert skipped == [first]
    assert len(syncs) == 2


async def test_trigger_now_raises_conflict_when_a_run_is_in_flight(session, monkeypatch):
    sync_id = await _seed(session)

    async def _trigger(sync):  # noqa: ANN001
        return None

    monkeypatch.setattr(
        "src.app.services.scheduler.SchedulerService.trigger_sync_now",
        staticmethod(_trigger),
    )

    with pytest.raises(ConflictError):
        await schedule_service.trigger_schedule_now(session, sync_id=sync_id, user_id="u")
