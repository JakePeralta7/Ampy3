"""Sync API endpoints — triggering, tracking, and reviewing sync operations."""

from fastapi import APIRouter

from src.app.api.syncs.history import get_sync_diff, get_sync_history, get_sync_pipeline
from src.app.api.syncs.history import router as history_router
from src.app.api.syncs.match import match_track
from src.app.api.syncs.match import router as match_router
from src.app.api.syncs.status import get_sync_status
from src.app.api.syncs.status import router as status_router
from src.app.api.syncs.tracks import get_sync_open_url, get_sync_tracks, get_unmatched_tracks
from src.app.api.syncs.tracks import router as tracks_router
from src.app.api.syncs.trigger import router as trigger_router
from src.app.api.syncs.trigger import trigger_sync

router = APIRouter(prefix="/api/v1/syncs", tags=["syncs"])

router.include_router(trigger_router)
router.include_router(tracks_router)
router.include_router(history_router)
router.include_router(match_router)
router.include_router(status_router)

__all__ = [
    "router",
    "trigger_sync",
    "get_sync_tracks",
    "get_sync_open_url",
    "get_unmatched_tracks",
    "get_sync_history",
    "get_sync_pipeline",
    "get_sync_diff",
    "match_track",
    "get_sync_status",
]
