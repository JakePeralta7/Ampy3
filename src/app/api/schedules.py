"""Scheduled syncs endpoints — CRUD and ad-hoc actions.

All queries and validation live in ``services.schedule_service``; these routes
inject the request session, call the service and shape the response.
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.db import get_async_session
from src.app.schemas.common import DeleteResponse
from src.app.schemas.schedules import (
    BulkDeleteInput,
    BulkResponse,
    BulkSyncNowInput,
    BulkToggleActiveInput,
    CreateScheduledSyncInput,
    ScheduledSyncOut,
    SchedulerReloadResponse,
    SyncNowResponse,
    UpdateScheduledSyncInput,
)
from src.app.services import schedule_service
from src.app.services.audit import log_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/schedules", tags=["schedules"])


# ─── CRUD ────────────────────────────────────────────────────────


@router.post("/", response_model=ScheduledSyncOut, status_code=201)
async def create_scheduled_sync(
    body: CreateScheduledSyncInput,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Create a new scheduled playlist sync."""
    sync = await schedule_service.create_schedule(
        db,
        user_id=user["plex_user_id"],
        source=body.source,
        source_url=body.source_url,
        target_playlist_name=body.target_playlist_name,
        schedule_interval=body.schedule_interval,
        target_ids=body.target_ids,
    )

    await log_event(
        event_type="schedule.created",
        resource_type="schedule",
        resource_id=str(sync.id),
        summary=(
            f"Schedule created — {body.source} → {', '.join(body.target_ids)} / "
            f"{sync.target_playlist_name}, every {body.schedule_interval}"
        ),
    )

    return schedule_service.schedule_to_out(sync)


@router.get("/", response_model=list[ScheduledSyncOut])
async def list_scheduled_syncs(
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    active_only: bool = Query(False, description="Filter by active schedules only"),
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List all scheduled syncs for the current user, optionally filtered to active only."""
    syncs = await schedule_service.list_schedules(
        db, user_id=user["plex_user_id"], active_only=active_only
    )
    return [schedule_service.schedule_to_out(sync) for sync in syncs]


@router.get("/{sync_id}", response_model=ScheduledSyncOut)
async def get_scheduled_sync(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Get a specific scheduled sync by ID."""
    sync = await schedule_service.fetch_schedule(db, sync_id, user_id=user["plex_user_id"])
    return schedule_service.schedule_to_out(sync)


@router.put("/{sync_id}", response_model=ScheduledSyncOut)
async def update_scheduled_sync(
    sync_id: int,
    body: UpdateScheduledSyncInput,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Update a scheduled sync's configuration."""
    sync = await schedule_service.update_schedule(
        db,
        sync_id=sync_id,
        user_id=user["plex_user_id"],
        target_ids=body.target_ids,
        target_playlist_name=body.target_playlist_name,
        schedule_interval=body.schedule_interval,
        is_active=body.is_active,
    )

    changed = [k for k, v in body.model_dump(exclude_unset=True).items() if v is not None]
    await log_event(
        event_type="schedule.updated",
        resource_type="schedule",
        resource_id=str(sync_id),
        summary=(f"Schedule '{sync.target_playlist_name}' updated — changed: {', '.join(changed)}"),
    )

    return schedule_service.schedule_to_out(sync)


@router.delete("/{sync_id}", response_model=DeleteResponse)
async def delete_scheduled_sync(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Delete a scheduled sync."""
    playlist_name = await schedule_service.delete_schedule(
        db, sync_id=sync_id, user_id=user["plex_user_id"]
    )

    await log_event(
        event_type="schedule.deleted",
        resource_type="schedule",
        resource_id=str(sync_id),
        summary=f"Schedule '{playlist_name}' deleted",
    )

    return DeleteResponse(id=sync_id)


# ─── Bulk actions ────────────────────────────────────────────────
# These must be defined before /{sync_id} routes.


@router.post("/bulk/sync-now", response_model=BulkResponse)
async def bulk_sync_now(
    body: BulkSyncNowInput,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Trigger an immediate sync for multiple scheduled syncs."""
    task_ids, skipped_ids, syncs = await schedule_service.bulk_sync_now(
        db, user_id=user["plex_user_id"], sync_ids=body.ids
    )

    skipped_note = f", {len(skipped_ids)} skipped (already running)" if skipped_ids else ""
    await log_event(
        event_type="sync.bulk_triggered",
        resource_type="schedule",
        summary=(
            f"Bulk sync triggered for {len(task_ids)} schedule(s){skipped_note}: "
            f"{', '.join(s.target_playlist_name for s in syncs)}"
        ),
    )

    return BulkResponse(processed=len(task_ids), task_ids=task_ids, skipped_ids=skipped_ids)


@router.post("/bulk/toggle-active", response_model=BulkResponse)
async def bulk_toggle_active(
    body: BulkToggleActiveInput,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Pause or resume multiple scheduled syncs."""
    syncs = await schedule_service.bulk_toggle_active(
        db, user_id=user["plex_user_id"], sync_ids=body.ids, is_active=body.is_active
    )

    action = "resumed" if body.is_active else "paused"
    await log_event(
        event_type="schedule.bulk_updated",
        resource_type="schedule",
        summary=(
            f"Bulk {action} {len(syncs)} schedule(s): "
            f"{', '.join(s.target_playlist_name for s in syncs)}"
        ),
    )

    return BulkResponse(processed=len(syncs))


@router.post("/bulk/delete", response_model=BulkResponse)
async def bulk_delete(
    body: BulkDeleteInput,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Delete multiple scheduled syncs."""
    syncs = await schedule_service.bulk_delete(db, user_id=user["plex_user_id"], sync_ids=body.ids)

    await log_event(
        event_type="schedule.bulk_deleted",
        resource_type="schedule",
        summary=(
            f"Bulk deleted {len(syncs)} schedule(s): "
            f"{', '.join(s.target_playlist_name for s in syncs)}"
        ),
    )

    return BulkResponse(processed=len(syncs))


# ─── Actions ─────────────────────────────────────────────────────


@router.post("/{sync_id}/sync-now", response_model=SyncNowResponse)
async def trigger_sync_now(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Manually trigger an immediate sync for a scheduled sync."""
    result, sync = await schedule_service.trigger_schedule_now(
        db, sync_id=sync_id, user_id=user["plex_user_id"]
    )

    await log_event(
        event_type="sync.manually_triggered",
        resource_type="schedule",
        resource_id=str(sync_id),
        summary=f"Manual sync triggered for '{sync.target_playlist_name}'",
    )

    return SyncNowResponse(
        task_id=result.id,
        message=f"Sync triggered for {sync.target_playlist_name}",
    )


@router.post("/scheduler/reload", response_model=SchedulerReloadResponse)
async def reload_scheduler(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Reload APScheduler with the latest schedule configuration."""
    await schedule_service.reload_scheduler()
    await log_event(
        event_type="scheduler.reloaded",
        summary="Scheduler reloaded with latest schedules",
    )
    return SchedulerReloadResponse(message="Scheduler reloaded successfully")
