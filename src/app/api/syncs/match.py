"""Sync match endpoint — dispatching manual match tasks."""

import logging

from fastapi import APIRouter, Query

from src.app.api.deps import CurrentUserDep, DbSession
from src.app.api.presenters.syncs import match_track_out
from src.app.constants import DEFAULT_TARGET
from src.app.schemas.syncs import MatchTrackInput, MatchTrackResponse
from src.app.services import get_sync_service

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/{sync_id}/match-track", response_model=MatchTrackResponse)
async def match_track(
    sync_id: int,
    body: MatchTrackInput,
    db: DbSession,
    user: CurrentUserDep,
    target_id: str = Query(default=DEFAULT_TARGET, description="Target platform ID"),
    item_id: str | None = Query(default=None, description="Source track item ID"),
):
    """Dispatch a match task for a track via sync ID, running in a Celery worker."""
    service = get_sync_service()
    queued = await service.match_track(
        sync_id=sync_id,
        user_id=user.plex_user_id,
        target_id=target_id,
        item_id=item_id,
        session=db,
    )
    return match_track_out(queued, body.title)
