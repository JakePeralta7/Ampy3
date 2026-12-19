"""Sync trigger endpoint — initiating background sync jobs."""

import logging

from fastapi import APIRouter, Depends

from src.app.api.deps import CurrentUserDep, DbSession
from src.app.api.presenters.syncs import trigger_out
from src.app.schemas.syncs import SyncTriggerRequest, SyncTriggerResponse
from src.app.services import get_sync_service
from src.app.services.rate_limit import check_rate_limit
from src.app.services.sync_domain import TriggerSyncCommand

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/", response_model=SyncTriggerResponse)
async def trigger_sync(
    body: SyncTriggerRequest,
    db: DbSession,
    _user: CurrentUserDep,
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
        f"ampy3:ratelimit:sync-trigger:{_user.plex_user_id}",
        window_seconds=60,
        max_attempts=20,
        fail_closed=False,
    )
    service = get_sync_service()
    command = TriggerSyncCommand(
        playlist_url=body.playlist_url,
        source=body.source,
        target_id=body.target_id,
        target_playlist_name=body.target_playlist_name,
        schedule_id=body.schedule_id,
        execution_id=body.execution_id,
    )
    return trigger_out(await service.trigger_sync(command, _user.plex_user_id, session=db))
