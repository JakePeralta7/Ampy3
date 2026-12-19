"""Settings endpoints for runtime configuration."""

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.app.api.deps import CurrentUserDep, DbSession, SettingsDep
from src.app.api.presenters.settings import settings_out
from src.app.core.errors import BadRequestError
from src.app.core.startup import resolve_configured, verify_setup_token
from src.app.schemas.settings import SettingsOut, SettingsUpdate
from src.app.services import get_settings_service
from src.app.services.audit import log_event
from src.app.services.rate_limit import check_rate_limit, request_client_ip
from src.app.services.target import TargetService
from src.app.services.websocket_manager import get_websocket_manager
from src.app.services.ytauth import invalidate_ytmusic_auth_cache

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["settings"])


# ── Setup Endpoint (First Boot) ──────────────────────────────────────────


class SetupRequest(BaseModel):
    """Setup wizard initial configuration."""

    secret_key: str = Field(max_length=512)  # Required, ≥32 chars (checked in handler)
    require_auth: bool
    # One-time per-boot bootstrap token (printed to the server log at
    # unconfigured startup). May also be sent as X-Setup-Token header.
    setup_token: str | None = Field(default=None, max_length=512)


class SetupResponse(BaseModel):
    """Setup completion response."""

    success: bool
    message: str


class SetupStatusResponse(BaseModel):
    """Minimal public setup-state probe (row existence only, no secret material)."""

    secret_key_set: bool


@router.get("/setup-status", response_model=SetupStatusResponse)
async def get_setup_status(request: Request, settings_dep: SettingsDep):
    """Report whether initial setup has completed, to unauthenticated callers.

    This is the one settings fact the SPA needs before it has a session:
    while unconfigured every other ``/api`` route (including the full
    settings GET) is denied, so the fresh-boot redirect to ``/setup`` cannot
    be driven from it. ``resolve_configured`` reads the verdict the lifespan
    recorded on ``app.state`` from secret_key *row existence* (never the
    stored value), and the setup POST flips it in-process, so the answer
    tracks setup completion without ever returning secret material. The
    route is public in every state (see ``PUBLIC_PATHS``/the unconfigured
    allowlist in ``main.py``).
    """
    app_state = getattr(getattr(request, "app", None), "state", None)
    return SetupStatusResponse(secret_key_set=resolve_configured(app_state, settings_dep))


@router.post("/setup", response_model=SetupResponse)
async def setup_initial_config(
    body: SetupRequest,
    request: Request,
    db: DbSession,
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

    # Rate-limit bootstrap-token attempts per client IP, fail-closed: this
    # is a pre-auth endpoint and the limiter is part of its brute-force
    # defence (mirrors the Plex PIN creation limit: 10 per 5 minutes).
    await check_rate_limit(
        f"ampy3:ratelimit:setup:{request_client_ip(request)}",
        window_seconds=300,
        max_attempts=10,
        fail_closed=True,
    )

    candidate_token = request.headers.get("x-setup-token") or body.setup_token
    if not verify_setup_token(candidate_token):
        raise HTTPException(
            status_code=401,
            detail=(
                "Invalid or missing setup token. Provide the token printed "
                "in the server log at startup."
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

    # Setup completion is a system event with no actor (it happens
    # pre-auth); it stays visible in the audit list via SYSTEM_EVENT_TYPES.
    await log_event(
        "settings.setup_completed",
        "Initial setup completed",
        resource_type="settings",
        details={"require_auth": body.require_auth},
        actor_user_id=None,
    )

    return SetupResponse(success=True, message=message)


# ── Settings Endpoints ──────────────────────────────────────────────────


class SecretKeyRotateRequest(BaseModel):
    """Request to rotate the secret key."""

    new_secret_key: str | None = Field(
        default=None, max_length=512
    )  # If not provided, auto-generate


class SecretKeyRotateResponse(BaseModel):
    """Response after rotating the secret key."""

    success: bool
    message: str
    new_secret_key: str | None = None  # Only returned when auto-generated


@router.post("/rotate-secret-key", response_model=SecretKeyRotateResponse)
async def rotate_secret_key(
    body: SecretKeyRotateRequest,
    request: Request,
    db: DbSession,
    _user: CurrentUserDep,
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

    # The signing key changed: every session cookie signature and CSRF
    # token minted under the old key is now invalid. Close all live
    # sockets (best-effort) and issue a fresh CSRF token signed under
    # the new key on this response. The response also carries
    # Cache-Control: no-store (it may contain a new secret key).
    try:
        await get_websocket_manager().close_all(code=4001, reason="Secret key rotated")
    except Exception:
        logger.warning("Failed to close WebSockets on secret rotation", exc_info=True)

    from src.app.auth.csrf import set_csrf_cookie
    from src.app.auth.router import _cookie_secure

    payload = SecretKeyRotateResponse(
        success=True,
        message=message,
        new_secret_key=new_key,
    ).model_dump()
    resp = JSONResponse(content=payload, headers={"Cache-Control": "no-store"})
    set_csrf_cookie(resp, request, secure=_cookie_secure(request))
    return resp


@router.get("/", response_model=SettingsOut)
async def get_settings(
    db: DbSession,
    _user: CurrentUserDep,
):
    """Return current settings (env defaults merged with DB overrides)."""
    service = get_settings_service()
    return settings_out(await service.get_settings(session=db))


def _touches_target_config(incoming: Mapping[str, Any]) -> bool:
    """Whether *incoming* carries any registered factory's config keys.

    Derived from factory metadata so a new target's settings writes
    invalidate cached target instances with no edit here.
    """
    import src.app.core.targets  # noqa: F401 — trigger factory registration
    from src.app.core.targets.registry import TargetRegistry

    target_keys = {
        key for target in TargetRegistry.list_target_metadata() for key in target["required_keys"]
    }
    return bool(set(incoming) & target_keys)


@router.put("/", response_model=SettingsOut)
async def put_settings(
    body: SettingsUpdate,
    db: DbSession,
    _user: CurrentUserDep,
):
    """Update settings and persist to database."""
    service = get_settings_service()

    # Keep explicit JSON null for write-only secrets (null clears the stored
    # secret); omitted fields are excluded by exclude_unset. Non-sensitive
    # nulls are treated as omitted by the service layer.
    incoming = body.model_dump(exclude_unset=True)
    if not incoming:
        raise BadRequestError("No settings provided")

    snapshot = await service.update_settings(incoming, session=db)

    await log_event(
        event_type="settings.updated",
        summary=f"Settings updated: {', '.join(incoming.keys())}",
        resource_type="settings",
        details={"keys_updated": list(incoming.keys())},
    )

    # Invalidate cached target instances when target config changes
    if _touches_target_config(incoming):
        TargetService.reset()
    if "ytmusic_auth" in incoming:
        invalidate_ytmusic_auth_cache()

    return settings_out(snapshot)
