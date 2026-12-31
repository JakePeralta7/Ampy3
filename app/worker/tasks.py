"""Celery task definitions for playlist sync operations."""

import dataclasses
import logging
import random
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from celery import Celery
from celery.signals import task_postrun
from sqlalchemy import select

from app.constants import DEFAULT_SOURCE, DEFAULT_TARGET
from app.core.errors import RuleConfigError
from app.models import Config, SyncRun
from app.services import integration_service
from app.services.audit import log_event_sync
from app.services.config_fingerprint import _config_fingerprint
from app.services.sync_tasks import (
    register_sync_task,
    set_fetch_phase,
    unregister_sync_task,
)
from app.worker.app import celery_app
from app.worker.context import SyncContext
from app.worker.errors import (
    SyncScheduleMissingError,
    SyncTargetConnectionError,
    SyncValidationError,
)
from app.worker.log import task_scope, update_log_context
from app.worker.matcher import TrackMatcher
from app.worker.pipeline import SyncPipeline
from app.worker.session import pipeline_uow, session_scope

logger = logging.getLogger(__name__)

# Short-TTL cache for the per-task config fingerprint check: back-to-back
# tasks in the same worker process re-derive the fingerprint from the DB at
# most once per TTL window when it is known unchanged. The cached tuple is
# ``(fingerprint, processed_fp_at_store, monotonic_check_time)``; the
# processed-fp guard means a caller that resets ``_processed_fp`` between
# tasks (tests, explicit resets) never gets a stale skip.
_FINGERPRINT_CHECK_TTL_SECONDS = 10.0
_fp_check_cache: tuple[str, str | None, float] | None = None


def _reset_fingerprint_cache() -> None:
    """Drop the short-TTL fingerprint check cache (tests / explicit resets)."""
    global _fp_check_cache
    _fp_check_cache = None


def _notify_dashboard_schedule(user_id: str | None, schedule_id: int | None) -> None:
    """Publish a worker-side dashboard change signal after a durable commit."""
    if not user_id or schedule_id is None:
        return
    try:
        from app.services.dashboard_realtime import publish_dashboard_change_sync

        publish_dashboard_change_sync(user_id=user_id, schedule_ids=[schedule_id])
    except Exception as exc:
        logger.warning(
            "Could not notify dashboard for sync %s: %s", schedule_id, type(exc).__name__
        )


def _verify_target_connection(ctx: SyncContext) -> None:
    """Pre-flight: verify the target is reachable before matching any tracks.

    Runs before the match phase so an unreachable target fails fast and is
    reported as a connection error instead of marking every track as failed.
    """
    from app.worker.session import run_async

    try:
        run_async(ctx.target.test_connection())
    except Exception as e:
        raise SyncTargetConnectionError(f"Target '{ctx.target_id}' connection failed: {e}") from e


def _record_failed_run(ctx: SyncContext, error: str) -> None:
    """Reuse or create the target's SyncRun and mark it failed with an error.

    Scoped first by the concrete ``ctx.sync_run_id`` threaded from
    ``_ensure_sync_run``; the execution-scoped active-run lookup remains for
    failures before that claim exists (e.g. the pre-flight connection
    check). Never touches another execution's run.
    """
    committed = False
    try:
        # Post-failure compensation runs after the pipeline UoW has exited
        # (and rolled back), so it deliberately uses a standalone
        # session_scope() boundary rather than the pipeline-path
        # ctx.session() tripwire.
        with session_scope() as db:
            run = None
            run_id = getattr(ctx, "sync_run_id", None)
            if run_id is not None:
                candidate = db.get(SyncRun, run_id)
                if (
                    candidate is not None
                    and candidate.sync_id == ctx.sync_id
                    and candidate.target_id == ctx.target_id
                    and candidate.status in ("running", "pending")
                ):
                    run = candidate
            if run is None:
                run = (
                    db.execute(
                        select(SyncRun).where(
                            SyncRun.sync_id == ctx.sync_id,
                            SyncRun.target_id == ctx.target_id,
                            SyncRun.execution_id == ctx.execution_id,
                            SyncRun.status.in_(("running", "pending")),
                        )
                    )
                    .scalars()
                    .first()
                )
            if run is None:
                run = SyncRun(
                    sync_id=ctx.sync_id,
                    target_id=ctx.target_id,
                    status="failed",
                    matched_count=0,
                    failed_count=0,
                    execution_id=ctx.execution_id,
                )
                db.add(run)
            run.status = "failed"
            run.error_message = error[:2000]
            db.flush()
        committed = True
    except Exception:
        logger.warning("Failed to record failed SyncRun", exc_info=True)
    if committed:
        _notify_dashboard_schedule(getattr(ctx, "user_id", None), getattr(ctx, "sync_id", None))


def _refresh_tls_if_changed() -> None:
    """Best-effort trusted-CA refresh before worker sync/target work.

    Resets cached target instances (Plex, Jellyfin, ...) when the effective
    TLS verify context changed so a CA add/delete applies without a restart.
    """
    try:
        from app.services.trusted_cas import refresh_tls_context_sync_and_reset_targets

        refresh_tls_context_sync_and_reset_targets()
    except Exception:
        logger.warning("Trusted CA TLS context refresh failed", exc_info=True)


def _refresh_config_if_changed() -> None:
    """Reload DB settings/crypto when the config fingerprint changed.

    Per-process check run before a task uses target credentials. Always
    refreshes the in-memory trusted-CA TLS context first (independent of the
    config-fingerprint TTL) so cached target clients trust CA changes. The
    fingerprint is derived from the DB itself (target-relevant keys only —
    see ``services/config_fingerprint.py``) and compared against the last
    fingerprint this process already reloaded for, so the next task after
    such a change (including a secret-key rotation) deliberately reloads
    DB overrides and resets crypto (and the cached YouTube Music auth
    payload) *before* resetting cached targets, so the rebuilt targets
    are constructed under the current key without a worker restart.

    Within ``_FINGERPRINT_CHECK_TTL_SECONDS`` of a check that found the
    fingerprint unchanged, the DB read is skipped entirely.

    Fails closed if the reloaded stored secret_key cannot be unwrapped
    (wrapped:v1 with a missing/wrong AMPY3_SECRET_WRAP_KEY in this worker).

    Collaborators are resolved at call time (local imports, as elsewhere in
    this module): a module-global of the same name, when set, takes
    precedence over the canonical import.
    """
    _refresh_tls_if_changed()
    global _fp_check_cache
    from app.services.crypto import reset_crypto_caches as _reset_crypto
    from app.services.target import TargetService as _TargetService
    from app.services.ytauth import invalidate_ytmusic_auth_cache as _invalidate_ytauth
    from app.startup import load_settings_overrides_sync as _load_settings

    target_service = globals().get("TargetService") or _TargetService
    load_settings_overrides_sync = globals().get("load_settings_overrides_sync") or _load_settings
    reset_crypto_caches = globals().get("reset_crypto_caches") or _reset_crypto
    invalidate_ytmusic_auth_cache = (
        globals().get("invalidate_ytmusic_auth_cache") or _invalidate_ytauth
    )

    processed_fp = target_service._processed_fp
    if _fp_check_cache is not None:
        cached_fp, cached_processed, checked_at = _fp_check_cache
        if (
            cached_fp == processed_fp
            and cached_processed == processed_fp
            and time.monotonic() - checked_at < _FINGERPRINT_CHECK_TTL_SECONDS
        ):
            return

    try:
        fp = _config_fingerprint()
    except Exception as e:
        logger.warning("Config fingerprint check failed (resetting targets conservatively): %s", e)
        _fp_check_cache = None
        target_service.reset()
        return

    if fp == target_service._processed_fp:
        _fp_check_cache = (fp, fp, time.monotonic())
        return

    try:
        # Reload first: applying the new overrides unwraps the (possibly
        # rotated) master key and re-derives crypto caches under it. The
        # explicit resets afterwards also drop the ytauth payload cache,
        # which was decrypted under the previous key.
        load_settings_overrides_sync()
        reset_crypto_caches()
        invalidate_ytmusic_auth_cache()
    except Exception as e:
        logger.warning(
            "Config reload after fingerprint change failed (resetting targets conservatively): %s",
            e,
        )
        _fp_check_cache = None
        target_service.reset()
        return

    from app.settings_context import current_settings

    if "secret_key" in (getattr(current_settings(), "failed_decryptions", set()) or set()):
        raise RuntimeError(
            "Stored secret_key could not be unwrapped after config reload "
            "(wrapped:v1): AMPY3_SECRET_WRAP_KEY is missing or wrong in this "
            "worker. Refusing to run with an undecryptable master key."
        )

    target_service.reset()
    target_service._processed_fp = fp
    _fp_check_cache = (fp, fp, time.monotonic())
    logger.info("Config changed — reloaded settings/crypto and reset cached targets")


# Alias: same per-child fingerprint refresh, named for the reload it performs.
_reload_config_if_changed = _refresh_config_if_changed


def _retry_countdown(completed_retries: int) -> int:
    """Exponential backoff with jitter for task retries.

    Capped at Celery soft_time_limit - 60s buffer to avoid exceeding time limits.
    """
    from app.worker.app import celery_app

    soft_limit = celery_app.conf.task_soft_time_limit or 3480
    max_backoff = max(60, soft_limit - 60)
    base = min(max_backoff, 60 * (2**completed_retries))
    return base + random.randint(0, 10)


def _parent_effective_sync_id(
    sync_id: int | None, requested_sync_id: int | None, schedule_id: int | None
) -> int | None:
    """The ScheduledPlaylistSync id this execution's SyncRuns are filed under.

    After a successful fetch ``sync_id`` was reassigned from the fetch result;
    before it (or on a retry whose fetch fails before returning a result) the
    pre-created/requested id or the schedule id identifies the same record —
    FetchPhase resolves ``sync_id or schedule_id`` to that one row.
    """
    if sync_id is not None:
        return sync_id
    if requested_sync_id is not None:
        return requested_sync_id
    return schedule_id


def _db_has_dispatched_child(sync_id: int | None, execution_id: str | None) -> bool:
    """DB-derived "a child for this execution is already dispatched" check.

    Per-attempt spawn progress is not authoritative at parent exits: a retry
    attempt that exits before its spawn loop (fetch permanently failing,
    dropped, validation error, empty tracks) starts with fresh progress that
    knows nothing of a child an earlier attempt dispatched. The SyncRun rows
    for ``(sync_id, execution_id)`` do (``running`` == dispatched, per the
    claim model). Fail-safe on lookup failure: assume a child *is* in flight
    so the dispatch lock is kept (its TTL backstops a leaked lock) rather
    than released under a running child, which would let the next tick
    dispatch an overlapping run.
    """
    if sync_id is None or not execution_id:
        return False
    try:
        from app.worker.pipeline import has_dispatched_child

        return bool(has_dispatched_child(sync_id, execution_id))
    except Exception:
        logger.warning(
            "Could not check DB for dispatched children (sync_id=%s execution_id=%s); "
            "assuming dispatched so the dispatch lock is kept",
            sync_id,
            execution_id,
            exc_info=True,
        )
        return True


def _spawn_target_children(  # noqa: PLR0913
    *,
    sync_id: int,
    target_ids: list[str],
    playlist_title: str,
    track_items: list[str],
    source: str,
    playlist_url: str,
    resource_id: str | None,
    execution_id: str,
    user_id: str | None,
    schedule_id: int | None,
    dispatch_token: str | None,
    progress: dict[str, Any] | None = None,
) -> tuple[bool, list[int]]:
    """Claim, flip, then dispatch one child per target; idempotent across retries.

    For each target the parent first claims its SyncRun (``pending``) via
    the active-unique ``(sync_id, target_id, execution_id)`` index, then
    flips it to ``running`` *before* ``.delay()``, and only the flip winner
    enqueues. The brief-mandated claim-before-delay ordering removes the
    delay→flip window in which a crash after broker-accept could respawn a
    duplicate child: a redelivered parent sees ``dispatched`` and skips.
    The accepted tradeoff is the mirror window — a crash after the flip
    but before ``.delay()`` leaves a counted slot with no child, retired
    by the dispatch-lock TTL / orphan sweep (documented on
    ``mark_run_dispatched``).

    Counter model: slots are counted upfront at lock acquire
    (``len(target_ids)``; see ``acquire_dispatch_lock``), so this loop
    performs no per-child increments. A broker-refusal exception from
    ``.delay()`` rolls the flip back to ``pending`` (the slot stays counted
    for the retry that re-flips and re-delays); only permanent parent
    failure retires never-enqueued slots, via one compensating decrement
    per terminally failed unspawned run. A ``BaseException`` from
    ``.delay()`` (kill / worker-lost) propagates without rollback, exactly
    as a real kill would — rollback only runs for broker refusals.

    Returns ``(spawned_any, pending_run_ids)`` where *pending_run_ids* are
    claims whose child was not (successfully) enqueued by this call — the
    caller fails them terminally only on permanent failure; on retry they
    stay pending for the next attempt. Broker errors from ``.delay()``
    propagate to the caller.
    """
    from app.worker.pipeline import (
        claim_target_run,
        mark_run_dispatched,
        rollback_run_dispatched,
    )

    spawned_any = False
    pending_run_ids: list[int] = []
    if progress is not None:
        progress["spawned_any"] = False
        progress["pending_run_ids"] = pending_run_ids
        progress["started"] = True
    for tid in target_ids:
        run_id, disposition = claim_target_run(
            sync_id,
            tid,
            execution_id,
            owner_user_id=user_id,
        )
        if disposition != "pending":
            if disposition == "dispatched":
                spawned_any = True
                if progress is not None:
                    progress["spawned_any"] = True
            continue
        if run_id is not None:
            pending_run_ids.append(run_id)
        # Flip at claim time, before .delay(): the True result gates the
        # spawn, so a concurrent/redelivered attempt that lost the flip
        # enqueues nothing and touches no counter slot twice.
        try:
            dispatched = mark_run_dispatched(run_id, owner_user_id=user_id, sync_id=sync_id)
        except TypeError:
            dispatched = mark_run_dispatched(run_id)
        if not dispatched:
            if run_id in pending_run_ids:
                pending_run_ids.remove(run_id)
            spawned_any = True
            if progress is not None:
                progress["spawned_any"] = True
            continue
        try:
            child = sync_target_task.delay(
                sync_id=sync_id,
                target_id=tid,
                playlist_title=playlist_title,
                track_items=track_items,
                source=source,
                playlist_url=playlist_url,
                resource_id=resource_id,
                execution_id=execution_id,
                user_id=user_id,
                schedule_id=schedule_id,
                dispatch_token=dispatch_token,
            )
        except Exception:
            # Broker refusal: the child was not accepted, so undo the flip
            # and let the parent retry re-flip/re-delay this same run. The
            # upfront slot stays counted throughout — no decrement here;
            # permanent failure compensates slots that never spawn. A
            # failed rollback must not mask the broker error: the run stays
            # running (counted, TTL/sweep backstop) and the refusal raises.
            try:
                rollback_run_dispatched(run_id)
            except Exception:
                logger.warning("Failed to roll back claim flip for run %s", run_id, exc_info=True)
            raise
        # Broker accepted: the child now owns this slot's single terminal
        # decrement. Remove from pending before registering so a register
        # failure (propagated, retried by the parent) cannot reclassify an
        # already-enqueued child as unspawned.
        if run_id in pending_run_ids:
            pending_run_ids.remove(run_id)
        register_sync_task(sync_id, child.id)
        spawned_any = True
        if progress is not None:
            progress["spawned_any"] = True
    return spawned_any, pending_run_ids


@dataclasses.dataclass
class SyncDispatchOutcome:
    """Result of one ``SyncDispatch`` run.

    Carries the task return payload plus the control facts the Celery task and
    the postrun signal need: whether per-target children were spawned (the
    dispatch lock must outlive this run), and whether the task should retry.
    """

    status: str = "SUCCESS"
    sync_id: int | None = None
    execution_id: str | None = None
    stats: dict[str, int] | None = None
    spawned_targets: bool = False
    error: BaseException | None = None
    error_traceback: Any = None
    retry_kwargs: dict[str, Any] | None = None
    retry_countdown: int | None = None

    def as_result(self) -> dict[str, Any]:
        if self.status == "SUCCESS":
            return {"status": "SUCCESS", "stats": self.stats or {"matched": 0, "failed": 0}}
        if self.status == "DISPATCHED":
            return {
                "status": "DISPATCHED",
                "sync_id": self.sync_id,
                "execution_id": self.execution_id,
            }
        return {"status": self.status, "sync_id": self.sync_id}


class SyncDispatch:
    """Orchestrates one ``sync_playlists_task`` execution.

    Owns the fetch-once-then-spawn-children flow and returns a
    :class:`SyncDispatchOutcome` instead of raising Celery control exceptions;
    the thin task wrapper performs the retry/re-raise. Per-run state lives on
    the outcome (never on the reused Celery task object); the postrun signal
    reads it from the per-execution registry.
    """

    def __init__(
        self,
        task: Any,
        *,
        playlist_url: str,
        source: str = DEFAULT_SOURCE,
        target_ids: list[str] | None = None,
        schedule_id: int | None = None,
        target_playlist_name: str | None = None,
        dispatch_token: str | None = None,
        execution_id: str | None = None,
        user_id: str | None = None,
        sync_id: int | None = None,
    ) -> None:
        self._task = task
        self.playlist_url = playlist_url
        self.source = source
        self.target_ids = target_ids
        self.schedule_id = schedule_id
        self.target_playlist_name = target_playlist_name
        self.dispatch_token = dispatch_token
        self.execution_id = execution_id
        self.user_id = user_id
        self.sync_id = sync_id

    def run(self) -> SyncDispatchOutcome:
        task = self._task
        playlist_url = self.playlist_url
        source = self.source
        target_ids = self.target_ids
        schedule_id = self.schedule_id
        target_playlist_name = self.target_playlist_name
        dispatch_token = self.dispatch_token
        execution_id = self.execution_id
        user_id = self.user_id
        sync_id = self.sync_id
        outcome = SyncDispatchOutcome()

        # Same per-process fingerprint check as the child tasks, at parent entry:
        # the fetch phase decrypts source credentials (e.g. ytmusic_auth) in this
        # process before dispatching any children, so a rotation must refresh
        # settings/crypto here first — children refreshing later cannot rescue a
        # parent that already failed (or fetched) under the old key.
        _refresh_config_if_changed()

        if not target_ids:
            target_ids = [DEFAULT_TARGET]

        # The id the task is tracked under. API-triggered runs know the sync
        # record upfront (ad-hoc: pre-created by the handler, scheduled: the
        # schedule id); scheduler-triggered runs only know the schedule id.
        registry_id = sync_id or schedule_id
        if registry_id is not None:
            register_sync_task(registry_id, task.request.id)

        resource_id = str(schedule_id) if schedule_id else None
        log_event_sync(
            event_type="sync.started",
            resource_type="playlist",
            resource_id=resource_id,
            summary=(
                f"Sync started for {source} playlist — {playlist_url} ({len(target_ids)} target(s))"
            ),
            actor_user_id=user_id,
        )

        started_at: str | None = None
        execution_id = execution_id or uuid.uuid4().hex
        requested_sync_id = sync_id
        # Claims whose child was never enqueued (partial spawn); failed
        # terminally only if this parent attempt fails permanently. The spawn
        # helper updates this progress dict as it goes so a mid-loop broker
        # failure still reports what was dispatched/claimed before the raise.
        spawn_progress: dict[str, Any] = {
            "spawned_any": False,
            "pending_run_ids": [],
            "started": False,
        }

        with task_scope(
            # sync_id is known upfront for API-triggered syncs (created in the
            # API handler for idempotency); scheduler-triggered syncs fall back
            # to schedule_id.
            task_id=task.request.id,
            task_name=task.name,
            sync_id=sync_id or schedule_id,
            target_id=",".join(target_ids),
        ):
            t0 = time.monotonic()
            logger.info(
                "Sync started: source=%s url=%s targets=%d sync_id=%s",
                source,
                playlist_url,
                len(target_ids),
                sync_id,
            )

            try:
                title = target_playlist_name or playlist_url
                started_at = datetime.now(UTC).isoformat()
                # Key the fetch phase by sync_id or schedule_id consistently
                # (ad-hoc syncs have no schedule_id; keying only by schedule
                # left their fetch status invisible until completion).
                if registry_id is not None:
                    set_fetch_phase(
                        registry_id,
                        "running",
                        started_at=started_at,
                        execution_id=execution_id,
                    )

                result = SyncPipeline.fetch_source(
                    playlist_url,
                    source,
                    schedule_id,
                    target_ids,
                    playlist_title=title,
                    execution_id=execution_id,
                    user_id=user_id,
                    sync_id=sync_id,
                )
                sync_id = result["sync_id"]
                update_log_context(sync_id=sync_id)
                track_items = result["track_items"]
                set_fetch_phase(
                    sync_id,
                    "completed",
                    started_at=started_at,
                    completed_at=datetime.now(UTC).isoformat(),
                    execution_id=execution_id,
                )

                if not track_items:
                    logger.info(
                        "No tracks to match for sync %d (Sync finished in %.2fs)",
                        sync_id,
                        time.monotonic() - t0,
                    )
                    # A retry attempt can reach this exit with fresh spawn
                    # progress while an earlier attempt's child is still in
                    # flight; only the DB knows. Keep the lock in that case.
                    outcome.spawned_targets = _db_has_dispatched_child(sync_id, execution_id)
                    if registry_id is not None:
                        unregister_sync_task(registry_id, task.request.id)
                    _notify_dashboard_schedule(user_id, sync_id)
                    outcome.status = "SUCCESS"
                    outcome.stats = {"matched": 0, "failed": 0}
                    outcome.sync_id = sync_id
                    outcome.execution_id = execution_id
                    return outcome

                # Claim-then-dispatch per target: a retry/redelivery after a
                # partial failure respawns only the targets still pending.
                spawned_any, _pending = _spawn_target_children(
                    sync_id=sync_id,
                    target_ids=target_ids,
                    playlist_title=result["playlist_title"],
                    track_items=track_items,
                    source=source,
                    playlist_url=playlist_url,
                    resource_id=resource_id,
                    execution_id=execution_id,
                    user_id=user_id,
                    schedule_id=schedule_id,
                    dispatch_token=dispatch_token,
                    progress=spawn_progress,
                )
                outcome.spawned_targets = spawned_any
                _notify_dashboard_schedule(user_id, sync_id)

                if registry_id is not None:
                    unregister_sync_task(registry_id, task.request.id)
                logger.info(
                    "Dispatched %d target task(s) for sync %d in %.2fs",
                    len(target_ids),
                    sync_id,
                    time.monotonic() - t0,
                )
                outcome.status = "DISPATCHED"
                outcome.sync_id = sync_id
                outcome.execution_id = execution_id
                return outcome
            except SyncScheduleMissingError as exc:
                outcome.spawned_targets = _db_has_dispatched_child(
                    _parent_effective_sync_id(sync_id, requested_sync_id, schedule_id),
                    execution_id,
                )
                if registry_id is not None:
                    unregister_sync_task(registry_id, task.request.id)
                set_fetch_phase(
                    registry_id,
                    "failed",
                    started_at=started_at,
                    completed_at=datetime.now(UTC).isoformat(),
                    execution_id=execution_id,
                )
                logger.warning("Dropping task: %s", exc)
                outcome.status = "DROPPED"
                outcome.sync_id = registry_id
                return outcome
            except SyncValidationError as exc:
                # Validation errors are permanent — do not retry
                log_event_sync(
                    event_type="sync.failed",
                    resource_type="playlist",
                    resource_id=resource_id,
                    summary=f"Sync validation failed: {exc} — {playlist_url}",
                    details={"error": str(exc), "playlist_url": playlist_url},
                    actor_user_id=user_id,
                )
                logger.error("Sync validation error (non-retryable): %s — %s", exc, playlist_url)
                outcome.spawned_targets = _db_has_dispatched_child(
                    _parent_effective_sync_id(sync_id, requested_sync_id, schedule_id),
                    execution_id,
                )
                if registry_id is not None:
                    unregister_sync_task(registry_id, task.request.id)
                set_fetch_phase(
                    registry_id,
                    "failed",
                    started_at=started_at,
                    completed_at=datetime.now(UTC).isoformat(),
                    execution_id=execution_id,
                )
                outcome.status = "VALIDATION_ERROR"
                outcome.sync_id = registry_id
                return outcome
            except Exception as exc:
                log_event_sync(
                    event_type="sync.failed",
                    resource_type="playlist",
                    resource_id=resource_id,
                    summary=f"Sync failed: {exc} — {playlist_url}",
                    details={"error": str(exc), "playlist_url": playlist_url},
                    actor_user_id=user_id,
                )
                attempt = task.request.retries + 1
                if task.request.retries >= task.max_retries:
                    logger.error(
                        "Sync failed permanently after %d attempt(s): %s — %s",
                        attempt,
                        exc,
                        playlist_url,
                        exc_info=True,
                    )
                    # Partial spawn under upfront slot counting: every target's
                    # slot was counted at lock acquire, so targets whose child
                    # was never enqueued (claimed-and-rolled-back, or never
                    # reached this loop) are recorded terminally failed now —
                    # not left pending until the lock TTL — and each such slot
                    # is retired with exactly one compensating decrement,
                    # gated by the pending→failed transition in
                    # fail_unspawned_target_runs. Already-dispatched children
                    # still own their slots' terminal decrements, so the lock
                    # drains as they finish; with none dispatched (or
                    # outstanding) the postrun releases it outright.
                    from app.services.scheduler import decrement_dispatch_counter
                    from app.worker.pipeline import (
                        fail_pending_runs,
                        fail_pending_runs_for_execution,
                        fail_unspawned_target_runs,
                    )

                    effective_sync_id = _parent_effective_sync_id(
                        sync_id, requested_sync_id, schedule_id
                    )
                    # DB-derived dispatched state first: on a retry attempt that
                    # exits before the spawn loop, per-attempt progress knows
                    # nothing of children an earlier attempt dispatched, but the
                    # SyncRun rows for this execution do. Assign BEFORE the
                    # fail helpers below so a helper failure cannot skip the
                    # assignment (the postrun would otherwise release the lock
                    # under an in-flight child) or mask the original error.
                    outcome.spawned_targets = bool(spawn_progress.get("spawned_any")) or (
                        _db_has_dispatched_child(effective_sync_id, execution_id)
                    )
                    compensable_run_ids: list[int] = []
                    try:
                        if effective_sync_id is not None and (
                            spawn_progress.get("started") or outcome.spawned_targets
                        ):
                            # (Re)claims per target DB-scoped by execution: fails
                            # earlier attempts' pending claims and never-claimed
                            # targets alike, each with exactly one compensating
                            # decrement below, gated by pending→failed.
                            compensable_run_ids, has_dispatched = fail_unspawned_target_runs(
                                effective_sync_id, target_ids, execution_id, str(exc)
                            )
                            if has_dispatched:
                                outcome.spawned_targets = True
                        elif effective_sync_id is not None:
                            # No child dispatched by any attempt (nothing keeps
                            # the lock after this postrun), but earlier attempts
                            # may still have left pending claims behind: fail
                            # those DB-scoped rather than leaving them pending.
                            compensable_run_ids = fail_pending_runs_for_execution(
                                effective_sync_id, execution_id, str(exc)
                            )
                        else:
                            fail_pending_runs(
                                list(spawn_progress.get("pending_run_ids") or []), str(exc)
                            )
                    except Exception:
                        # The original failure is the one that must propagate;
                        # terminal-failure bookkeeping is best-effort on top of
                        # it (unretired slots fall back to the lock TTL).
                        logger.warning(
                            "Failed to terminally fail unspawned target runs for sync %s "
                            "execution %s",
                            effective_sync_id,
                            execution_id,
                            exc_info=True,
                        )
                        compensable_run_ids = []
                    if schedule_id is not None and dispatch_token:
                        for _run_id in compensable_run_ids:
                            decrement_dispatch_counter(int(schedule_id), str(dispatch_token))
                    _notify_dashboard_schedule(user_id, effective_sync_id)
                    set_fetch_phase(
                        registry_id,
                        "failed",
                        started_at=started_at,
                        completed_at=datetime.now(UTC).isoformat(),
                        execution_id=execution_id,
                    )
                    if registry_id is not None:
                        unregister_sync_task(registry_id, task.request.id)
                    outcome.error = exc
                    outcome.error_traceback = exc.__traceback__
                    outcome.sync_id = registry_id
                    return outcome
                logger.warning(
                    "Sync failed (attempt %d/%d), retrying in ~%ds: %s — %s",
                    attempt,
                    task.max_retries,
                    _retry_countdown(task.request.retries),
                    exc,
                    playlist_url,
                    exc_info=True,
                )
                _notify_dashboard_schedule(
                    user_id, _parent_effective_sync_id(sync_id, requested_sync_id, schedule_id)
                )
                # Carry the (possibly locally minted) execution_id into the
                # retry message so per-target claims dedupe across attempts
                # even when the original enqueue omitted it.
                outcome.retry_kwargs = {
                    "playlist_url": playlist_url,
                    "source": source,
                    "target_ids": target_ids,
                    "schedule_id": schedule_id,
                    "target_playlist_name": target_playlist_name,
                    "dispatch_token": dispatch_token,
                    "execution_id": execution_id,
                    "user_id": user_id,
                    "sync_id": requested_sync_id,
                }
                outcome.retry_countdown = _retry_countdown(task.request.retries)
                outcome.error = exc
                outcome.error_traceback = exc.__traceback__
                outcome.sync_id = registry_id
                return outcome


# Per-execution outcomes for the dispatch-lock postrun signal. Keyed by
# Celery request id so nothing is stored on the reused task object; the task
# records its outcome before any retry/re-raise and the signal pops it.
_dispatch_outcomes: dict[str, SyncDispatchOutcome] = {}


def _dispatch_task_key(sender: Any) -> str:
    request = getattr(sender, "request", None)
    task_id = getattr(request, "id", None)
    return str(task_id) if task_id is not None else ""


def _take_dispatch_outcome(sender: Any) -> SyncDispatchOutcome | None:
    return _dispatch_outcomes.pop(_dispatch_task_key(sender), None)


@celery_app.task(
    bind=True,
    max_retries=3,
    retry_on_worker_lost=True,
    default_retry_delay=60,
)
def sync_playlists_task(
    self,
    playlist_url: str,
    source: str = DEFAULT_SOURCE,
    target_ids: list[str] | None = None,
    schedule_id: int | None = None,
    target_playlist_name: str | None = None,
    dispatch_token: str | None = None,
    execution_id: str | None = None,
    user_id: str | None = None,
    sync_id: int | None = None,
):
    """Fetch source playlist once, then dispatch per-target sync tasks.

    Thin Celery wrapper: :class:`SyncDispatch` owns the orchestration and
    returns an outcome; this function records it for the postrun lock release,
    then performs the retry/re-raise. ``dispatch_token`` is the owner token of
    the per-schedule dispatch lock acquired by the scheduler; the lock is
    handed to this run's per-target children (see
    ``_release_dispatch_lock_on_postrun``).
    """
    task_key = _dispatch_task_key(self)
    _dispatch_outcomes.pop(task_key, None)
    outcome = SyncDispatch(
        self,
        playlist_url=playlist_url,
        source=source,
        target_ids=target_ids,
        schedule_id=schedule_id,
        target_playlist_name=target_playlist_name,
        dispatch_token=dispatch_token,
        execution_id=execution_id,
        user_id=user_id,
        sync_id=sync_id,
    ).run()
    _dispatch_outcomes[task_key] = outcome
    if outcome.retry_countdown is not None:
        raise self.retry(
            exc=outcome.error,
            countdown=outcome.retry_countdown,
            kwargs=outcome.retry_kwargs,
        ) from outcome.error
    if outcome.error is not None:
        raise outcome.error.with_traceback(outcome.error_traceback)
    return outcome.as_result()


@task_postrun.connect
def _release_dispatch_lock_on_postrun(sender=None, kwargs=None, state=None, **_):
    """Release the per-schedule dispatch lock once the run has finished.

    The parent fetch task hands the lock to its per-target children, so the
    lock is held for the whole run — fetch, matching and every target update:
    the last child to finish deletes it. The parent only releases when it
    never spawned children (empty track list, dropped sync, validation error,
    or permanent failure). A ``RETRY`` state keeps the lock held while a
    retry attempt is still pending. Tasks queued without a token no-op, and a
    worker that dies mid-run falls back to the lock TTL.

    Backstop: parents set ``spawned_targets`` from the DB at every exit, but
    an exit that bypasses those assignments (e.g. the fail-closed config
    refresh raising before the try block on a retry attempt) would reset the
    flag to False while an earlier attempt's child is still in flight. So
    before releasing outright, re-derive dispatched state from the DB rows
    for this execution whenever the enqueue carried an ``execution_id``.
    """
    from app.services.scheduler import (
        _child_finished_dispatch_lock,
        release_dispatch_lock,
    )

    task_kwargs = kwargs or {}
    schedule_id = task_kwargs.get("schedule_id")
    token = task_kwargs.get("dispatch_token")
    if schedule_id is None or not token:
        return
    if state == "RETRY":
        # A retry re-runs under the same request id; drop this attempt's
        # outcome so a stale spawned flag can never leak into the next run.
        _take_dispatch_outcome(sender)
        return
    if "target_id" in task_kwargs:
        _child_finished_dispatch_lock(int(schedule_id), str(token))
    else:
        outcome = _take_dispatch_outcome(sender)
        if outcome is not None and outcome.spawned_targets:
            return
        execution_id = task_kwargs.get("execution_id")
        effective_sync_id = task_kwargs.get("sync_id")
        if effective_sync_id is None:
            effective_sync_id = schedule_id
        if execution_id and _db_has_dispatched_child(effective_sync_id, str(execution_id)):
            return
        release_dispatch_lock(int(schedule_id), str(token))


@celery_app.task(
    bind=True,
    max_retries=3,
    retry_on_worker_lost=True,
    default_retry_delay=60,
)
def sync_target_task(
    self,
    sync_id: int,
    target_id: str = DEFAULT_TARGET,
    playlist_title: str = "",
    track_items: list[str] | None = None,
    source: str = DEFAULT_SOURCE,
    playlist_url: str = "",
    resource_id: str | None = None,
    execution_id: str | None = None,
    user_id: str | None = None,
    schedule_id: int | None = None,
    dispatch_token: str | None = None,
):
    """Match all tracks, then finalize for one target."""
    from app.worker.session import run_async

    register_sync_task(sync_id, self.request.id)

    # Detect config changes per-process (see _refresh_config_if_changed):
    # reload DB overrides + crypto before resetting cached targets, so a
    # secret-key rotation takes effect here without a worker restart.
    _refresh_config_if_changed()
    ctx = SyncContext(
        sync_id=sync_id,
        target_id=target_id,
        playlist_title=playlist_title,
        source_url=playlist_url,
        source=source,
        execution_id=execution_id,
        user_id=user_id,
    )
    pipeline = SyncPipeline(ctx)

    with task_scope(
        task_id=self.request.id,
        task_name=self.name,
        sync_id=sync_id,
        target_id=target_id,
    ):
        t0 = time.monotonic()
        logger.info(
            "Target sync started: sync_id=%d target=%s tracks=%d",
            sync_id,
            target_id,
            len(track_items or []),
        )
        try:
            if track_items:
                _verify_target_connection(ctx)

            stats = pipeline.run_target(track_items or [])
            _notify_dashboard_schedule(user_id, sync_id)

            log_event_sync(
                event_type="sync.completed",
                resource_type="playlist",
                resource_id=resource_id,
                summary=(
                    f"Sync for {source} playlist — {playlist_url} ({target_id}): "
                    f"{stats.get('matched', 0)} matched, "
                    f"{stats.get('failed', 0)} failed"
                ),
                details=stats,
                actor_user_id=user_id,
            )
            logger.info(
                "Target sync completed: sync_id=%d target=%s matched=%d failed=%d (%.2fs)",
                sync_id,
                target_id,
                stats.get("matched", 0),
                stats.get("failed", 0),
                time.monotonic() - t0,
            )
            try:
                integration_service.after_sync_completed(
                    sync_id=sync_id, target_id=target_id, user_id=user_id
                )
            except Exception:
                logger.warning(
                    "Dispatch integration after-sync hook failed for sync %s target %s",
                    sync_id,
                    target_id,
                    exc_info=True,
                )
            unregister_sync_task(sync_id, self.request.id)
            return {"status": "SUCCESS", "stats": stats}
        except SyncScheduleMissingError as e:
            unregister_sync_task(sync_id, self.request.id)
            logger.warning("Dropping task: %s", e)
            return {"status": "DROPPED"}
        except SyncTargetConnectionError as e:
            unregister_sync_task(sync_id, self.request.id)
            _record_failed_run(ctx, str(e))
            log_event_sync(
                event_type="sync.failed",
                resource_type="playlist",
                resource_id=resource_id,
                summary=f"Sync failed for {target_id}: target connection failed: {e}",
                details={"error": str(e), "target_id": target_id},
                actor_user_id=user_id,
            )
            logger.error(
                "Target sync failed: sync_id=%d target=%s: %s",
                sync_id,
                target_id,
                e,
            )
            return {"status": "CONNECTION_FAILED", "sync_id": sync_id}
        except RuleConfigError as e:
            # Invalid persisted rule config: non-retryable (the same broken
            # rule would fail every attempt).  Recorded as a failed run
            # with the rule identity in the error message.
            unregister_sync_task(sync_id, self.request.id)
            _record_failed_run(ctx, str(e))
            log_event_sync(
                event_type="sync.failed",
                resource_type="playlist",
                resource_id=resource_id,
                summary=f"Sync failed for {target_id}: {e}",
                details={
                    "error": str(e),
                    "target_id": target_id,
                    "rule_id": e.rule_id,
                    "rule_name": e.rule_name,
                },
                actor_user_id=user_id,
            )
            logger.error(
                "Target sync failed (non-retryable rule config): sync_id=%d target=%s: %s",
                sync_id,
                target_id,
                e,
            )
            return {"status": "RULE_CONFIG_ERROR", "sync_id": sync_id}
        except Exception as e:
            # Scope by the concrete run claimed for this execution — never
            # the newest run for the target, which may belong to a sibling
            # execution that is still running.
            _record_failed_run(ctx, str(e))

            log_event_sync(
                event_type="sync.failed",
                resource_type="playlist",
                resource_id=resource_id,
                summary=f"Sync failed for {target_id}: {e} — {playlist_url}",
                details={"error": str(e), "target_id": target_id},
                actor_user_id=user_id,
            )
            attempt = self.request.retries + 1
            if self.request.retries >= self.max_retries:
                logger.error(
                    "Target sync failed permanently: sync_id=%d target=%s after %d attempt(s): %s",
                    sync_id,
                    target_id,
                    attempt,
                    e,
                    exc_info=True,
                )
            else:
                logger.warning(
                    "Target sync failed (attempt %d/%d), retrying in ~%ds: "
                    "sync_id=%d target=%s: %s",
                    attempt,
                    self.max_retries,
                    _retry_countdown(self.request.retries),
                    sync_id,
                    target_id,
                    e,
                    exc_info=True,
                )
            if self.request.retries >= self.max_retries:
                unregister_sync_task(sync_id, self.request.id)
                raise
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries)) from e


@celery_app.task(
    bind=True,
    max_retries=3,
    retry_on_worker_lost=True,
    default_retry_delay=60,
)
def match_track_task(
    self,
    sync_id: int,
    target_id: str = DEFAULT_TARGET,
    item_id: str | None = None,
    user_id: str | None = None,
):
    """Match a single track (for manual re-match from the UI)."""
    # Same per-process fingerprint check as the sync tasks: reload DB
    # overrides + crypto before matching under possibly rotated credentials.
    _refresh_config_if_changed()
    # Register the task so the API can resolve task_id → sync_id when the UI
    # polls the task status.
    register_sync_task(sync_id, self.request.id)
    ctx = SyncContext(sync_id=sync_id, target_id=target_id, user_id=user_id)
    matcher = TrackMatcher(ctx)

    with task_scope(
        task_id=self.request.id,
        task_name=self.name,
        sync_id=sync_id,
        target_id=target_id,
    ):
        logger.info(
            "Match request: sync_id=%d target=%s item=%s",
            sync_id,
            target_id,
            item_id or "",
        )
        try:
            # Single-track match is pipeline-path work: run it inside the
            # UoW boundary so ctx.session() joins (and the tripwire guards
            # any future helper that forgets the boundary).
            with pipeline_uow():
                result = matcher.match(item_id or "")
        except Exception as e:
            logger.error(
                "Match failed: sync_id=%d item=%s: %s",
                sync_id,
                item_id or "",
                e,
                exc_info=True,
            )
            raise
        finally:
            # Leave the revocation set, but keep the reverse mapping so the UI
            # can still resolve the task status.
            unregister_sync_task(sync_id, self.request.id)
        logger.info("Match result: matched=%s item=%s", result.matched, item_id or "")
        return dataclasses.asdict(result)


@celery_app.task(bind=True, name="prune_history_task")
def prune_history_task(self):
    """Bounded retention sweep (worker maintenance; enabled by default).

    No-op only when the UI-owned ``history_retention_enabled`` setting is
    disabled. Scheduled
    daily by the web-process APScheduler (SchedulerService enqueues this
    task; there is no Celery beat process in the default compose
    topology) and still dispatchable manually (``celery call``). See
    ``services/retention.py`` for the safety rails.
    """
    from app.services.retention import run_retention_sweep
    from app.settings_context import current_settings

    _refresh_config_if_changed()
    if not current_settings().history_retention_enabled:
        logger.info("History retention disabled — prune_history_task is a no-op")
        return {"status": "DISABLED"}
    counts = run_retention_sweep()
    return {"status": "SUCCESS", "deleted": counts}


def get_sync_status_task(task_id: str):
    """Poll the Celery backend for task status and result."""
    from celery.result import AsyncResult

    result = AsyncResult(task_id, app=celery_app)
    return {
        "task_id": task_id,
        "status": result.state,
        "ready": result.ready(),
        "result": result.result if result.ready() else None,
    }
