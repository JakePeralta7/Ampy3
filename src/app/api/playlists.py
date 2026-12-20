"""Playlist endpoints — listing and search."""

import logging

from fastapi import APIRouter, Query

from src.app.api.deps import CurrentUserDep
from src.app.constants import DEFAULT_TARGET
from src.app.core.sources.registry import SourceRegistry
from src.app.schemas.playlists import (
    PlaylistSearchResponse,
    PlaylistSourceSummary,
    PlaylistSummary,
)
from src.app.services import get_sync_target

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/playlists", tags=["playlists"])


@router.get("/sources", response_model=list[PlaylistSourceSummary])
async def list_sources(
    _user: CurrentUserDep,
):
    """List all available playlist source adapters."""
    return SourceRegistry.list_sources()


@router.get("/", response_model=list[PlaylistSummary])
async def list_user_playlists(
    _user: CurrentUserDep,
    target_id: str = Query(default=DEFAULT_TARGET, description="Target platform ID"),
):
    """List all playlists the user owns in the selected target.

    An unknown target is a client error (422, raised by ``get_sync_target``);
    a target failure propagates as a 5xx instead of being flattened.
    """
    target = await get_sync_target(target_id)
    playlists = await target.search_playlists("")
    logger.info("Listed %d playlists for target %s", len(playlists), target_id)
    return playlists


@router.get("/search", response_model=PlaylistSearchResponse)
async def search_playlists(
    query: str,
    _user: CurrentUserDep,
    target_id: str = Query(default=DEFAULT_TARGET, description="Target platform ID"),
):
    """Search target playlists by title or keywords.

    "No matches" is a successful empty result, not a 404: the query ran fine,
    there is simply nothing to show.
    """
    target = await get_sync_target(target_id)
    results = await target.search_playlists(query)
    return PlaylistSearchResponse(message="Search successful", playlists=results)
