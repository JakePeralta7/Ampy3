"""Source discovery and connection test endpoints."""

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends

from src.app.auth.dependencies import get_current_user
from src.app.constants import SOURCE_DEEZER, SOURCE_YOUTUBE_MUSIC
from src.app.core.sources.registry import SourceRegistry
from src.app.schemas.sources import SourceTestRequest, SourceTestResponse
from src.app.services.rate_limit import check_rate_limit
from src.app.services.ytauth import get_ytmusic_auth, validate_ytmusic_auth

# Generic client-facing failure for the connection-test endpoint: the
# detailed upstream/validation error is logged server-side only.
SOURCE_TEST_GENERIC_ERROR = "Source test failed. Check the credentials and try again."

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/sources", tags=["sources"])

# Sources that authenticate anonymously with no configuration required.
_ANONYMOUS_SOURCES = {SOURCE_DEEZER}


@router.get("/")
async def get_sources(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List all available sources with their authentication requirements."""
    sources = []
    for source in SourceRegistry.list_sources():
        source_id = str(source["id"])
        auth_set = None
        if source_id == SOURCE_YOUTUBE_MUSIC:
            auth_set = bool(await get_ytmusic_auth())
        sources.append(
            {
                "id": source_id,
                "name": source["name"],
                "auth_required": source_id not in _ANONYMOUS_SOURCES,
                "auth_set": auth_set,
            }
        )
    return sources


@router.post("/test", response_model=SourceTestResponse)
async def test_source(
    body: SourceTestRequest,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Test a source with the provided auth payload.

    The payload is transient — used only for the test and never persisted.
    Anonymous sources trivially pass.
    """
    # Authenticated abuse throttling (fail-open on limiter outage; see
    # services/rate_limit.py): 10 tests/min per user.
    await check_rate_limit(
        f"ampy3:ratelimit:source-test:{_user.get('plex_user_id', 'unknown')}",
        window_seconds=60,
        max_attempts=10,
        fail_closed=False,
    )
    if body.source_id == SOURCE_YOUTUBE_MUSIC:
        try:
            raw_auth = (body.auth or "").strip()
            if not raw_auth:
                stored = await get_ytmusic_auth()
                if stored is None:
                    raise ValueError(
                        "No authentication payload provided. Paste credentials or save them first."
                    )
                raw_auth = json.dumps(stored)
            await asyncio.to_thread(validate_ytmusic_auth, raw_auth)
            return SourceTestResponse(ok=True)
        except Exception as exc:
            logger.warning("Source test failed for %s: %s", body.source_id, exc)
            return SourceTestResponse(ok=False, error=SOURCE_TEST_GENERIC_ERROR)

    if body.source_id in _ANONYMOUS_SOURCES:
        return SourceTestResponse(ok=True)

    logger.warning("Source test requested for unknown source %s", body.source_id)
    return SourceTestResponse(ok=False, error=SOURCE_TEST_GENERIC_ERROR)
