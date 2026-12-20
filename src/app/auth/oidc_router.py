"""OIDC single sign-on routes (optional second sign-in for the single owner).

The authorization-code flow, PKCE, signed state cookie and id_token checks
live in ``src.app.auth.oidc``; the owner claim/verify logic lives next to
the Plex owner helpers in ``src.app.auth.router``. When OIDC is disabled or
not fully configured these routes answer without any outbound provider call.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from src.app.auth.csrf import set_session_cookie
from src.app.auth.oidc import (
    OIDC_STATE_COOKIE,
    STATE_MAX_AGE_SECONDS,
    InvalidIdTokenError,
    OidcDiscoveryError,
    OidcTokenError,
    build_authorize_url,
    decode_state_cookie,
    encode_state_cookie,
    exchange_code,
    fetch_discovery,
    groups_allowed,
    merge_userinfo,
    new_pkce_pair,
    oidc_owner_identity,
    validate_id_token,
)
from src.app.auth.router import _cookie_secure, claim_or_verify_oidc_owner
from src.app.auth.tokens import create_session
from src.app.core.problems import problem_response
from src.app.schemas.auth import OidcConfigResponse
from src.app.services.audit import log_event
from src.app.services.crypto import get_oidc_state_signing_key, get_session_signing_key
from src.app.settings_context import current_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/oidc", tags=["auth"])


def _validate_next(raw: str | None) -> str:
    """Accept only an absolute local path; default to ``/`` otherwise."""
    if not raw:
        return "/"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return "/"
    if "\\" in raw:
        return "/"
    if not raw.startswith("/") or raw.startswith("//"):
        return "/"
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return "/"
    if parsed.scheme or parsed.netloc:
        return "/"
    path = parsed.path
    if path == "/login" or path.startswith("/login/"):
        return "/"
    if path.startswith("/api/auth/oidc"):
        return "/"
    return raw


def _state_matches(expected: Any, presented: str | None) -> bool:
    if not isinstance(expected, str) or not expected:
        return False
    if not isinstance(presented, str) or not presented:
        return False
    try:
        return secrets.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))
    except TypeError, UnicodeEncodeError, ValueError:
        return False


def _fail(reason: str) -> RedirectResponse:
    resp = RedirectResponse(f"/login?error={reason}")
    resp.delete_cookie(OIDC_STATE_COOKIE, path="/")
    return resp


def _json_fail(request: Request, status_code: int, detail: str) -> JSONResponse:
    resp = problem_response(request, status=status_code, detail=detail)
    resp.delete_cookie(OIDC_STATE_COOKIE, path="/")
    return resp


def _clear_state_cookie(response: Response) -> None:
    response.delete_cookie(OIDC_STATE_COOKIE, path="/")


def _display_name(claims: dict[str, Any], subject: str) -> str:
    for key in ("preferred_username", "name", "email"):
        value = claims.get(key)
        if isinstance(value, str) and value:
            return value
    return subject


@router.get("/config", response_model=OidcConfigResponse)
async def oidc_config() -> dict[str, bool]:
    """Public probe so the login page knows whether to show the SSO action."""
    return {"enabled": bool(current_settings().oidc_configured)}


@router.get(
    "/login",
    status_code=302,
    response_class=RedirectResponse,
    responses={
        307: {"description": "Redirect to / when authentication is disabled"},
        404: {"description": "OIDC is not configured"},
        502: {"description": "OIDC provider unavailable"},
        503: {"description": "OIDC sign-in unavailable"},
    },
)
async def oidc_login(request: Request) -> Response:
    """Begin the OIDC authorization-code flow with PKCE S256."""
    settings = current_settings()
    if not settings.require_auth:
        return RedirectResponse("/")
    if not settings.oidc_configured:
        return problem_response(request, status=404, detail="OIDC is not configured")
    try:
        state_key = get_oidc_state_signing_key()
    except RuntimeError:
        logger.warning("OIDC login refused: instance has no secret key configured")
        return problem_response(request, status=503, detail="OIDC sign-in unavailable")

    try:
        doc = await fetch_discovery(settings.oidc_issuer_url)
    except Exception as exc:  # noqa: BLE001 - fail closed, log only the error type
        logger.warning("OIDC discovery failed: %s", type(exc).__name__)
        return problem_response(request, status=502, detail="OIDC provider unavailable")

    verifier, challenge = new_pkce_pair()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    next_path = _validate_next(request.query_params.get("next"))
    state_cookie = encode_state_cookie(
        {"state": state, "verifier": verifier, "nonce": nonce, "next": next_path},
        state_key,
        now=time.time(),
    )
    authorize_url = build_authorize_url(
        doc,
        client_id=settings.oidc_client_id,
        redirect_uri=settings.oidc_redirect_uri,
        state=state,
        nonce=nonce,
        challenge=challenge,
    )
    resp = RedirectResponse(authorize_url, status_code=302)
    resp.set_cookie(
        OIDC_STATE_COOKIE,
        state_cookie,
        max_age=STATE_MAX_AGE_SECONDS,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="lax",
        path="/",
    )
    return resp


@router.get(
    "/callback",
    status_code=307,
    response_class=RedirectResponse,
    responses={404: {"description": "OIDC is not configured"}},
)
async def oidc_callback(request: Request) -> Response:
    """Handle the provider callback, bind the single owner, create a session."""
    settings = current_settings()
    if not settings.require_auth:
        resp = RedirectResponse("/")
        _clear_state_cookie(resp)
        return resp
    if not settings.oidc_configured:
        return _json_fail(request, 404, "OIDC is not configured")

    state_param = request.query_params.get("state")
    raw_state = request.cookies.get(OIDC_STATE_COOKIE)
    if not raw_state or not state_param:
        return _fail("oidc_invalid_state")
    try:
        state_key = get_oidc_state_signing_key()
    except RuntimeError:
        return _fail("oidc_invalid_state")
    payload = decode_state_cookie(raw_state, state_key, now=time.time())
    if payload is None:
        return _fail("oidc_invalid_state")
    if not _state_matches(payload.get("state"), state_param):
        return _fail("oidc_invalid_state")
    verifier = payload.get("verifier")
    nonce = payload.get("nonce")
    if not isinstance(verifier, str) or not verifier:
        return _fail("oidc_invalid_state")
    if not isinstance(nonce, str) or not nonce:
        return _fail("oidc_invalid_state")
    stored_next = payload.get("next")
    next_path = _validate_next(stored_next if isinstance(stored_next, str) else None)

    if request.query_params.get("error"):
        logger.warning("OIDC provider returned an authorization error")
        return _fail("oidc_failed")
    code = request.query_params.get("code")
    if not code:
        return _fail("oidc_failed")

    try:
        doc = await fetch_discovery(settings.oidc_issuer_url)
        token_data = await exchange_code(
            doc,
            code=code,
            code_verifier=verifier,
            redirect_uri=settings.oidc_redirect_uri,
            client_id=settings.oidc_client_id,
            client_secret=settings.oidc_client_secret,
        )
        raw_id_token = token_data.get("id_token")
        if not isinstance(raw_id_token, str) or not raw_id_token:
            raise InvalidIdTokenError("token response has no id_token")
        claims = await validate_id_token(
            raw_id_token,
            doc,
            nonce=nonce,
            client_id=settings.oidc_client_id,
            now=time.time(),
        )
    except (OidcDiscoveryError, OidcTokenError, InvalidIdTokenError) as exc:
        logger.warning("OIDC provider flow failed: %s", type(exc).__name__)
        return _fail("oidc_failed")

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        return _fail("oidc_failed")

    # Allowed-groups gate reads validated id_token claims only and runs before
    # userinfo is fetched/merged or any owner state is touched.
    if not groups_allowed(claims, settings.oidc_allowed_groups):
        identity = oidc_owner_identity(doc.issuer, subject)
        logger.warning("Rejected OIDC login: subject not in an allowed group")
        await log_event(
            "login_rejected",
            "Login rejected: OIDC subject is not in an allowed group",
            resource_type="user",
            resource_id=identity,
        )
        return _fail("oidc_not_authorized")

    access_token = token_data.get("access_token")
    try:
        claims = await merge_userinfo(
            doc,
            claims,
            access_token if isinstance(access_token, str) else None,
        )
    except (OidcDiscoveryError, OidcTokenError, InvalidIdTokenError) as exc:
        logger.warning("OIDC userinfo failed: %s", type(exc).__name__)
        return _fail("oidc_failed")

    display_name = _display_name(claims, subject)
    email = claims.get("email")
    email = email if isinstance(email, str) else None
    thumb = claims.get("picture")
    thumb = thumb if isinstance(thumb, str) else None

    owner_id, newly_registered = await claim_or_verify_oidc_owner(doc.issuer, subject)
    if newly_registered and owner_id is not None:
        logger.info("Owner registered: %s (%s)", display_name, owner_id)
        await log_event(
            "owner_registered",
            f"Owner registered: {display_name} (plex_user_id={owner_id})",
            resource_type="user",
            resource_id=owner_id,
        )
    if owner_id is None:
        identity = oidc_owner_identity(doc.issuer, subject)
        logger.warning("Rejected login from non-owner OIDC identity: %s", identity)
        await log_event(
            "login_rejected",
            f"Login rejected: OIDC identity {identity} is not the owner",
            resource_type="user",
            resource_id=identity,
        )
        return _fail("oidc_not_authorized")

    user_profile = {
        "plex_user_id": owner_id,
        "username": display_name,
        "email": email,
        "thumb": thumb,
    }
    cookie_value = await create_session(
        user_data=user_profile,
        plex_token="",
        secret=get_session_signing_key(),
        ttl_hours=settings.session_ttl_hours,
    )

    resp = RedirectResponse(next_path)
    set_session_cookie(resp, request, cookie_value, secure=_cookie_secure(request))
    resp.delete_cookie(OIDC_STATE_COOKIE, path="/")

    logger.info("User logged in: %s (%s)", display_name, owner_id)
    await log_event(
        "login",
        f"Login: {display_name} (plex_user_id={owner_id})",
        resource_type="user",
        resource_id=owner_id,
        actor_user_id=owner_id,
    )
    return resp
