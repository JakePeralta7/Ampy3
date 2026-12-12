"""Sync trigger endpoint — initiating background sync jobs."""

import logging
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.db import get_async_session
from src.app.schemas.syncs import SyncTriggerRequest, SyncTriggerResponse
from src.app.services import get_sync_service
from src.app.services.rate_limit import check_rate_limit

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/", response_model=SyncTriggerResponse)
async def trigger_sync(
    body: SyncTriggerRequest,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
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
    # Authenticated abuse throttling (fail-open on limiter outage; see
    # services/rate_limit.py): a trigger enqueues real background work,
    # so cap manual triggers at 20/min per user.
    await check_rate_limit(
        f"ampy3:ratelimit:sync-trigger:{_user['plex_user_id']}",
        window_seconds=60,
        max_attempts=20,
        fail_closed=False,
    )
    service = get_sync_service()
    return await service.trigger_sync(body, _user["plex_user_id"], session=db)
