"""Settings endpoints for runtime configuration."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.core.errors import BadRequestError
from src.app.core.startup import verify_setup_token
from src.app.db import get_async_session
from src.app.schemas.settings import SettingsOut, SettingsUpdate
from src.app.services import get_settings_service
from src.app.services.audit import log_event
from src.app.services.target import TargetService
from src.app.services.ytauth import invalidate_ytmusic_auth_cache

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])


# ── Setup Endpoint (First Boot) ──────────────────────────────────────────


class SetupRequest(BaseModel):
    """Setup wizard initial configuration."""

    secret_key: str  # Required, ≥32 chars
    require_auth: bool
    # One-time bootstrap token (server log at unconfigured startup, or the
    # AMPY3_SETUP_TOKEN env value). May also be sent as X-Setup-Token header.
    setup_token: str | None = None


class SetupResponse(BaseModel):
    """Setup completion response."""

    success: bool
    message: str


@router.post("/setup", response_model=SetupResponse)
async def setup_initial_config(
    body: SetupRequest,
    request: Request,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
):
    """Configure initial system settings (first boot only).

    This endpoint is public (no auth required) and only works if secret_key
    is not yet configured. While unconfigured it additionally requires the
    one-time setup bootstrap token (X-Setup-Token header or setup_token
    field; printed to the server log at startup, never returned here).
    The already-configured check runs first so repeat setup stays a 409
    and the token is effectively burned by a completed setup.
    """
    service = get_settings_service()

    # Validate secret_key length
    if len(body.secret_key) < 32:
        raise HTTPException(
            status_code=400,
            detail="Secret key must be at least 32 characters",
        )

    if await service.is_configured(session=db):
        raise HTTPException(status_code=409, detail="Setup already completed")

    candidate_token = request.headers.get("x-setup-token") or body.setup_token
    if not verify_setup_token(candidate_token):
        raise HTTPException(
            status_code=401,
            detail=(
                "Invalid or missing setup token. Provide the token printed "
                "in the server log at startup (or the AMPY3_SETUP_TOKEN value)."
            ),
        )

    success, message = await service.setup_initial_config(
        body.secret_key, body.require_auth, session=db
    )

    if not success:
        raise HTTPException(status_code=409, detail=message)

    # Flip the running app to configured so the unconfigured-state gate in
    # the session middleware lets normal routes through without a restart.
    app_state = getattr(getattr(request, "app", None), "state", None)
    if app_state is not None:
        app_state.configured = True

    return SetupResponse(success=True, message=message)


# ── Settings Endpoints ──────────────────────────────────────────────────


class SecretKeyRotateRequest(BaseModel):
    """Request to rotate the secret key."""

    new_secret_key: str | None = None  # If not provided, auto-generate


class SecretKeyRotateResponse(BaseModel):
    """Response after rotating the secret key."""

    success: bool
    message: str
    new_secret_key: str | None = None  # Only returned when auto-generated


@router.post("/rotate-secret-key", response_model=SecretKeyRotateResponse)
async def rotate_secret_key(
    body: SecretKeyRotateRequest,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Rotate the secret key and re-encrypt all sensitive config values.

    If new_secret_key is not provided, a secure random key is generated.
    The new key must be at least 32 characters.

    Every sensitive value must decrypt under the current key before anything
    is changed. Values and the master key are committed in one transaction,
    and only then does the working key switch. Old keys are not stored.
    """
    service = get_settings_service()

    success, message, new_key = await service.rotate_secret_key(body.new_secret_key, session=db)

    if not success:
        raise HTTPException(status_code=409, detail=message)

    await log_event(
        event_type="settings.secret_key_rotated",
        summary="Secret key rotated and sensitive config re-encrypted",
        resource_type="settings",
        details={"auto_generated": new_key is not None},
    )

    return SecretKeyRotateResponse(
        success=True,
        message=message,
        new_secret_key=new_key,
    )


@router.get("/", response_model=SettingsOut)
async def get_settings(
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Return current settings (env defaults merged with DB overrides)."""
    service = get_settings_service()
    return await service.get_settings(session=db)


@router.put("/", response_model=SettingsOut)
async def put_settings(
    body: SettingsUpdate,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Update settings and persist to database."""
    service = get_settings_service()

    incoming = body.model_dump(exclude_none=True, exclude_unset=True)
    if not incoming:
        raise BadRequestError("No settings provided")

    settings_out = await service.update_settings(incoming, session=db)

    await log_event(
        event_type="settings.updated",
        summary=f"Settings updated: {', '.join(incoming.keys())}",
        resource_type="settings",
        details={"keys_updated": list(incoming.keys())},
    )

    # Invalidate cached target instances when target config changes
    if "plex_host" in incoming or "plex_token" in incoming:
        TargetService.reset()
    if (
        "jellyfin_server_url" in incoming
        or "jellyfin_api_key" in incoming
        or "jellyfin_user_id" in incoming
    ):
        TargetService.reset()
    if "ytmusic_auth" in incoming:
        invalidate_ytmusic_auth_cache()

    return settings_out
