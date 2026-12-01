"""Sync task status endpoint."""

import logging
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.db import get_async_session
from src.app.services import get_sync_service
from src.app.services.sync_service import SyncNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/status/{task_id}")
async def get_sync_status(
    task_id: str,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Poll the Celery backend for sync job status and result."""
    service = get_sync_service()
    return await service.get_sync_status(task_id, _user["plex_user_id"], session=db)
