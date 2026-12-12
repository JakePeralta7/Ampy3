"""Sync history, pipeline, and diff endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.db import get_async_session
from src.app.schemas.syncs import PipelineStatusResponse, SyncDiffResponse, SyncRunOut
from src.app.services import get_sync_service
from src.app.services.sync_service import SyncNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/{sync_id}/history", response_model=list[SyncRunOut])
async def get_sync_history(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
    limit: int = Query(default=200, ge=1, le=1000, description="Max runs to return, newest first"),
    offset: int = Query(default=0, ge=0, description="Runs to skip (pagination)"),
):
    """Get sync run history for a scheduled sync (newest first, paginated)."""
    service = get_sync_service()
    return await service.get_sync_history(
        sync_id, user["plex_user_id"], limit=limit, offset=offset, session=db
    )


@router.get("/{sync_id}/pipeline", response_model=PipelineStatusResponse)
async def get_sync_pipeline(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    run_id: int | None = Query(
        default=None, description="Sync run ID whose execution pipeline to show"
    ),
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Return the pipeline for a sync execution."""
    service = get_sync_service()
    return await service.get_sync_pipeline(sync_id, user["plex_user_id"], run_id=run_id, session=db)


@router.get("/{sync_id}/diff", response_model=SyncDiffResponse)
async def get_sync_diff(
    sync_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    from_run: int = Query(..., description="Previous run ID to diff from"),
    to_run: int = Query(..., description="Current run ID to diff to"),
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Compute the diff between two sync runs."""
    service = get_sync_service()
    return await service.get_sync_diff(sync_id, user["plex_user_id"], from_run, to_run, session=db)
