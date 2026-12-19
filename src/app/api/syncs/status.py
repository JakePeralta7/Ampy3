"""Sync task status endpoint."""

import logging

from fastapi import APIRouter, Depends

from src.app.api.deps import CurrentUserDep, DbSession
from src.app.schemas.syncs import TaskStatusResponse
from src.app.services import get_sync_service
from src.app.services.sync_service import SyncNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/status/{task_id}", response_model=TaskStatusResponse)
async def get_sync_status(
    task_id: str,
    db: DbSession,
    _user: CurrentUserDep,
):
    """Poll the Celery backend for sync job status and result."""
    service = get_sync_service()
    return await service.get_sync_status(task_id, _user.plex_user_id, session=db)
