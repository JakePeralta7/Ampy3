"""Sync trigger endpoint — initiating background sync jobs."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.app.auth.dependencies import get_current_user
from src.app.schemas.syncs import SyncTriggerRequest, SyncTriggerResponse
from src.app.services import get_sync_service
from src.app.services.sync_service import (
    SyncConflictError,
    SyncEnqueueError,
    SyncNotFoundError,
    SyncValidationError,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/", response_model=SyncTriggerResponse)
async def trigger_sync(
    body: SyncTriggerRequest,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Initiate a background sync job for a playlist.

    Supports idempotency via execution_id parameter:
    - If execution_id provided and sync exists, returns 200 OK with existing sync
    - If execution_id provided but sync doesn't exist, creates new sync
    - If execution_id omitted, auto-generates UUID

    The key is scoped to the request target: a request carrying ``schedule_id``
    resolves against that schedule, an ad-hoc request against the ad-hoc sync
    it created. The same key can therefore be reused for a second schedule.
    """
    service = get_sync_service()
    try:
        return await service.trigger_sync(body, _user["plex_user_id"])
    except SyncValidationError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except SyncNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except SyncConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except SyncEnqueueError as e:
        raise HTTPException(status_code=500, detail="Failed to start sync job") from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error triggering sync: {e}")
        raise HTTPException(status_code=500, detail="Failed to start sync job") from e
