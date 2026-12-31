"""Dispatch outcome/lock and retry/parent-id helpers for worker tasks.

Pure-ish control helpers extracted from ``tasks.py`` so the task module
keeps Celery task definitions and orchestration while these concerns live
in a focused sibling module.
"""

from __future__ import annotations

import dataclasses
import logging
import random
from typing import Any

logger = logging.getLogger(__name__)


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
