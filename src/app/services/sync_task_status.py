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
from src.app.models import ScheduledPlaylistSync
from src.app.services.sync_errors import SyncNotFoundError
from src.app.services.sync_tasks import get_sync_id_for_task_async
from src.app.worker.tasks import get_sync_status_task

logger = logging.getLogger(__name__)


async def _celery_task_is_pending(task_id: str) -> bool:
    try:
        status = await asyncio.to_thread(get_sync_status_task, task_id)
    except Exception as e:
        logger.warning("Failed to read Celery status for task %s: %s", task_id, e)
        return False
    return status.get("status") == "PENDING"


async def get_task_status(
    task_id: str, user_id: str, *, session: AsyncSession | None = None
) -> dict[str, Any]:
    """Return the Celery status for *task_id* if the caller owns its sync."""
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

    return await asyncio.to_thread(get_sync_status_task, task_id)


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
