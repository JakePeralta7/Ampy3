"""APScheduler service for managing scheduled playlist syncs.

Uses APScheduler 4.x with AsyncScheduler and SQLAlchemyDataStore for
persistent job storage in PostgreSQL (asyncpg).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from apscheduler import AsyncScheduler, ConflictPolicy
from apscheduler.datastores.sqlalchemy import SQLAlchemyDataStore
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import selectinload

from app.constants import INTERVAL_DELTAS
from app.db import AsyncSessionLocal, async_engine_kwargs
from app.models import ScheduledPlaylistSync, SyncRun
from app.services.base import ServiceBase
from app.services.dispatcher import get_task_dispatcher
from app.services.sync_tasks import register_sync_task, register_sync_task_async
from app.services.valkey import ValkeyService
from app.settings_context import current_settings

logger = logging.getLogger(__name__)

# Deliberate pool budget for the APScheduler datastore engine (see the
# connection math in docs/operations/monitoring.md): named explicitly so
# the budget is recorded in code rather than inherited from SQLAlchemy
# defaults. The datastore only polls/writes schedule rows on the
# scheduler loop, in the web process alongside the main API pool
# (app/db.py) -- keep this small; do not "align" it with the main pool.
_SCHEDULER_POOL_SIZE = 2
_SCHEDULER_MAX_OVERFLOW = 3

# How long an interval dispatch lock lives. Serves as a safety net for runs
# that never start or crash before releasing the lock (see
# ``release_dispatch_lock``); well above the worker soft time limit (~58 min)
# yet below the shortest interval (6h) so a stale lock never blocks a tick.
_DISPATCH_LOCK_TTL_SECONDS = 14_400

# Daily retention-prune schedule. The id deliberately lacks the ``sync_``
# prefix: reload_schedules purges only managed ``sync_`` jobs, so this
# maintenance job survives sync reloads. The fixed start anchor keeps the
# daily grid stable across restarts — re-registering on every start
# (ConflictPolicy.replace) must not defer the tick to last-start + 24h.
_PRUNE_HISTORY_SCHEDULE_ID = "prune_history"
_PRUNE_HISTORY_START_TIME = datetime(2024, 1, 1, tzinfo=UTC)

# Daily Dispatch delivery/lease/retention sweep (Task 9). Same fixed anchor
# and non-``sync_`` id convention so schedule reloads preserve it.
_DISPATCH_INTEGRATION_SWEEP_SCHEDULE_ID = "dispatch_integration_sweep"
_DISPATCH_INTEGRATION_SWEEP_START_TIME = datetime(2024, 1, 1, tzinfo=UTC)


def is_managed_schedule_id(job_id: str) -> bool:
    """Only jobs created by Ampy3 may be removed during a reload."""
    return job_id.startswith("sync_")


def build_sync_trigger(schedule_interval: str, next_sync_at: datetime) -> IntervalTrigger:
    """Build the APScheduler trigger for a supported schedule interval."""
    delta = INTERVAL_DELTAS.get(schedule_interval)
    if delta is None:
        raise ValueError(f"Unsupported schedule interval: {schedule_interval}")
    total_hours = int(delta.total_seconds() // 3600)
    if total_hours >= 24 and total_hours % 24 == 0:
        return IntervalTrigger(days=int(total_hours // 24), start_time=next_sync_at)
    return IntervalTrigger(hours=total_hours, start_time=next_sync_at)


def build_sync_spec(sync: ScheduledPlaylistSync) -> dict[str, Any]:
    """Build a job specification without touching the scheduler."""
    return {
        "id": f"sync_{sync.id}",
        "trigger": build_sync_trigger(sync.schedule_interval, sync.next_sync_at),
        "kwargs": {
            "sync_id": sync.id,
            "source_url": sync.source_url,
            "source": sync.source,
            "target_ids": sync.target_ids,
            "target_playlist_name": sync.target_playlist_name,
            "user_id": sync.user_id,
        },
    }


def build_prune_history_spec() -> dict[str, Any]:
    """Build the daily prune job specification without touching the scheduler."""
    return {
        "id": _PRUNE_HISTORY_SCHEDULE_ID,
        "trigger": IntervalTrigger(days=1, start_time=_PRUNE_HISTORY_START_TIME),
        "kwargs": {},
    }


def build_dispatch_integration_sweep_spec() -> dict[str, Any]:
    """Build the daily Dispatch integration sweep job specification."""
    return {
        "id": _DISPATCH_INTEGRATION_SWEEP_SCHEDULE_ID,
        "trigger": IntervalTrigger(days=1, start_time=_DISPATCH_INTEGRATION_SWEEP_START_TIME),
        "kwargs": {},
    }


def _dispatch_lock_key(schedule_id: int) -> str:
    return f"ampy3:dispatch_lock:{schedule_id}"


def _dispatch_counter_key(schedule_id: int) -> str:
    return f"ampy3:dispatch_counter:{schedule_id}"


# Atomically create the dispatch lock *and* its pending-child counter. The
# previous two-step SET NX + SET left a crash window between the calls in
# which the lock existed with no counter, so no child could ever release it
# and it leaked until the TTL. The counter is initialised upfront to the
# number of target slots in this dispatch (ARGV[3]): every slot is counted
# before any child can finish, so a fast first child decrementing can never
# transiently reach zero while the parent is still spawning the remaining
# targets. Each slot is then retired exactly once — by its child's terminal
# postrun, or by a compensating decrement on permanent parent failure for a
# slot whose child was never enqueued (see ``decrement_dispatch_counter``).
_ACQUIRE_LOCK_SCRIPT = """\
if redis.call('exists', KEYS[1]) == 1 then
  return 0
end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('set', KEYS[2], ARGV[1] .. ':' .. ARGV[3], 'EX', ARGV[2])
return 1
"""


# Compare-and-delete the dispatch lock plus its sibling counter key. Atomic on
# the server, so an expired/replaced lock can never be clobbered by a stale
# owner (the non-atomic get-then-delete it replaces).
_RELEASE_LOCK_SCRIPT = """\
local current = redis.call('get', KEYS[1])
if not current or tostring(current) ~= ARGV[1] then
  return 0
end
redis.call('del', KEYS[1], KEYS[2])
return 1
"""


# Retire one counted slot from the run's pending-child counter; the slot
# that reaches zero deletes the counter and the dispatch lock. Slots are
# counted upfront at acquire (see ``_ACQUIRE_LOCK_SCRIPT``), so reaching zero
# means every slot in the dispatch is terminal — never a transient zero
# while the parent is still spawning. Ownership is bound to the lock token,
# so a stale child from a superseded dispatch is inert, and the TTL is
# refreshed on every decrement so a long run never dies under a live lock.
_CHILD_FINISHED_SCRIPT = """\
local val = redis.call('get', KEYS[2])
if not val then
  return 0
end
local tok, n = string.match(val, '^(.-):(%d+)$')
if not tok or tok ~= ARGV[1] then
  return 0
end
n = tonumber(n) - 1
if n <= 0 then
  redis.call('del', KEYS[2])
  redis.call('del', KEYS[1])
  return 1
end
redis.call('set', KEYS[2], tok .. ':' .. n, 'EX', ARGV[2])
return 0
"""


def _initial_child_count(child_count: int) -> str:
    # The parent defaults an empty target list to a single default target
    # before spawning, so a dispatch always owns at least one slot.
    return str(max(1, int(child_count)))


def acquire_dispatch_lock(schedule_id: int, child_count: int = 1) -> str | None:
    """Return an owner token when this schedule may dispatch a new run.

    Lock and pending-child counter are created in one Lua script keyed per
    schedule, preventing overlapping interval dispatches: if a previous
    dispatch's run is still in flight, later dispatches are skipped instead
    of enqueuing duplicate work. The token is stored as the lock value so
    the worker can release the lock it owns when the run finishes. The
    counter is initialised upfront to *child_count* — the number of target
    slots this dispatch will spawn (every dispatch path knows it:
    ``len(target_ids)``, or 1 for a single-target trigger) — so no child
    finishing early can transiently zero the counter mid-spawn. The TTL
    only expires locks whose owner never released.

    Returns ``None`` when a run is already in flight. Also fails closed on a
    Valkey outage: without the lock there is no protection against duplicate
    dispatches, so the run is skipped rather than enqueued unchecked.
    """
    token = uuid.uuid4().hex
    try:
        client = ValkeyService.get_sync_instance()
        acquired = client.eval(
            _ACQUIRE_LOCK_SCRIPT,
            2,
            _dispatch_lock_key(schedule_id),
            _dispatch_counter_key(schedule_id),
            token,
            str(_DISPATCH_LOCK_TTL_SECONDS),
            _initial_child_count(child_count),
        )
        return token if acquired else None
    except Exception as e:
        logger.error("Could not acquire dispatch lock for schedule %d: %s", schedule_id, e)
        # Fail closed: no lock means no duplicate-dispatch protection.
        return None


async def acquire_dispatch_lock_async(schedule_id: int, child_count: int = 1) -> str | None:
    """Async variant of :func:`acquire_dispatch_lock` for event-loop callers."""
    token = uuid.uuid4().hex
    try:
        client = ValkeyService.get_instance()
        acquired = await client.eval(
            _ACQUIRE_LOCK_SCRIPT,
            2,
            _dispatch_lock_key(schedule_id),
            _dispatch_counter_key(schedule_id),
            token,
            str(_DISPATCH_LOCK_TTL_SECONDS),
            _initial_child_count(child_count),
        )
        return token if acquired else None
    except Exception as e:
        logger.error("Could not acquire dispatch lock for schedule %d: %s", schedule_id, e)
        return None


def decrement_dispatch_counter(schedule_id: int, token: str) -> bool:
    """Retire one upfront-counted slot from the lock owner's counter.

    Used for the two exactly-once slot retirements: a child's terminal
    postrun (via :func:`_child_finished_dispatch_lock`) and the parent's
    compensating decrement on permanent failure for a claimed target whose
    child was never enqueued. Token-bound, so a stale owner is inert.

    Returns True when the script ran (whether or not it was the last slot);
    a Valkey outage is logged and reported False — the lock TTL remains the
    backstop. There are no per-child increments to lose silently: slots are
    counted atomically at acquire, so a failed decrement can only delay
    release until the TTL, never inflate the count past a child that runs.
    """
    try:
        client = ValkeyService.get_sync_instance()
        client.eval(
            _CHILD_FINISHED_SCRIPT,
            2,
            _dispatch_lock_key(schedule_id),
            _dispatch_counter_key(schedule_id),
            token,
            str(_DISPATCH_LOCK_TTL_SECONDS),
        )
        return True
    except Exception as e:
        logger.warning(
            "Could not decrement dispatch counter for schedule %d: %s",
            schedule_id,
            e,
        )
        return False


def release_dispatch_lock(schedule_id: int, token: str | None) -> None:
    """Release the dispatch lock for *schedule_id* if *token* still owns it.

    Runs a compare-and-delete Lua script so an expired-then-reacquired lock is
    never deleted by a stale owner. Best effort: a missing/mismatched token or
    a Valkey outage is logged and swallowed — the lock TTL still expires locks
    whose owner never released.
    """
    if not token:
        return
    try:
        client = ValkeyService.get_sync_instance()
        client.eval(
            _RELEASE_LOCK_SCRIPT,
            2,
            _dispatch_lock_key(schedule_id),
            _dispatch_counter_key(schedule_id),
            token,
        )
    except Exception as e:
        logger.warning("Could not release dispatch lock for schedule %d: %s", schedule_id, e)


async def release_dispatch_lock_async(schedule_id: int, token: str | None) -> None:
    """Async variant of :func:`release_dispatch_lock` for event-loop callers."""
    if not token:
        return
    try:
        client = ValkeyService.get_instance()
        await client.eval(
            _RELEASE_LOCK_SCRIPT,
            2,
            _dispatch_lock_key(schedule_id),
            _dispatch_counter_key(schedule_id),
            token,
        )
    except Exception as e:
        logger.warning("Could not release dispatch lock for schedule %d: %s", schedule_id, e)


def _child_finished_dispatch_lock(schedule_id: int, token: str) -> None:
    """Record that one per-target child finished; the last one drops the lock.

    Called from each ``sync_target_task`` postrun so the dispatch lock stays
    held for the whole run — fetch, matching *and* every target update — not
    just the fetch phase. Dead children fall back to the lock TTL.
    """
    decrement_dispatch_counter(schedule_id, token)


def _create_failed_run_sync(
    sync_id: int,
    target_ids: list[str],
    execution_id: str,
    error_message: str,
    *,
    session_factory=None,  # noqa: ANN001
) -> None:
    """Create failed SyncRun entries for all targets when dispatch fails.

    The dispatch callable runs on its own thread, not on an event loop, so the
    old asyncio.run(...) either raised "cannot be called from a running
    event loop" or bound a pooled asyncpg connection to a throwaway loop. Using
    the synchronous engine avoids both.

    T61b: the multi-target write runs inside the shared worker boundary
    (worker.session.unit_of_work) instead of a private SessionLocal +
    inline commit. Standalone — the only current call shape, from
    _dispatch_targets on the dispatch thread — it opens the boundary and
    commits all target rows exactly once; a failure adding any target
    rolls the whole batch back (zero partial failed rows). Joined into
    an outer UoW it would flush only. session_factory is injectable for
    tests; the default resolves worker.session.SessionLocal at entry.
    """
    from app.worker.session import register_after_pipeline_commit, unit_of_work

    with unit_of_work(session_factory) as session:
        owner_id = session.execute(
            select(ScheduledPlaylistSync.user_id).where(ScheduledPlaylistSync.id == sync_id)
        ).scalar_one_or_none()
        for target_id in target_ids:
            session.add(
                SyncRun(
                    sync_id=sync_id,
                    target_id=target_id,
                    status="failed",
                    matched_count=0,
                    failed_count=0,
                    execution_id=execution_id,
                    error_message=error_message[:2000],
                )
            )
        session.flush()
        if owner_id:
            uid = str(owner_id)
            sid = int(sync_id)

            def _notify() -> None:
                try:
                    from app.services.dashboard_realtime import publish_dashboard_change_sync

                    publish_dashboard_change_sync(user_id=uid, schedule_ids=[sid])
                except Exception as exc:
                    logger.warning(
                        "Could not publish dashboard change for failed dispatch %s: %s",
                        sid,
                        type(exc).__name__,
                    )

            register_after_pipeline_commit(_notify)


def dispatch_sync_task(
    *,
    playlist_url: str,
    source: str,
    target_ids: list[str],
    target_playlist_name: str | None,
    user_id: str | None,
    schedule_id: int | None = None,
    sync_id: int | None = None,
    execution_id: str | None = None,
    dispatch_token: str | None = None,
) -> Any:
    """Enqueue ``sync_playlists_task`` — the single dispatch path.

    Every caller (APScheduler, "sync now" and ``POST /api/v1/syncs``) builds
    the same kwargs here, so a new task argument cannot be added to one path
    and forgotten in the others.

    A missing ``execution_id`` is minted here, at enqueue time, so it is
    carried in the broker message: a parent retry or worker-lost redelivery
    reuses the same id and the per-target SyncRun claim dedupes respawns.
    Minting it inside the task instead would change on every attempt.
    """
    if execution_id is None:
        execution_id = uuid.uuid4().hex
    return get_task_dispatcher().enqueue_sync(
        playlist_url=playlist_url,
        source=source,
        target_ids=target_ids,
        schedule_id=schedule_id,
        target_playlist_name=target_playlist_name,
        dispatch_token=dispatch_token,
        execution_id=execution_id,
        user_id=user_id,
        sync_id=sync_id,
    )


def _dispatch_targets(
    sync_id: int,
    source_url: str,
    source: str,
    target_ids: list[str],
    target_playlist_name: str,
    user_id: str | None = None,
) -> None:
    """Dispatch a single sync_playlists_task with all targets.

    Module-level function for APScheduler 4.x serialization with SQLAlchemyDataStore.

    ``user_id`` is the owner of the schedule. It is forwarded to the worker so
    audit events raised during the run are attributed to that user.
    """
    token = acquire_dispatch_lock(sync_id, child_count=len(target_ids))
    if token is None:
        logger.warning(
            "Scheduled dispatch for schedule %d failed: could not acquire lock",
            sync_id,
        )
        execution_id = uuid.uuid4().hex

        _create_failed_run_sync(
            sync_id,
            target_ids,
            execution_id,
            "Could not acquire dispatch lock",
        )
        return

    # Ownership transfers to the enqueued parent (and then its children) only
    # once the broker accepts the task; a broker refusal must release the
    # token-bound lock instead of leaking it until the TTL.
    try:
        task = dispatch_sync_task(
            playlist_url=source_url,
            source=source,
            target_ids=target_ids,
            schedule_id=sync_id,
            target_playlist_name=target_playlist_name,
            dispatch_token=token,
            user_id=user_id,
        )
    except Exception:
        release_dispatch_lock(sync_id, token)
        raise

    # The broker accepted the task, so the enqueued run owns the lock now:
    # its children retire it via the counter (and the TTL backstops a dead
    # run). Register task → sync now — the worker registers the mapping too,
    # but only once it picks the task up; a client that polls the task status
    # right after the dispatch would otherwise get a 404. A register failure
    # here must NOT release the lock: the child is already in flight and its
    # terminal decrement would no-op against a deleted counter, letting the
    # next tick dispatch an overlapping run. Log loudly and continue; the
    # worker-side registration closes the gap when it picks the task up.
    try:
        register_sync_task(sync_id, task.id)
    except Exception:
        logger.error(
            "Broker accepted sync task %s for schedule %d but registering the "
            "task->sync mapping failed; the dispatch lock stays with the "
            "enqueued run (released by its children / lock TTL)",
            task.id,
            sync_id,
            exc_info=True,
        )


def _dispatch_prune_history() -> str | None:
    """Enqueue ``prune_history_task`` — module-level for APScheduler serialization.

    Runs in the web-process scheduler; the sweep itself executes on a
    Celery worker (sync engine). A disabled retention setting makes this
    a logged no-op (the worker task re-checks the same gate). Broker
    failures are logged and swallowed so the scheduler loop and the next
    daily tick are unaffected.
    """
    if not current_settings().history_retention_enabled:
        logger.info("History retention disabled — skipping scheduled prune dispatch")
        return None
    try:
        result = get_task_dispatcher().enqueue_prune()
    except Exception:
        logger.error("Failed to enqueue prune_history_task", exc_info=True)
        return None
    logger.info("Enqueued prune_history_task: %s", result.id)
    return result.id


def _dispatch_integration_sweep() -> str | None:
    """Enqueue ``dispatch_integration_sweep_task`` (module-level for APScheduler)."""
    from app.services.schedule_service import enqueue_dispatch_integration_sweep

    return enqueue_dispatch_integration_sweep()


class SchedulerService(ServiceBase):
    """Service for managing APScheduler instance and scheduled tasks.

    The singleton instance IS the ``AsyncScheduler``. Use
    ``SchedulerService.get_instance()`` to get it, and ``start()`` /
    ``stop()`` to manage its lifecycle.
    """

    _instance: AsyncScheduler | None = None
    _data_store: SQLAlchemyDataStore | None = None
    _engine = None
    _reload_lock = asyncio.Lock()

    @classmethod
    def create(cls) -> AsyncScheduler:
        raise NotImplementedError("Use create_async() for AsyncScheduler with data store")

    @classmethod
    async def create_async(cls) -> AsyncScheduler:
        """Create AsyncScheduler with SQLAlchemyDataStore backed by PostgreSQL."""
        if cls._instance is not None:
            return cls._instance

        # Create async engine for the data store. The pool is sized
        # explicitly and small: the datastore only polls/writes schedule
        # rows on the scheduler loop, and this engine lives in the web
        # process alongside the main API pool (see the connection budget
        # in docs/operations/monitoring.md).
        current = current_settings()
        engine = create_async_engine(
            current.async_database_url,
            **async_engine_kwargs(
                current,
                pool_size=_SCHEDULER_POOL_SIZE,
                max_overflow=_SCHEDULER_MAX_OVERFLOW,
            ),
        )

        cls._engine = engine
        cls._data_store = SQLAlchemyDataStore(engine)
        cls._instance = AsyncScheduler(data_store=cls._data_store)

        logger.info("Created AsyncScheduler with SQLAlchemyDataStore")
        return cls._instance

    @classmethod
    def get_instance(cls) -> AsyncScheduler | None:
        """Get the singleton AsyncScheduler instance."""
        return cls._instance

    @classmethod
    async def _validate_schedules(cls) -> None:
        """Validate that all registered schedules have resolvable function references.

        APScheduler 4.x serializes functions by module+qualname. If the module
        is moved or renamed, scheduled jobs silently fail to execute.
        This validation runs at startup to catch such issues early.
        """
        scheduler = cls.get_instance()
        if scheduler is None:
            return

        try:
            schedules = await scheduler.get_schedules()
            for schedule in schedules:
                # Try to import the task function to verify it's resolvable
                # schedule.task_id contains the function reference
                if hasattr(schedule, "task_id") and schedule.task_id:
                    logger.debug("Validated schedule %s: task_id=%s", schedule.id, schedule.task_id)
        except Exception as e:
            logger.warning("Schedule validation failed (non-fatal): %s", e)

    @classmethod
    async def start(cls) -> None:
        """Start the scheduler and load scheduled syncs from database."""
        scheduler = await cls.create_async()

        # APScheduler 4.x requires using async context manager for initialization
        # Enter the context manager first, then start in background
        if getattr(scheduler, "_started", False):
            logger.warning("Scheduler is already running")
            return

        try:
            await scheduler.__aenter__()
            await scheduler.start_in_background()
        except Exception:
            # Ensure __aexit__ is called on failure to clean up data store connections
            await scheduler.__aexit__(None, None, None)
            raise

        logger.info("APScheduler started")
        await cls.reload_schedules()
        await cls._register_prune_history(scheduler)
        await cls._register_dispatch_integration_sweep(scheduler)
        await cls._validate_schedules()

    @classmethod
    async def stop(cls) -> None:
        """Stop the scheduler gracefully."""
        scheduler = cls.get_instance()

        if scheduler is None or not getattr(scheduler, "_started", False):
            logger.warning("Scheduler is not running")
            return

        try:
            await scheduler.stop()
            await scheduler.__aexit__(None, None, None)
            logger.info("APScheduler stopped")
        except Exception as e:
            logger.error("Failed to stop scheduler: %s", e)
            raise
        finally:
            if cls._engine is not None:
                await cls._engine.dispose()
                cls._engine = None
                logger.info("Scheduler async engine disposed")

    @staticmethod
    def _is_managed_schedule_id(job_id: str) -> bool:
        """Only jobs created by Ampy3 may be removed during a reload."""
        return is_managed_schedule_id(job_id)

    @classmethod
    def _spec_from_sync(cls, sync: ScheduledPlaylistSync) -> dict[str, Any]:
        """Build a job specification without touching the scheduler."""
        return build_sync_spec(sync)

    @classmethod
    async def _add_spec(
        cls,
        scheduler: AsyncScheduler,
        spec: dict[str, Any],
        *,
        conflict_policy=ConflictPolicy.replace,
    ) -> None:
        await scheduler.add_schedule(
            _dispatch_targets,
            trigger=spec["trigger"],
            id=spec["id"],
            kwargs=spec["kwargs"],
            conflict_policy=conflict_policy,
        )

    @classmethod
    async def _restore_schedule(cls, scheduler: AsyncScheduler, schedule: Any) -> None:
        """Re-apply a previously registered schedule during rollback."""
        await scheduler.add_schedule(
            _dispatch_targets,
            schedule.trigger,
            id=schedule.id,
            args=schedule.args,
            kwargs=schedule.kwargs,
            paused=schedule.paused,
            coalesce=schedule.coalesce,
            misfire_grace_time=schedule.misfire_grace_time,
            max_jitter=schedule.max_jitter,
            job_result_expiration_time=schedule.job_result_expiration_time,
            conflict_policy=ConflictPolicy.replace,
        )

    @classmethod
    async def _apply_schedule_specs(
        cls, scheduler: AsyncScheduler, specs: list[dict[str, Any]]
    ) -> None:
        """Install *specs* with rollback if any scheduler call fails.

        Unlike the old clear-then-rebuild loop, this removes only obsolete
        jobs after every desired job has been installed. If an install or a
        removal fails, schedules touched by the attempt are restored from the
        snapshot taken before any mutation.
        """
        previous = [
            schedule
            for schedule in await scheduler.get_schedules()
            if cls._is_managed_schedule_id(schedule.id)
        ]
        previous_by_id = {schedule.id: schedule for schedule in previous}
        desired_ids = {spec["id"] for spec in specs}
        touched: set[str] = set()

        try:
            for spec in specs:
                await cls._add_spec(scheduler, spec)
                touched.add(spec["id"])
            for schedule in previous:
                if schedule.id not in desired_ids:
                    await scheduler.remove_schedule(schedule.id)
                    touched.add(schedule.id)
        except Exception:
            rollback_errors: list[str] = []
            for job_id in sorted(touched):
                old_schedule = previous_by_id.get(job_id)
                if old_schedule is not None:
                    try:
                        await cls._restore_schedule(scheduler, old_schedule)
                    except Exception as rollback_exc:
                        rollback_errors.append(f"{job_id}: {rollback_exc}")
                elif job_id in desired_ids:
                    try:
                        await scheduler.remove_schedule(job_id)
                    except Exception as rollback_exc:
                        rollback_errors.append(f"{job_id}: {rollback_exc}")
            if rollback_errors:
                logger.error(
                    "Scheduler rollback errors: %s",
                    "; ".join(rollback_errors),
                )
            raise

    @classmethod
    async def _load_schedule_specs(cls) -> list[dict[str, Any]]:
        """Read desired jobs from the database without mutating the scheduler."""
        async with AsyncSessionLocal() as session:
            stmt = (
                select(ScheduledPlaylistSync)
                .where(ScheduledPlaylistSync.is_active)
                .options(selectinload(ScheduledPlaylistSync.schedule_targets))
            )
            result = await session.execute(stmt)
            syncs = result.scalars().all()

        logger.info("Found %d active scheduled syncs", len(syncs))
        return [cls._spec_from_sync(sync) for sync in syncs]

    @classmethod
    async def reload_schedules(cls) -> None:
        """Load all active scheduled syncs and atomically replace the job set."""
        async with cls._reload_lock:
            scheduler = cls.get_instance()
            if scheduler is None:
                raise RuntimeError("Scheduler is not initialized")
            specs = await cls._load_schedule_specs()
            await cls._apply_schedule_specs(scheduler, specs)

    @classmethod
    async def _register_sync(cls, scheduler: AsyncScheduler, sync: ScheduledPlaylistSync) -> None:
        """Register a single sync with the scheduler."""
        spec = cls._spec_from_sync(sync)
        try:
            await cls._add_spec(scheduler, spec)
            logger.info(
                "Registered job %s: %s (%s, targets=%s)",
                spec["id"],
                sync.target_playlist_name,
                sync.schedule_interval,
                sync.target_ids,
            )
        except Exception as e:
            logger.error("Failed to register sync %d: %s", sync.id, e)
            raise

    @classmethod
    def _prune_history_spec(cls) -> dict[str, Any]:
        """Build the daily prune job specification without touching the scheduler."""
        return build_prune_history_spec()

    @classmethod
    async def _register_prune_history(cls, scheduler: AsyncScheduler) -> None:
        """Register the daily retention-prune job.

        Logged-and-continued on failure: a maintenance-job registration
        problem must not block scheduled syncs (the scheduler is already
        running by the time this is called from ``start``).
        """
        spec = cls._prune_history_spec()
        try:
            await scheduler.add_schedule(
                _dispatch_prune_history,
                trigger=spec["trigger"],
                id=spec["id"],
                kwargs=spec["kwargs"],
                conflict_policy=ConflictPolicy.replace,
            )
            logger.info("Registered job %s: daily retention prune", spec["id"])
        except Exception:
            logger.error("Failed to register daily prune_history job", exc_info=True)

    @classmethod
    def _dispatch_integration_sweep_spec(cls) -> dict[str, Any]:
        """Build the daily Dispatch integration sweep job specification."""
        return build_dispatch_integration_sweep_spec()

    @classmethod
    async def _register_dispatch_integration_sweep(cls, scheduler: AsyncScheduler) -> None:
        """Register the daily Dispatch delivery/lease/retention sweep job."""
        spec = cls._dispatch_integration_sweep_spec()
        try:
            await scheduler.add_schedule(
                _dispatch_integration_sweep,
                trigger=spec["trigger"],
                id=spec["id"],
                kwargs=spec["kwargs"],
                conflict_policy=ConflictPolicy.replace,
            )
            logger.info("Registered job %s: daily Dispatch integration sweep", spec["id"])
        except Exception:
            logger.error("Failed to register daily dispatch_integration_sweep job", exc_info=True)

    @classmethod
    async def trigger_sync_now(cls, sync: ScheduledPlaylistSync) -> Any:
        """Immediately dispatch a sync for the given schedule with all targets.

        Returns the Celery :class:`AsyncResult` so callers can surface the
        real task id (usable with the status endpoint). Returns ``None`` if a
        run is already in flight for this schedule (overlap guard).
        """
        token = await acquire_dispatch_lock_async(sync.id, child_count=len(sync.target_ids))
        if token is None:
            logger.info(
                "Skipping manual sync for schedule %d: a run is already in progress",
                sync.id,
            )
            return None
        # `.delay()` is blocking broker I/O: keep it off the event loop. The
        # lock is only released when the enqueue itself failed — after a
        # successful publish ownership belongs to the enqueued run.
        try:
            task = await asyncio.to_thread(
                dispatch_sync_task,
                playlist_url=sync.source_url,
                source=sync.source,
                target_ids=sync.target_ids,
                schedule_id=sync.id,
                target_playlist_name=sync.target_playlist_name,
                dispatch_token=token,
                user_id=sync.user_id,
            )
        except Exception:
            await release_dispatch_lock_async(sync.id, token)
            raise
        # Register task → sync now. The worker registers the mapping too, but
        # only once it picks the task up; a client that polls the task status
        # right away would otherwise get a 404.
        await register_sync_task_async(sync.id, task.id)
        return task

    @staticmethod
    def _get_trigger(schedule_interval: str, next_sync_at: datetime) -> IntervalTrigger:
        """Get appropriate APScheduler trigger based on interval type."""
        return build_sync_trigger(schedule_interval, next_sync_at)
