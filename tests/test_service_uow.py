"""T61b: service-tier unit-of-work participation.

Converted multi-step flows (schedule_service create/update/delete/bulk,
services/audit.log_event_sync, services/scheduler._create_failed_run_sync)
run inside a join-or-open boundary: standalone they commit exactly once,
joined they flush only and an outer rollback discards their writes.

SQLite tests exercise the mechanics against real sessions (the repo's
established pattern, cf. test_pipeline_uow.py); the PostgreSQL-gated
variant at the bottom repeats the atomicity proof on a real PG when
AMPY3_TEST_DATABASE_URL is configured (CI migration job), and skips
locally otherwise. Tier-S flows are untouched — existing suites
(test_schedule_service, test_match_rules, test_secret_key_rotation,
test_security_phase2 trigger_sync checkpoints) pin that.
"""

import os
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.app.db import AsyncSessionLocal, Base, SessionLocal
from src.app.models import (
    AuditLog,
    ScheduledPlaylistSync,
    ScheduleTarget,
    SyncRun,
    UserSession,
)
from src.app.services import schedule_service
from src.app.services.audit import log_event_sync
from src.app.services.scheduler import _create_failed_run_sync
from src.app.services.uow import (
    ServiceUOWError,
    active_service_session,
    service_uow,
)
from src.app.worker.session import pipeline_uow

_CREATE_KW = {
    "user_id": "u",
    "source": "youtube_music",
    "source_url": "https://music.youtube.com/playlist?list=PL1",
    "schedule_interval": "daily",
}


@pytest.fixture
async def uow_factory():
    """Async factory mirroring production expire_on_commit=True.

    StaticPool keeps one aiosqlite connection so fresh sessions see
    committed rows; expire_on_commit=True proves the converted flows
    capture ids before commit and refetch after it.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=True)
    yield factory
    await engine.dispose()


@pytest.fixture
def scheduler_spies(monkeypatch):
    """Count post-commit external effects (scheduler reload/trigger, revoke)."""
    calls = {"reload": 0, "trigger": 0, "revoke": []}

    async def _reload():
        calls["reload"] += 1

    async def _trigger(sync):  # noqa: ANN001
        calls["trigger"] += 1
        return SimpleNamespace(id=f"task-{sync.id}")

    async def _revoke(sync_id):  # noqa: ANN001
        calls["revoke"].append(sync_id)

    monkeypatch.setattr(
        "src.app.services.scheduler.SchedulerService.reload_schedules",
        staticmethod(_reload),
    )
    monkeypatch.setattr(
        "src.app.services.scheduler.SchedulerService.trigger_sync_now",
        staticmethod(_trigger),
    )
    monkeypatch.setattr("src.app.services.sync_tasks.revoke_schedule_tasks", _revoke)
    return calls


async def _seed(factory, name="Mix", *, user_id="u", target="Plex") -> int:  # noqa: ANN001, ANN202
    async with factory() as db:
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
        sync_id = sync.id
        db.add(ScheduleTarget(sync_id=sync_id, target_id=target))
        await db.commit()
        return sync_id


async def _snapshot(factory):  # noqa: ANN001, ANN202
    """All schedule/target rows as seen by a fresh session."""
    async with factory() as db:
        syncs = (
            await db.execute(
                select(
                    ScheduledPlaylistSync.target_playlist_name,
                    ScheduledPlaylistSync.schedule_interval,
                    ScheduledPlaylistSync.is_active,
                ).order_by(ScheduledPlaylistSync.id)
            )
        ).all()
        targets = (
            await db.execute(
                select(ScheduleTarget.sync_id, ScheduleTarget.target_id).order_by(
                    ScheduleTarget.sync_id, ScheduleTarget.target_id
                )
            )
        ).all()
        return syncs, targets


# ─── schedule_service: standalone boundary ────────────────────────


async def test_create_schedule_commits_sync_and_targets(uow_factory, scheduler_spies):
    async with uow_factory() as db:
        sync = await schedule_service.create_schedule(
            db,
            **_CREATE_KW,
            target_playlist_name="Mix",
            target_ids=["Plex", "Jellyfin"],
        )
    assert sync.id is not None
    assert sorted(sync.target_ids) == ["Jellyfin", "Plex"]
    syncs, targets = await _snapshot(uow_factory)
    assert [row[0] for row in syncs] == ["Mix"]
    assert sorted(t for _, t in targets) == ["Jellyfin", "Plex"]
    # Post-commit effects ran exactly once, after the durable boundary.
    assert scheduler_spies["reload"] == 1
    assert scheduler_spies["trigger"] == 1


async def test_create_schedule_mid_flow_failure_rolls_back_all_aggregates(
    uow_factory, scheduler_spies
):
    # Duplicate target rows trip uq_schedule_target at the flush after the
    # schedule row itself was already flushed: nothing may survive.
    async with uow_factory() as db:
        with pytest.raises(IntegrityError):
            await schedule_service.create_schedule(
                db,
                **_CREATE_KW,
                target_playlist_name="Dup",
                target_ids=["Plex", "Plex"],
            )
    assert await _snapshot(uow_factory) == ([], [])
    assert scheduler_spies == {"reload": 0, "trigger": 0, "revoke": []}


async def test_update_schedule_mid_flow_failure_restores_children(
    uow_factory, scheduler_spies, monkeypatch
):
    sync_id = await _seed(uow_factory)
    real_replace = schedule_service.replace_schedule_targets

    async def _replace_then_boom(db, sid, target_ids):  # noqa: ANN001, ANN202
        await real_replace(db, sid, target_ids)
        raise RuntimeError("injected mid-flow failure")

    monkeypatch.setattr(schedule_service, "replace_schedule_targets", _replace_then_boom)
    async with uow_factory() as db:
        with pytest.raises(RuntimeError, match="injected mid-flow"):
            await schedule_service.update_schedule(
                db,
                sync_id=sync_id,
                user_id="u",
                target_ids=["Jellyfin"],
                target_playlist_name="Renamed",
            )
    syncs, targets = await _snapshot(uow_factory)
    # Original row and original child target both intact: zero partial writes.
    assert syncs == [("Mix", "daily", True)]
    assert targets == [(sync_id, "Plex")]
    assert scheduler_spies["reload"] == 0


async def test_bulk_toggle_injected_failure_rolls_back_every_schedule(
    uow_factory, scheduler_spies, monkeypatch
):
    first = await _seed(uow_factory, name="One")
    second = await _seed(uow_factory, name="Two")
    real_flush = AsyncSession.flush
    flush_calls = 0

    async def _flaky_flush(self, *args, **kwargs):  # noqa: ANN001, ANN202
        nonlocal flush_calls
        flush_calls += 1
        if flush_calls == 1:
            raise RuntimeError("injected flush boom")
        return await real_flush(self, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "flush", _flaky_flush)
    async with uow_factory() as db:
        with pytest.raises(RuntimeError, match="injected flush boom"):
            await schedule_service.bulk_toggle_active(
                db, user_id="u", sync_ids=[first, second], is_active=False
            )
    syncs, _targets = await _snapshot(uow_factory)
    assert [row[2] for row in syncs] == [True, True]
    assert scheduler_spies["reload"] == 0


async def test_delete_schedule_standalone_revokes_after_commit(uow_factory, scheduler_spies):
    sync_id = await _seed(uow_factory, name="ToDelete")
    async with uow_factory() as db:
        name = await schedule_service.delete_schedule(db, sync_id=sync_id, user_id="u")
    assert name == "ToDelete"
    assert await _snapshot(uow_factory) == ([], [])
    assert scheduler_spies["revoke"] == [sync_id]
    assert scheduler_spies["reload"] == 1


# ─── schedule_service: joined UoW ─────────────────────────────────


async def test_create_schedule_joined_outer_rollback_discards_writes(uow_factory, scheduler_spies):
    async with uow_factory() as db:
        with pytest.raises(RuntimeError, match="outer boom"):
            async with service_uow(db):
                # Flush-first sentinel: begins the outer transaction with a
                # write before the joined savepoint, working around the
                # SQLite outermost-savepoint RELEASE quirk documented in
                # services/uow.py (PostgreSQL needs no such care).
                db.add(
                    ScheduledPlaylistSync(
                        user_id="u",
                        source="youtube_music",
                        source_url="https://music.youtube.com/playlist?list=PL9",
                        target_playlist_name="Sentinel",
                        schedule_interval="daily",
                        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
                await db.flush()
                await schedule_service.create_schedule(
                    db, **_CREATE_KW, target_playlist_name="Joined", target_ids=["Plex"]
                )
                raise RuntimeError("outer boom")
    assert await _snapshot(uow_factory) == ([], [])
    # Joined call must not fire post-commit effects it did not commit.
    assert scheduler_spies == {"reload": 0, "trigger": 0, "revoke": []}


async def test_create_schedule_joined_outer_success_commits_all(uow_factory, scheduler_spies):
    async with uow_factory() as db, service_uow(db):
        await schedule_service.create_schedule(
            db, **_CREATE_KW, target_playlist_name="Kept", target_ids=["Plex"]
        )
    syncs, targets = await _snapshot(uow_factory)
    assert [row[0] for row in syncs] == ["Kept"]
    assert [t for _, t in targets] == ["Plex"]


async def test_nested_savepoint_rolls_back_only_failed_inner_create(uow_factory, scheduler_spies):
    async with uow_factory() as db, service_uow(db):
        await schedule_service.create_schedule(
            db, **_CREATE_KW, target_playlist_name="A", target_ids=["Plex"]
        )
        with pytest.raises(IntegrityError):
            await schedule_service.create_schedule(
                db, **_CREATE_KW, target_playlist_name="B", target_ids=["Plex", "Plex"]
            )
        await schedule_service.create_schedule(
            db, **_CREATE_KW, target_playlist_name="C", target_ids=["Jellyfin"]
        )
    syncs, targets = await _snapshot(uow_factory)
    assert [row[0] for row in syncs] == ["A", "C"]
    assert sorted(t for _, t in targets) == ["Jellyfin", "Plex"]


async def test_bulk_delete_joined_outer_rollback_keeps_rows_and_skips_revoke(
    uow_factory, scheduler_spies
):
    first = await _seed(uow_factory, name="One")
    await _seed(uow_factory, name="Two")
    async with uow_factory() as db:
        with pytest.raises(RuntimeError, match="outer boom"):
            async with service_uow(db):
                # Flush-first sentinel (see the create-join test above):
                # begins the outer transaction before the joined
                # savepoint on SQLite.
                db.add(
                    ScheduledPlaylistSync(
                        user_id="u",
                        source="youtube_music",
                        source_url="https://music.youtube.com/playlist?list=PL9",
                        target_playlist_name="Sentinel",
                        schedule_interval="daily",
                        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
                await db.flush()
                await schedule_service.bulk_delete(db, user_id="u", sync_ids=[first])
                raise RuntimeError("outer boom")
    syncs, _targets = await _snapshot(uow_factory)
    assert [row[0] for row in syncs] == ["One", "Two"]
    assert scheduler_spies["revoke"] == []
    assert scheduler_spies["reload"] == 0


# ─── misuse tripwires ─────────────────────────────────────────────


async def test_flush_only_helpers_outside_uow_raise_loudly():
    with pytest.raises(ServiceUOWError, match="outside an active service unit of work"):
        active_service_session()
    with pytest.raises(ServiceUOWError, match="outside an active service unit of work"):
        await schedule_service._create_schedule_flush(
            **_CREATE_KW, target_playlist_name="X", target_ids=["Plex"]
        )
    with pytest.raises(ServiceUOWError, match="outside an active service unit of work"):
        await schedule_service._bulk_toggle_flush(user_id="u", sync_ids=[1], is_active=False)


async def test_service_uow_owned_session_commits_and_rolls_back(uow_factory, monkeypatch):
    # No injected session: the boundary opens (and closes) its own session
    # from the module-global factory, resolved at entry.
    monkeypatch.setattr("src.app.services.uow.AsyncSessionLocal", uow_factory)
    async with service_uow() as db:
        db.add(
            ScheduledPlaylistSync(
                user_id="u",
                source="youtube_music",
                source_url="https://music.youtube.com/playlist?list=PL9",
                target_playlist_name="Owned",
                schedule_interval="daily",
                next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await db.flush()
    with pytest.raises(RuntimeError, match="owned boom"):
        async with service_uow() as db:
            db.add(
                ScheduledPlaylistSync(
                    user_id="u",
                    source="youtube_music",
                    source_url="https://music.youtube.com/playlist?list=PLA",
                    target_playlist_name="OwnedRolledBack",
                    schedule_interval="daily",
                    next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
            await db.flush()
            raise RuntimeError("owned boom")
    syncs, _targets = await _snapshot(uow_factory)
    assert [row[0] for row in syncs] == ["Owned"]


async def test_service_uow_rejects_a_different_nested_session(uow_factory):
    async with uow_factory() as first, uow_factory() as second, service_uow(first):
        with pytest.raises(ServiceUOWError, match="different from the one bound"):
            async with service_uow(second):
                pass  # pragma: no cover - entry itself raises


def test_global_expire_on_commit_default_untouched():
    # Task 13 audit disposition kept (T61b req 4): both production
    # factories stay expire_on_commit=True; converted flows capture ids
    # before commit and refetch after instead of flipping the default.
    assert AsyncSessionLocal.kw.get("expire_on_commit") is True
    assert SessionLocal.kw.get("expire_on_commit") is True


# ─── sync tier: audit + failed-run helpers inside pipeline_uow ────


def _audit_count(factory) -> int:  # noqa: ANN001, ANN202
    with factory() as db:
        return db.execute(select(func.count()).select_from(AuditLog)).scalar_one()


def _failed_run_targets(factory, execution_id: str) -> list[str]:  # noqa: ANN001, ANN202
    with factory() as db:
        rows = (
            db.execute(
                select(SyncRun.target_id)
                .where(SyncRun.execution_id == execution_id)
                .order_by(SyncRun.target_id)
            )
            .scalars()
            .all()
        )
        return list(rows)


class TestSyncServiceUOWParticipation:
    def test_log_event_sync_joined_outer_rollback_discards_audit(
        self, sync_db_factory, monkeypatch
    ):
        # Standalone log_event_sync resolves worker.session.SessionLocal.
        monkeypatch.setattr("src.app.worker.session.SessionLocal", sync_db_factory)
        with (
            pytest.raises(RuntimeError, match="outer boom"),
            pipeline_uow(sync_db_factory) as db,
        ):
            db.add(
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="running",
                    matched_count=0,
                    failed_count=0,
                    execution_id="exec-audit-rollback",
                )
            )
            db.flush()
            log_event_sync(
                event_type="track.matched",
                resource_type="track",
                resource_id="item-1",
                summary="matched",
                actor_user_id="u1",
            )
            raise RuntimeError("outer boom")
        # Inner success + outer failure: neither the run row nor the
        # joined audit row may survive.
        assert _failed_run_targets(sync_db_factory, "exec-audit-rollback") == []
        assert _audit_count(sync_db_factory) == 0

    def test_log_event_sync_joined_commits_with_outer_success(self, sync_db_factory, monkeypatch):
        monkeypatch.setattr("src.app.worker.session.SessionLocal", sync_db_factory)
        with pipeline_uow(sync_db_factory):
            log_event_sync(
                event_type="track.matched",
                resource_type="track",
                resource_id="item-2",
                summary="matched",
                actor_user_id="u1",
            )
        assert _audit_count(sync_db_factory) == 1

    def test_log_event_sync_standalone_opens_its_own_boundary(self, sync_db_factory, monkeypatch):
        monkeypatch.setattr("src.app.worker.session.SessionLocal", sync_db_factory)
        log_event_sync(
            event_type="sync.completed",
            resource_type="playlist",
            resource_id="9",
            summary="done",
            actor_user_id="u1",
        )
        assert _audit_count(sync_db_factory) == 1

    def test_create_failed_run_sync_commits_all_targets(self, sync_db_factory):
        _create_failed_run_sync(
            1,
            ["Plex", "Jellyfin"],
            "exec-failed-ok",
            "dispatch boom",
            session_factory=sync_db_factory,
        )
        assert _failed_run_targets(sync_db_factory, "exec-failed-ok") == ["Jellyfin", "Plex"]

    def test_create_failed_run_sync_failure_rolls_back_all_targets(self, sync_db_factory):
        # Second target is None: NOT NULL violation at flush, after the
        # first target row was already added — zero rows may survive.
        with pytest.raises(IntegrityError):
            _create_failed_run_sync(
                1,
                ["Plex", None],
                "exec-failed-boom",
                "dispatch boom",  # type: ignore[list-item]
                session_factory=sync_db_factory,
            )
        assert _failed_run_targets(sync_db_factory, "exec-failed-boom") == []

    def test_create_failed_run_sync_joined_outer_rollback_discards(self, sync_db_factory):
        # The outer block flushes its own run row first (the real pipeline
        # always has: _ensure_sync_run writes before phases run). That
        # matters on SQLite's pysqlite driver, where RELEASE of an
        # outermost savepoint commits if no transaction was begun yet;
        # on PostgreSQL savepoint release never commits the outer
        # transaction, so this is a test-dialect quirk, not prod semantics.
        with (
            pytest.raises(RuntimeError, match="outer boom"),
            pipeline_uow(sync_db_factory) as db,
        ):
            db.add(
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="running",
                    matched_count=0,
                    failed_count=0,
                    execution_id="exec-failed-outer",
                )
            )
            db.flush()
            _create_failed_run_sync(
                1,
                ["Plex"],
                "exec-failed-joined",
                "dispatch boom",
                session_factory=sync_db_factory,
            )
            raise RuntimeError("outer boom")
        assert _failed_run_targets(sync_db_factory, "exec-failed-joined") == []
        assert _failed_run_targets(sync_db_factory, "exec-failed-outer") == []


# ─── PostgreSQL-gated atomicity proof ─────────────────────────────


def _pg_async_url() -> str | None:
    raw = os.environ.get("AMPY3_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not raw:
        return None
    url = raw.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


@pytest.mark.skipif(
    _pg_async_url() is None,
    reason=(
        "AMPY3_TEST_DATABASE_URL not set: PostgreSQL service-UoW variant "
        "runs in the CI migration job"
    ),
)
async def test_service_uow_atomicity_on_postgres(scheduler_spies):
    engine = create_async_engine(_pg_async_url())
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=True)
        async with factory() as db:
            db.add(
                UserSession(
                    id="session-uow-pg",
                    plex_user_id="u",
                    username="u",
                    plex_token="",
                    expires_at=datetime(2099, 1, 1, tzinfo=UTC),
                )
            )
            await db.commit()
            await schedule_service.create_schedule(
                db, **_CREATE_KW, target_playlist_name="PgKept", target_ids=["Plex"]
            )
            with pytest.raises(IntegrityError):
                await schedule_service.create_schedule(
                    db,
                    **_CREATE_KW,
                    target_playlist_name="PgDup",
                    target_ids=["Plex", "Plex"],
                )
            with pytest.raises(RuntimeError, match="outer boom"):
                async with service_uow(db):
                    await schedule_service.create_schedule(
                        db,
                        **_CREATE_KW,
                        target_playlist_name="PgJoined",
                        target_ids=["Jellyfin"],
                    )
                    raise RuntimeError("outer boom")
        names, targets = await _snapshot(factory)
        assert [row[0] for row in names] == ["PgKept"]
        assert [t for _, t in targets] == ["Plex"]
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    finally:
        await engine.dispose()
