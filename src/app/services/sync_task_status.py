"""Celery/Valkey task status for sync jobs.

Split out of SyncService: polling a broker has nothing to do with reading sync
rows, and the ownership check it needs is a two-line query.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.db import AsyncSessionLocal
from src.app.models import ScheduledPlaylistSync, SyncRun
from src.app.services.sync_errors import SyncNotFoundError
from src.app.services.sync_tasks import get_sync_id_for_task_async

logger = logging.getLogger(__name__)

_TERMINAL_RUN_STATUSES = frozenset({"completed", "failed"})


def _get_sync_status_task(task_id: str) -> dict[str, Any]:
    """Read a task's Celery status through a lazy worker import.

    Module-scope worker imports are forbidden in ``services/`` (the service
    layer must import without Celery); the one seam also gives tests a
    single patch point.
    """
    from src.app.worker.tasks import get_sync_status_task

    return get_sync_status_task(task_id)


async def _celery_task_is_pending(task_id: str) -> bool:
    try:
        status = await asyncio.to_thread(_get_sync_status_task, task_id)
    except Exception as e:
        logger.warning("Failed to read Celery status for task %s: %s", task_id, e)
        return False
    return status.get("status") == "PENDING"


def _aggregate_dispatched(result: dict[str, Any], runs: list[SyncRun]) -> dict[str, Any]:
    """Fold the parent's DISPATCHED result together with its child SyncRuns.

    The parent task finishes (Celery SUCCESS) as soon as it has spawned the
    per-target children, so presenting that raw result would tell the client
    the sync is ready while every target is still matching. The execution's
    runs decide readiness instead: ready only once every claimed run for
    this execution is terminal.
    """
    execution_id = result.get("execution_id")
    if execution_id:
        group = [r for r in runs if r.execution_id == execution_id]
    elif runs:
        latest_id = max(r.id for r in runs)
        latest = next(r for r in runs if r.id == latest_id)
        group = (
            [latest]
            if not latest.execution_id
            else [r for r in runs if r.execution_id == latest.execution_id]
        )
    else:
        group = []
    enriched = dict(result)
    enriched["targets"] = [
        {
            "run_id": r.id,
            "target_id": r.target_id,
            "status": r.status,
            "matched_count": r.matched_count,
            "failed_count": r.failed_count,
            "error": r.error_message,
        }
        for r in group
    ]
    ready = bool(group) and all(r.status in _TERMINAL_RUN_STATUSES for r in group)
    return {"ready": ready, "result": enriched}


async def get_task_status(
    task_id: str, user_id: str, *, session: AsyncSession | None = None
) -> dict[str, Any]:
    """Return the Celery status for *task_id* if the caller owns its sync.

    A parent task whose result is ``DISPATCHED`` is never presented as a
    terminal ready result: while its per-target children are still running
    the status is ``RUNNING`` with ``ready=False``.
    """
    sync_id = await get_sync_id_for_task_async(task_id)
    if not sync_id:
        if await _celery_task_is_pending(task_id):
            return {"task_id": task_id, "status": "PENDING", "ready": False, "result": None}
        raise SyncNotFoundError("Task not found")

    if isinstance(session, AsyncSession):
        sync_record = await _load_owned_sync(session, sync_id, user_id)
    else:
        async with AsyncSessionLocal() as owned:
            sync_record = await _load_owned_sync(owned, sync_id, user_id)
    if sync_record is None:
        raise SyncNotFoundError("Task not found")

    status = await asyncio.to_thread(_get_sync_status_task, task_id)
    result = status.get("result")
    if not (isinstance(result, dict) and result.get("status") == "DISPATCHED"):
        return status

    if isinstance(session, AsyncSession):
        runs = await _load_runs(session, sync_id)
    else:
        async with AsyncSessionLocal() as owned:
            runs = await _load_runs(owned, sync_id)
    aggregated = _aggregate_dispatched(result, runs)
    if aggregated["ready"]:
        return {**status, "ready": True, "result": aggregated["result"]}
    return {
        "task_id": task_id,
        "status": "RUNNING",
        "ready": False,
        "result": aggregated["result"],
    }


async def _load_owned_sync(
    session: AsyncSession, sync_id: int, user_id: str
) -> ScheduledPlaylistSync | None:
    result = await session.execute(
        select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.id == sync_id)
    )
    sync_record = result.scalar_one_or_none()
    if not sync_record or sync_record.user_id != user_id:
        return None
    return sync_record


async def _load_runs(session: AsyncSession, sync_id: int) -> list[SyncRun]:
    result = await session.execute(select(SyncRun).where(SyncRun.sync_id == sync_id))
    return list(result.scalars().all())
