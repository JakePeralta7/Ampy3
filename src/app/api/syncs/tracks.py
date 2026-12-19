"""Sync tracks endpoints — retrieving track details and open URLs."""

import logging

from fastapi import APIRouter, Query

from src.app.api.deps import CurrentUserDep, DbSession
from src.app.api.presenters.syncs import (
    target_open_url_out,
    tracks_listing_out,
    unmatched_track_out,
)
from src.app.constants import DEFAULT_TARGET
from src.app.schemas.syncs import SyncTracksResponse, TargetOpenUrlResponse, UnmatchedTrackOut
from src.app.services import get_sync_service

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/{sync_id}/tracks", response_model=SyncTracksResponse)
async def get_sync_tracks(
    sync_id: int,
    db: DbSession,
    user: CurrentUserDep,
    limit: int | None = Query(
        default=None,
        ge=1,
        le=5000,
        description="Page size by track position; omit for the full listing",
    ),
    offset: int = Query(default=0, ge=0, description="Tracks to skip (pagination)"),
):
    """Get tracks for a sync record by sync ID.

    Without ``limit`` the full listing is returned (the shape the UI
    consumes). With ``limit``/``offset`` only that page (by position,
    SQL LIMIT/OFFSET) is loaded; the aggregate counts still describe
    the whole playlist.
    """
    service = get_sync_service()
    return tracks_listing_out(
        await service.get_sync_tracks(
            sync_id, user.plex_user_id, limit=limit, offset=offset, session=db
        )
    )


@router.get("/{sync_id}/open-url", response_model=TargetOpenUrlResponse)
async def get_sync_open_url(
    sync_id: int,
    db: DbSession,
    user: CurrentUserDep,
    target_id: str = Query(default=DEFAULT_TARGET),
):
    """Return the target web-app URL to open the synced playlist."""
    service = get_sync_service()
    return target_open_url_out(
        await service.get_sync_open_url(sync_id, user.plex_user_id, target_id, session=db)
    )


@router.get("/unmatched-tracks", response_model=list[UnmatchedTrackOut])
async def get_unmatched_tracks(
    db: DbSession,
    _user: CurrentUserDep,
    limit: int = Query(default=50, ge=1, le=200),
):
    """Get unmatched tracks from recent syncs for use in match rule testing."""
    service = get_sync_service()
    return [
        unmatched_track_out(track)
        for track in await service.get_unmatched_tracks(_user.plex_user_id, limit=limit, session=db)
    ]
