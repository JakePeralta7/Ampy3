"""Bulk schedule actions under production session settings (Task 6 fix).

Production ``AsyncSessionLocal`` uses ``expire_on_commit=True``
(``src/app/db.py``), unlike the ``expire_on_commit=False`` factory in
``tests/test_schedule_service.py``. Before the fix, the objects returned by
``schedule_service.bulk_toggle_active`` were expired at commit, so the
audit-summary dereference in ``api/schedules.py``
(``s.target_playlist_name``) performed implicit IO on an expired async
object and raised ``MissingGreenlet`` (Task 2 probe, 2026-12-11).

The service now captures IDs before commit and refetches after it, so the
toggle test is a plain regression test. The delete test remains a green
characterization from Task 2 (deleted objects are detached at commit with
loaded attributes retained, so the bulk delete audit dereference does not
raise); ``bulk_delete`` was intentionally left untouched.

Dialect limits: the local tests run on SQLite/aiosqlite in-memory.
Object-expiry semantics are SQLAlchemy-level, but the toggle path is also
exercised against PostgreSQL when ``AMPY3_TEST_DATABASE_URL`` is configured
(the CI migration job; skipped locally with that reason otherwise).
PostgreSQL enforces the ``scheduled_playlist_syncs.user_id`` FK, so the PG
variant seeds the owning user row first.
"""

import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.app.api import schedules as schedules_api
from src.app.auth.dependencies import CurrentUser
from src.app.db import AsyncSessionLocal, Base
from src.app.models import ScheduledPlaylistSync, ScheduleTarget, UserSession
from src.app.schemas.schedules import BulkDeleteInput, BulkToggleActiveInput
from src.app.services import schedule_service


@pytest.fixture
async def prod_session():
    """Session factory mirroring the production ``expire_on_commit`` value."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=AsyncSessionLocal.kw["expire_on_commit"],
    )
    async with factory() as db:
        yield db
    await engine.dispose()


@pytest.fixture(autouse=True)
def _no_scheduler_or_broker(monkeypatch):
    """Keep scheduler reload and Valkey task revocation out of the probe."""

    async def _reload():
        return None

    async def _revoke(_sync_id):
        return None

    monkeypatch.setattr(schedule_service, "reload_scheduler", _reload)
    monkeypatch.setattr("src.app.services.sync_tasks.revoke_schedule_tasks", _revoke)


@pytest.fixture
def audit_summaries(monkeypatch):
    summaries: list[str] = []

    async def _log_event(*, summary="", **_kwargs):
        summaries.append(summary)

    monkeypatch.setattr(schedules_api, "log_event", _log_event)
    return summaries


async def _seed(db: AsyncSession, name: str) -> int:
    sync = ScheduledPlaylistSync(
        user_id="u",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name=name,
        schedule_interval="daily",
        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    db.add(sync)
    await db.flush()
    sync_id = sync.id
    db.add(ScheduleTarget(sync_id=sync_id, target_id="Plex"))
    await db.commit()
    return sync_id


def test_production_async_factory_expires_on_commit():
    """Pin the production setting this probe depends on."""
    assert AsyncSessionLocal.kw["expire_on_commit"] is True


async def test_bulk_toggle_endpoint_survives_expire_on_commit(prod_session, audit_summaries):
    first = await _seed(prod_session, "One")
    second = await _seed(prod_session, "Two")

    response = await schedules_api.bulk_toggle_active(
        BulkToggleActiveInput(ids=[first, second], is_active=False),
        db=prod_session,
        user=CurrentUser(plex_user_id="u"),
    )

    assert response.processed == 2
    assert len(audit_summaries) == 1
    assert "One" in audit_summaries[0]
    assert "Two" in audit_summaries[0]
    result = await prod_session.execute(
        select(ScheduledPlaylistSync.is_active).where(ScheduledPlaylistSync.id.in_([first, second]))
    )
    assert result.scalars().all() == [False, False]


async def test_bulk_delete_endpoint_survives_expire_on_commit(prod_session, audit_summaries):
    """Characterization (probed refutation): bulk delete audit dereference works.

    Deleted instances are detached at commit with loaded attributes retained,
    so ``target_playlist_name`` stays readable after commit in the same session.
    If the service return shape changes, this endpoint-level contract
    (processed count + audit summary + rows gone) should still hold.
    """
    first = await _seed(prod_session, "One")
    second = await _seed(prod_session, "Two")

    response = await schedules_api.bulk_delete(
        BulkDeleteInput(ids=[first, second]),
        db=prod_session,
        user=CurrentUser(plex_user_id="u"),
    )

    assert response.processed == 2
    assert len(audit_summaries) == 1
    assert "One" in audit_summaries[0]
    assert "Two" in audit_summaries[0]
    remaining = await schedule_service.fetch_schedules(prod_session, [first, second], user_id="u")
    assert remaining == []


def _pg_async_url() -> str | None:
    raw = os.environ.get("AMPY3_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not raw:
        return None
    url = raw.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


@pytest.mark.skipif(
    _pg_async_url() is None,
    reason=(
        "AMPY3_TEST_DATABASE_URL not set: PostgreSQL bulk-toggle variant "
        "runs in the CI migration job"
    ),
)
async def test_bulk_toggle_endpoint_survives_expire_on_commit_on_postgres(audit_summaries):
    engine = create_async_engine(_pg_async_url())
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=AsyncSessionLocal.kw["expire_on_commit"],
        )
        async with factory() as db:
            # PostgreSQL enforces the user FK the SQLite variant ignores.
            db.add(
                UserSession(
                    id="session-u",
                    plex_user_id="u",
                    username="u",
                    plex_token="",
                    expires_at=datetime(2099, 1, 1, tzinfo=UTC),
                )
            )
            await db.commit()
            first = await _seed(db, "One")
            second = await _seed(db, "Two")

            response = await schedules_api.bulk_toggle_active(
                BulkToggleActiveInput(ids=[first, second], is_active=False),
                db=db,
                user=CurrentUser(plex_user_id="u"),
            )

            assert response.processed == 2
            assert len(audit_summaries) == 1
            assert "One" in audit_summaries[0]
            assert "Two" in audit_summaries[0]
            result = await db.execute(
                select(ScheduledPlaylistSync.is_active).where(
                    ScheduledPlaylistSync.id.in_([first, second])
                )
            )
            assert sorted(result.scalars().all()) == [False, False]
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    finally:
        await engine.dispose()
