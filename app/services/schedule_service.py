"""Data access, validation and actions for scheduled syncs.

Every route that needs a user-scoped schedule row, a bulk lookup, interval or
target validation, the next-run time, or the API representation goes through
this module. Routers receive an injected :class:`AsyncSession` and pass it in;
they never build queries themselves.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants import INTERVAL_DELTAS, SOURCE_YOUTUBE_MUSIC
from app.core.errors import AppError, BadRequestError, ConflictError, NotFoundError
from app.core.sources.ytmusic import YouTubeMusicSource
from app.models import (
    PlaylistSourceEnum,
    ScheduledPlaylistSync,
    ScheduleIntervalEnum,
    ScheduleTarget,
    SyncRun,
)
from app.services import list_sync_targets
from app.services.uow import (
    active_service_session,
    has_active_service_uow,
    register_after_service_commit,
    service_uow,
)

logger = logging.getLogger(__name__)


class SchedulerReloadError(AppError):
    """The row was saved but APScheduler could not be reloaded."""

    status_code = 500
    default_message = "Schedule saved but the scheduler reload failed"


# ─── Validation ─────────────────────────────────────────────────


def validate_source(source: str, source_url: str) -> None:
    """Reject an unknown playlist source or a malformed source URL."""
    valid_sources = [e.value for e in PlaylistSourceEnum]
    if source not in valid_sources:
        raise BadRequestError(f"Invalid source. Must be one of: {valid_sources}")
    if source == SOURCE_YOUTUBE_MUSIC and not YouTubeMusicSource.is_valid_url(source_url):
        raise BadRequestError(
            "Invalid YouTube Music source URL. Must be a valid "
            "https://music.youtube.com/playlist?list=... URL."
        )


def validate_interval(interval: str) -> None:
    """Reject an interval that is not a member of ``ScheduleIntervalEnum``."""
    valid_intervals = [e.value for e in ScheduleIntervalEnum]
    if interval not in valid_intervals:
        raise BadRequestError(f"Invalid schedule_interval. Must be one of: {valid_intervals}")


async def validate_target_ids(target_ids: list[str]) -> None:
    """Reject any target id that is not a currently configured sync target."""
    valid_targets = {t["id"] for t in await list_sync_targets()}
    for target_id in target_ids:
        if target_id not in valid_targets:
            raise BadRequestError(
                f"Invalid target_id '{target_id}'. Must be one of: {sorted(valid_targets)}"
            )


def calculate_next_sync(interval: str, *, now: datetime | None = None) -> datetime:
    """Return the next run time for *interval*.

    Raises ValueError if interval is not a known schedule interval.
    """
    delta = INTERVAL_DELTAS.get(interval)
    if delta is None:
        valid = ", ".join(sorted(INTERVAL_DELTAS.keys()))
        raise ValueError(f"Unknown schedule interval: '{interval}'. Valid intervals: {valid}")
    return (now or datetime.now(UTC)) + delta


# ─── Queries ────────────────────────────────────────────────────


def _schedule_query(
    *,
    user_id: str | None = None,
    with_targets: bool = True,
    with_runs: bool = True,
) -> Select[ScheduledPlaylistSync]:
    """Build a schedule select, optionally scoped to a user and eager-loaded."""
    query = select(ScheduledPlaylistSync).execution_options(populate_existing=True)
    if user_id is not None:
        query = query.where(ScheduledPlaylistSync.user_id == user_id)
    if with_targets:
        query = query.options(selectinload(ScheduledPlaylistSync.schedule_targets))
    if with_runs:
        query = query.options(selectinload(ScheduledPlaylistSync.runs))
    return query


async def fetch_schedule(
    db: AsyncSession,
    sync_id: int,
    *,
    user_id: str | None = None,
    with_targets: bool = True,
    with_runs: bool = True,
) -> ScheduledPlaylistSync:
    """Load one schedule or raise 404 (scoped to *user_id* when given)."""
    result = await db.execute(
        _schedule_query(
            user_id=user_id,
            with_targets=with_targets,
            with_runs=with_runs,
        ).where(ScheduledPlaylistSync.id == sync_id)
    )
    sync: ScheduledPlaylistSync | None = result.scalar_one_or_none()
    if sync is None:
        raise NotFoundError(f"Scheduled sync with ID {sync_id} not found")
    return sync


async def fetch_schedules(
    db: AsyncSession,
    sync_ids: list[int],
    *,
    user_id: str,
) -> list[ScheduledPlaylistSync]:
    """Load every schedule among *sync_ids* owned by *user_id*."""
    result = await db.execute(
        _schedule_query(user_id=user_id).where(ScheduledPlaylistSync.id.in_(sync_ids))
    )
    return list(result.scalars().all())


async def list_schedules(
    db: AsyncSession,
    *,
    user_id: str,
    active_only: bool = False,
) -> list[ScheduledPlaylistSync]:
    """List a user's schedules, newest first, optionally active-only.

    The "is a run in flight" flag is resolved with a SQL EXISTS instead
    of eager-loading every run row for every schedule just to test
    ``status == "running"`` in Python; the flag rides on each returned
    instance as ``_running_exists`` for :func:`schedule_to_out`.
    """
    has_running = exists(
        select(1).where(
            SyncRun.sync_id == ScheduledPlaylistSync.id,
            SyncRun.status == "running",
        )
    ).label("has_running_run")
    query = _schedule_query(user_id=user_id, with_runs=False).add_columns(has_running)
    if active_only:
        query = query.where(ScheduledPlaylistSync.is_active)
    query = query.order_by(ScheduledPlaylistSync.created_at.desc())
    result = await db.execute(query)
    schedules: list[ScheduledPlaylistSync] = []
    for sync, running_flag in result.all():
        sync._running_exists = bool(running_flag)  # noqa: SLF001 - transient read flag
        schedules.append(sync)
    return schedules


async def list_schedules_by_ids(
    db: AsyncSession, *, user_id: str, sync_ids: list[int]
) -> list[ScheduledPlaylistSync]:
    """Load the owner's schedules among *sync_ids* in the same wire shape.

    Used by realtime delta delivery so every upsert is a fresh, full
    representation (with the same SQL EXISTS running flag as
    :func:`list_schedules`).
    """
    if not sync_ids:
        return []
    has_running = exists(
        select(1).where(
            SyncRun.sync_id == ScheduledPlaylistSync.id,
            SyncRun.status == "running",
        )
    ).label("has_running_run")
    query = (
        _schedule_query(user_id=user_id, with_runs=False)
        .add_columns(has_running)
        .where(ScheduledPlaylistSync.id.in_(sync_ids))
        .order_by(ScheduledPlaylistSync.created_at.desc())
    )
    result = await db.execute(query)
    schedules: list[ScheduledPlaylistSync] = []
    for sync, running_flag in result.all():
        sync._running_exists = bool(running_flag)  # noqa: SLF001 - transient read flag
        schedules.append(sync)
    return schedules


async def _notify_dashboard_change(
    db: AsyncSession,
    user_id: str,
    *,
    schedule_ids: list[int] | None = None,
    deleted_ids: list[int] | None = None,
) -> None:
    """Best-effort local dashboard delta after a committed mutation."""
    from app.services.dashboard_realtime import notify_dashboard_change

    await notify_dashboard_change(
        user_id,
        schedule_ids=schedule_ids or [],
        deleted_ids=deleted_ids or [],
        db=db,
    )


async def _notify_dashboard_change_after_commit(
    db: AsyncSession,
    user_id: str,
    *,
    schedule_ids: list[int] | None = None,
    deleted_ids: list[int] | None = None,
) -> None:
    """Notify now, or defer until the outermost service UoW commits."""
    ids = list(schedule_ids or [])
    deleted = list(deleted_ids or [])
    if has_active_service_uow():

        async def _callback() -> None:
            await _notify_dashboard_change(db, user_id, schedule_ids=ids, deleted_ids=deleted)

        register_after_service_commit(_callback)
        return
    await _notify_dashboard_change(db, user_id, schedule_ids=ids, deleted_ids=deleted)


async def replace_schedule_targets(db: AsyncSession, sync_id: int, target_ids: list[str]) -> None:
    """Sync a schedule's target rows to exactly ``target_ids``.

    Only deselected targets are deleted and only new ones inserted, so a target
    that stays selected is never deleted and re-inserted in the same flush.
    SQLAlchemy flushes INSERTs before DELETEs, so that pattern would trip the
    ``uq_schedule_target`` unique constraint on the re-inserted row.
    """
    result = await db.execute(select(ScheduleTarget).where(ScheduleTarget.sync_id == sync_id))
    existing = {st.target_id: st for st in result.scalars().all()}
    desired = set(target_ids)

    for target_id, row in existing.items():
        if target_id not in desired:
            await db.delete(row)
    for target_id in desired:
        if target_id not in existing:
            db.add(ScheduleTarget(sync_id=sync_id, target_id=target_id))


# ─── Actions ────────────────────────────────────────────────────


async def reload_scheduler() -> None:
    """Reload APScheduler jobs, surfacing a failure the caller can report."""
    from app.services.scheduler import SchedulerService

    try:
        await SchedulerService.reload_schedules()
    except Exception as e:
        logger.exception("Failed to reload APScheduler after schedule change")
        raise SchedulerReloadError(
            "Schedule saved but scheduler reload failed — in-memory jobs may be stale"
        ) from e


async def _create_schedule_flush(
    *,
    user_id: str,
    source: str,
    source_url: str,
    target_playlist_name: str,
    schedule_interval: str,
    target_ids: list[str],
) -> int:
    """Flush-only create: the schedule row plus its target rows.

    Multi-step write (ScheduledPlaylistSync + ScheduleTarget rows) with no
    commit of its own: the enclosing service_uow owns the boundary.
    Calling this directly outside one raises via active_service_session
    (the T61b tripwire) instead of writing through an unowned session.
    Returns the new schedule id captured before any commit
    (expire_on_commit would expire the row).
    """
    db = active_service_session()
    validate_source(source, source_url)
    validate_interval(schedule_interval)
    await validate_target_ids(target_ids)

    db_sync = ScheduledPlaylistSync(
        user_id=user_id,
        source=source,
        source_url=source_url,
        target_playlist_name=target_playlist_name,
        schedule_interval=schedule_interval,
        next_sync_at=calculate_next_sync(schedule_interval),
    )
    db.add(db_sync)
    await db.flush()
    sync_id = db_sync.id

    for target_id in target_ids:
        db.add(ScheduleTarget(sync_id=sync_id, target_id=target_id))
    await db.flush()
    return sync_id


async def create_schedule(
    db: AsyncSession,
    *,
    user_id: str,
    source: str,
    source_url: str,
    target_playlist_name: str,
    schedule_interval: str,
    target_ids: list[str],
) -> ScheduledPlaylistSync:
    """Validate and persist a new scheduled sync, then arm the scheduler.

    T61b: the DB write runs inside service_uow — standalone it commits
    exactly once at the boundary; joined into an outer UoW it flushes only
    and the outer owner commits (and arms external effects). Scheduler
    reload/trigger are post-commit effects: they read the schedule through
    fresh sessions, so they must run only after the durable boundary
    commit, and only when this call owned that boundary.
    """
    joined = has_active_service_uow()
    async with service_uow(db) as uow_db:
        sync_id = await _create_schedule_flush(
            user_id=user_id,
            source=source,
            source_url=source_url,
            target_playlist_name=target_playlist_name,
            schedule_interval=schedule_interval,
            target_ids=target_ids,
        )

    sync = await fetch_schedule(uow_db, sync_id)
    if joined:
        await _notify_dashboard_change_after_commit(uow_db, user_id, schedule_ids=[sync_id])
        return sync

    from app.services.scheduler import SchedulerService

    try:
        await SchedulerService.reload_schedules()
        await SchedulerService.trigger_sync_now(sync)
    except AppError:
        raise
    except Exception as e:
        logger.exception("Failed to reload/trigger scheduler after creating schedule %s", sync_id)
        raise SchedulerReloadError(
            "Schedule created but failed to reload the scheduler — refresh and retry"
        ) from e

    await _notify_dashboard_change_after_commit(uow_db, user_id, schedule_ids=[sync_id])
    return sync


async def _update_schedule_flush(
    *,
    sync_id: int,
    user_id: str,
    target_ids: list[str] | None = None,
    target_playlist_name: str | None = None,
    schedule_interval: str | None = None,
    is_active: bool | None = None,
) -> int:
    """Flush-only update: schedule fields plus target replacement.

    Multi-step write (the schedule row and its ScheduleTarget children)
    with no commit of its own: the enclosing service_uow owns the
    boundary. Outside one, active_service_session raises (tripwire).
    """
    db = active_service_session()
    sync = await fetch_schedule(db, sync_id, user_id=user_id, with_runs=False)

    if schedule_interval is not None:
        validate_interval(schedule_interval)

    if target_ids is not None:
        await validate_target_ids(target_ids)
        await replace_schedule_targets(db, sync_id, target_ids)

    if target_playlist_name is not None:
        sync.target_playlist_name = target_playlist_name
    if schedule_interval is not None:
        sync.schedule_interval = schedule_interval
        sync.next_sync_at = calculate_next_sync(schedule_interval)
    if is_active is not None:
        sync.is_active = is_active

    await db.flush()
    return sync_id


async def update_schedule(
    db: AsyncSession,
    *,
    sync_id: int,
    user_id: str,
    target_ids: list[str] | None = None,
    target_playlist_name: str | None = None,
    schedule_interval: str | None = None,
    is_active: bool | None = None,
) -> ScheduledPlaylistSync:
    """Apply an update to a user's schedule and reload the scheduler.

    T61b: DB writes run inside service_uow (commit once standalone,
    flush-only when joined); the scheduler reload is a post-commit
    effect and runs only when this call owned the boundary.
    """
    joined = has_active_service_uow()
    async with service_uow(db) as uow_db:
        await _update_schedule_flush(
            sync_id=sync_id,
            user_id=user_id,
            target_ids=target_ids,
            target_playlist_name=target_playlist_name,
            schedule_interval=schedule_interval,
            is_active=is_active,
        )

    updated = await fetch_schedule(uow_db, sync_id)
    if joined:
        await _notify_dashboard_change_after_commit(uow_db, user_id, schedule_ids=[sync_id])
        return updated
    await reload_scheduler()
    await _notify_dashboard_change_after_commit(uow_db, user_id, schedule_ids=[sync_id])
    return updated


async def _delete_schedule_flush(*, sync_id: int, user_id: str) -> str:
    """Flush-only delete of one schedule row; returns its playlist name.

    No commit and no task revocation of its own: the enclosing
    service_uow owns the boundary, and the public entry revokes queued
    tasks only after that boundary has durably committed. Outside a
    boundary, active_service_session raises (tripwire).
    """
    db = active_service_session()
    sync = await fetch_schedule(db, sync_id, user_id=user_id, with_targets=False, with_runs=False)
    playlist_name = sync.target_playlist_name
    await db.delete(sync)
    await db.flush()
    return playlist_name


async def delete_schedule(db: AsyncSession, *, sync_id: int, user_id: str) -> str:
    """Delete a user's schedule and revoke its queued tasks.

    Returns the playlist name so the caller can write an audit entry.

    T61b ordering change: the delete now commits at the service_uow
    boundary before tasks are revoked. Previously revocation ran first,
    so a failed delete commit left a live schedule whose tasks had
    already been revoked; revocation is best-effort and never raises, so
    running it after the durable delete cannot lose a needed revoke —
    a still-running worker for the deleted id drops itself as missing.
    When joined into an outer UoW, revocation and reload are skipped:
    the outer boundary owner runs post-commit effects.
    """
    joined = has_active_service_uow()
    async with service_uow(db) as uow_db:
        playlist_name = await _delete_schedule_flush(sync_id=sync_id, user_id=user_id)

    if joined:
        await _notify_dashboard_change_after_commit(uow_db, user_id, deleted_ids=[sync_id])
        return playlist_name

    from app.services.sync_tasks import revoke_schedule_tasks

    await revoke_schedule_tasks(sync_id)
    await reload_scheduler()
    await _notify_dashboard_change_after_commit(uow_db, user_id, deleted_ids=[sync_id])
    return playlist_name


async def bulk_sync_now(
    db: AsyncSession, *, user_id: str, sync_ids: list[int]
) -> tuple[list[str], list[int], list[ScheduledPlaylistSync]]:
    """Trigger a sync for every owned schedule; already-running ones are skipped.

    Returns ``(task_ids, skipped_ids, schedules)``.
    """
    from app.services.scheduler import SchedulerService

    syncs = await fetch_schedules(db, sync_ids, user_id=user_id)
    if not syncs:
        raise NotFoundError("No matching schedules found for the provided IDs")

    task_ids: list[str] = []
    skipped_ids: list[int] = []
    for sync in syncs:
        dispatch = await SchedulerService.trigger_sync_now(sync)
        if dispatch is None:
            skipped_ids.append(sync.id)
            continue
        task_ids.append(dispatch.id)
    if task_ids:
        await _notify_dashboard_change_after_commit(
            db, user_id, schedule_ids=[sync.id for sync in syncs]
        )
    return task_ids, skipped_ids, syncs


async def _bulk_toggle_flush(*, user_id: str, sync_ids: list[int], is_active: bool) -> list[int]:
    """Flush-only bulk toggle across several schedule roots.

    No commit of its own: the enclosing service_uow owns the boundary, so
    a failure mid-loop (or a later outer rollback) leaves every schedule
    untouched. Outside a boundary, active_service_session raises.
    """
    db = active_service_session()
    syncs = await fetch_schedules(db, sync_ids, user_id=user_id)
    if not syncs:
        raise NotFoundError("No matching schedules found for the provided IDs")

    # Capture IDs before any commit: the production session factory expires
    # instances on commit, so reading sync.id afterwards would need IO
    # on an expired async object (MissingGreenlet).
    captured_ids = [sync.id for sync in syncs]
    for sync in syncs:
        sync.is_active = is_active
    await db.flush()
    return captured_ids


async def bulk_toggle_active(
    db: AsyncSession, *, user_id: str, sync_ids: list[int], is_active: bool
) -> list[ScheduledPlaylistSync]:
    """Pause or resume several schedules; returns the affected rows.

    T61b: the writes run inside service_uow (commit once standalone,
    flush-only when joined); the scheduler reload is a post-commit
    effect and runs only when this call owned the boundary.
    """
    joined = has_active_service_uow()
    async with service_uow(db) as uow_db:
        captured_ids = await _bulk_toggle_flush(
            user_id=user_id, sync_ids=sync_ids, is_active=is_active
        )

    if joined:
        await _notify_dashboard_change_after_commit(uow_db, user_id, schedule_ids=captured_ids)
        return await fetch_schedules(uow_db, captured_ids, user_id=user_id)

    await reload_scheduler()
    # Refetch after the boundary (the create/update paths do the same) so
    # callers receive live objects whose attributes — e.g. the playlist
    # names the router writes to the audit log — are safe to read.
    updated = await fetch_schedules(uow_db, captured_ids, user_id=user_id)
    await _notify_dashboard_change_after_commit(uow_db, user_id, schedule_ids=captured_ids)
    return updated


async def _bulk_delete_flush(
    *, user_id: str, sync_ids: list[int]
) -> tuple[list[int], list[ScheduledPlaylistSync]]:
    """Flush-only bulk delete across several schedule roots.

    No commit and no task revocation of its own: the enclosing
    service_uow owns the boundary, and the public entry revokes tasks
    and reloads the scheduler only after that boundary commits (the
    same post-commit ordering rationale as delete_schedule). Returns
    the captured ids plus the deleted rows for auditing. Outside a
    boundary, active_service_session raises (tripwire).
    """
    db = active_service_session()
    syncs = await fetch_schedules(db, sync_ids, user_id=user_id)
    if not syncs:
        raise NotFoundError("No matching schedules found for the provided IDs")

    # Capture ids before the boundary commit expires instances on commit.
    captured_ids = [sync.id for sync in syncs]
    for sync in syncs:
        await db.delete(sync)
    await db.flush()
    return captured_ids, syncs


async def bulk_delete(
    db: AsyncSession, *, user_id: str, sync_ids: list[int]
) -> list[ScheduledPlaylistSync]:
    """Delete several schedules; returns the deleted rows for auditing.

    T61b: the deletes run inside service_uow (commit once standalone,
    flush-only when joined); task revocation and the scheduler reload
    are post-commit effects that run only when this call owned the
    boundary. The deleted rows are returned as before: at the durable
    commit they detach with their loaded attributes retained, which the
    bulk-delete audit dereference in the router relies on.
    """
    joined = has_active_service_uow()
    async with service_uow(db) as uow_db:
        captured_ids, syncs = await _bulk_delete_flush(user_id=user_id, sync_ids=sync_ids)

    if joined:
        await _notify_dashboard_change_after_commit(uow_db, user_id, deleted_ids=captured_ids)
        return syncs

    from app.services.sync_tasks import revoke_schedule_tasks

    for captured_id in captured_ids:
        await revoke_schedule_tasks(captured_id)
    await reload_scheduler()
    await _notify_dashboard_change_after_commit(uow_db, user_id, deleted_ids=captured_ids)
    return syncs


async def trigger_schedule_now(
    db: AsyncSession, *, sync_id: int, user_id: str
) -> tuple[Any, ScheduledPlaylistSync]:
    """Dispatch an immediate run, or raise 409 when one is already in flight."""
    from app.services.scheduler import SchedulerService

    sync = await fetch_schedule(db, sync_id, user_id=user_id, with_runs=False)
    result = await SchedulerService.trigger_sync_now(sync)
    if result is None:
        raise ConflictError(
            f"A sync for '{sync.target_playlist_name}' is already in progress"
            " (the in-flight marker auto-expires, so retry in a few minutes"
            " if no run is actually active)"
        )
    await _notify_dashboard_change_after_commit(db, user_id, schedule_ids=[sync_id])
    return result, sync


def enqueue_dispatch_integration_sweep() -> str | None:
    """Enqueue the daily Dispatch delivery/lease/retention sweep.

    Runs in the web-process APScheduler job; the sweep itself executes on a
    Celery worker (sync engine). Broker failures are logged and swallowed so
    the scheduler loop and the next daily tick are unaffected.
    """
    try:
        from app.worker.integration_tasks import dispatch_integration_sweep_task

        result = dispatch_integration_sweep_task.delay()
        task_id: str | None = result.id
        logger.info("Enqueued dispatch_integration_sweep_task: %s", task_id)
        return task_id
    except Exception:
        logger.error("Failed to enqueue dispatch_integration_sweep_task", exc_info=True)
        return None


# Alias matching the APScheduler job/schedule id.
dispatch_integration_sweep = enqueue_dispatch_integration_sweep


async def user_owns_schedule(sync_id: int, user_id: str) -> bool:
    """Return whether *sync_id* exists and belongs to *user_id*.

    Used by callers that only need the ownership answer (e.g. the WebSocket
    handshake) and must not load the full schedule graph.
    """
    from app.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ScheduledPlaylistSync.id).where(
                ScheduledPlaylistSync.id == sync_id,
                ScheduledPlaylistSync.user_id == user_id,
            )
        )
        return result.scalar_one_or_none() is not None


__all__ = [
    "SchedulerReloadError",
    "bulk_delete",
    "bulk_sync_now",
    "bulk_toggle_active",
    "calculate_next_sync",
    "create_schedule",
    "delete_schedule",
    "dispatch_integration_sweep",
    "enqueue_dispatch_integration_sweep",
    "fetch_schedule",
    "fetch_schedules",
    "list_schedules",
    "list_schedules_by_ids",
    "reload_scheduler",
    "replace_schedule_targets",
    "trigger_schedule_now",
    "update_schedule",
    "user_owns_schedule",
    "validate_interval",
    "validate_source",
    "validate_target_ids",
]
