"""Phase-0 probe: bulk schedule actions under production session settings.

Production ``AsyncSessionLocal`` uses ``expire_on_commit=True``
(``src/app/db.py``), unlike the ``expire_on_commit=False`` factory in
``tests/test_schedule_service.py``. Under the production setting, the objects
returned by ``schedule_service.bulk_toggle_active`` are expired at commit, so
the audit-summary dereference in ``api/schedules.py`` (``s.target_playlist_name``)
performs implicit IO on an expired async object and raises ``MissingGreenlet``.

Observed on SQLite/aiosqlite (Task 2 probe, 2026-12-11)::

    sqlalchemy.exc.MissingGreenlet: greenlet_spawn has not been called;
    can't call await_only() here. Was IO attempted in an unexpected place?
    at src/app/api/schedules.py bulk_toggle_active audit line

The toggle test encodes the desired behaviour and is marked xfail for the
Task 6 bulk-expire fix (capture names before commit, as ``delete_schedule``
already does). The delete test is a green characterization: deleted objects
are detached at commit with their loaded attributes retained, so the bulk
delete audit dereference does *not* raise under the same settings (probed
2026-12-11; see task-2 report). Dialect limits: SQLite/aiosqlite in-memory;
object-expiry semantics are SQLAlchemy-level and dialect-independent, but a
PostgreSQL run is still advisable in CI (Task 6 harness).
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.app.api import schedules as schedules_api
from src.app.db import AsyncSessionLocal, Base
from src.app.models import ScheduledPlaylistSync, ScheduleTarget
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Task 6 (bulk expire bug): bulk_toggle_active returns expired objects; "
        "the api/schedules.py audit dereference raises MissingGreenlet under "
        "expire_on_commit=True. Unmark when names are captured before commit."
    ),
)
async def test_bulk_toggle_endpoint_survives_expire_on_commit(prod_session, audit_summaries):
    first = await _seed(prod_session, "One")
    second = await _seed(prod_session, "Two")

    response = await schedules_api.bulk_toggle_active(
        BulkToggleActiveInput(ids=[first, second], is_active=False),
        db=prod_session,
        user={"plex_user_id": "u"},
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
    If Task 6 changes the service return shape, this endpoint-level contract
    (processed count + audit summary + rows gone) should still hold.
    """
    first = await _seed(prod_session, "One")
    second = await _seed(prod_session, "Two")

    response = await schedules_api.bulk_delete(
        BulkDeleteInput(ids=[first, second]),
        db=prod_session,
        user={"plex_user_id": "u"},
    )

    assert response.processed == 2
    assert len(audit_summaries) == 1
    assert "One" in audit_summaries[0]
    assert "Two" in audit_summaries[0]
    remaining = await schedule_service.fetch_schedules(prod_session, [first, second], user_id="u")
    assert remaining == []
