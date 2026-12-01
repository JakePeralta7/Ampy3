"""Sync match endpoint — dispatching manual match tasks."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.constants import DEFAULT_TARGET
from src.app.db import get_async_session
from src.app.schemas.syncs import MatchTrackInput, MatchTrackResponse
from src.app.services import get_sync_service

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/{sync_id}/match-track", response_model=MatchTrackResponse)
async def match_track(
    sync_id: int,
    body: MatchTrackInput,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    target_id: str = Query(default=DEFAULT_TARGET, description="Target platform ID"),
    item_id: str | None = Query(default=None, description="Source track item ID"),
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Dispatch a match task for a track via sync ID, running in a Celery worker."""
    service = get_sync_service()
    return await service.match_track(
        sync_id=sync_id,
        user_id=user["plex_user_id"],
        target_id=target_id,
        item_id=item_id,
        title=body.title,
        session=db,
    )
