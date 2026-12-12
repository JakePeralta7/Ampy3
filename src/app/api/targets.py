"""Sync target discovery and connection test endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.app.auth.dependencies import get_current_user
from src.app.schemas.targets import TargetTestRequest, TargetTestResponse
from src.app.services import get_configured_targets, list_sync_targets, test_target_connection
from src.app.services.rate_limit import check_rate_limit

# Generic client-facing failure for the connection-test endpoint: the
# detailed error (upstream hosts, exception text) is logged server-side.
TARGET_TEST_GENERIC_ERROR = "Target test failed. Check the configuration and try again."

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/targets", tags=["targets"])


@router.get("/")
async def get_targets(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List all available sync targets."""
    return await list_sync_targets()


@router.get("/configured", response_model=list[str])
async def get_configured_targets_endpoint(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Return list of configured targets (only includes Plex/Jellyfin if configured)."""
    return await get_configured_targets()


@router.post("/test", response_model=TargetTestResponse)
async def test_target(
    body: TargetTestRequest,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Test connectivity to a target with the provided credentials.

    Credentials are transient — they are used only for the test and never persisted.
    """
    # Authenticated abuse throttling (fail-open on limiter outage; see
    # services/rate_limit.py): 10 tests/min per user.
    await check_rate_limit(
        f"ampy3:ratelimit:target-test:{_user.get('plex_user_id', 'unknown')}",
        window_seconds=60,
        max_attempts=10,
        fail_closed=False,
    )
    ok, error = await test_target_connection(body.target_id, body.config)
    if not ok:
        logger.warning("Target test failed for %s: %s", body.target_id, error)
        return TargetTestResponse(ok=False, error=TARGET_TEST_GENERIC_ERROR)
    return TargetTestResponse(ok=True, error=None)
