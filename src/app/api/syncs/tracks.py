"""Sync tracks endpoints — retrieving track details and open URLs."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.constants import DEFAULT_TARGET
from src.app.db import get_async_session
from src.app.schemas.syncs import SyncTracksResponse, TargetOpenUrlResponse, UnmatchedTrackOut
from src.app.services import get_sync_service

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/{sync_id}/tracks", response_model=SyncTracksResponse)
async def get_sync_tracks(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Get all tracks for a sync record by sync ID."""
    service = get_sync_service()
    return await service.get_sync_tracks(sync_id, user["plex_user_id"], session=db)


@router.get("/{sync_id}/open-url", response_model=TargetOpenUrlResponse)
async def get_sync_open_url(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    target_id: str = Query(default=DEFAULT_TARGET),
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Return the target web-app URL to open the synced playlist."""
    service = get_sync_service()
    return await service.get_sync_open_url(sync_id, user["plex_user_id"], target_id, session=db)


@router.get("/unmatched-tracks", response_model=list[UnmatchedTrackOut])
async def get_unmatched_tracks(
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Get unmatched tracks from recent syncs for use in match rule testing."""
    service = get_sync_service()
    return await service.get_unmatched_tracks(_user["plex_user_id"], limit=limit, session=db)
