"""Sync task status endpoint."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.app.auth.dependencies import get_current_user
from src.app.services import get_sync_service
from src.app.services.sync_service import SyncNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/status/{task_id}")
async def get_sync_status(
    task_id: str,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Poll the Celery backend for sync job status and result."""
    service = get_sync_service()
    try:
        return await service.get_sync_status(task_id, _user["plex_user_id"])
    except SyncNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
