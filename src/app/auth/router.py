"""Plex SSO authentication routes.

Implements the PIN-based forwarding flow documented at
https://forums.plex.tv/t/authenticating-with-plex/609370
"""

import logging
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from src.app.auth.dependencies import SESSION_COOKIE, get_current_user
from src.app.auth.tokens import create_session, destroy_session
from src.app.core.trusted_proxies import forwarded_proto, is_trusted_proxy
from src.app.core.urls import InvalidServerUrlError, validate_server_url
from src.app.db import AsyncSessionLocal
from src.app.models import Config
from src.app.services.audit import log_event
from src.app.services.crypto import decrypt_token, encrypt_token, get_session_signing_key
from src.app.services.valkey import RATE_LIMIT_SCRIPT, ValkeyService
from src.app.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

PLEX_TV_API = "https://plex.tv/api/v2"
PLEX_AUTH_URL = "https://app.plex.tv/auth"

_client_id_cache: str | None = None


async def _get_client_id() -> str:
    """Return a stable Plex client identifier (persisted in the config table)."""
    global _client_id_cache  # noqa: PLW0603
    if _client_id_cache:
        return _client_id_cache

    async with AsyncSessionLocal() as session:
        from sqlalchemy import select

        row = (
            await session.execute(select(Config).where(Config.key == "plex_client_id"))
        ).scalar_one_or_none()

        if row:
            _client_id_cache = row.value
            return _client_id_cache

        new_id = str(uuid.uuid4())
        session.add(Config(key="plex_client_id", value=new_id))
        await session.commit()
        _client_id_cache = new_id
        return new_id


async def _get_owner_id() -> str | None:
    """Return the stored owner plex_user_id, or ``None`` if unregistered."""
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select

        row = (
            await session.execute(select(Config).where(Config.key == "owner_plex_user_id"))
        ).scalar_one_or_none()
        return row.value if row else None


async def _try_register_owner(plex_user_id: str, auth_token: str) -> bool:
    """Atomically claim the owner role; return False if another user won.

    ``config.key`` is a primary key, so two simultaneous first logins cannot
    both insert ``owner_plex_user_id``. The loser gets an IntegrityError and
    re-reads the stored owner instead of trusting its own read-then-write.
    """
    async with AsyncSessionLocal() as session:
        session.add(Config(key="owner_plex_user_id", value=plex_user_id))
        session.add(Config(key="owner_plex_token", value=encrypt_token(auth_token)))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def get_owner_plex_token() -> str | None:
    """Return the owner's Plex token, or ``None`` if not stored."""
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select

        row = (
            await session.execute(select(Config).where(Config.key == "owner_plex_token"))
        ).scalar_one_or_none()
        return decrypt_token(row.value) if row else None


async def get_plex_server_url() -> str | None:
    """Return the configured Plex Media Server URL, or ``None``."""
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select

        row = (
            await session.execute(select(Config).where(Config.key == "plex_server_url"))
        ).scalar_one_or_none()
        return row.value if row else None


def _cookie_secure(request: Request | None = None) -> bool:
    """Cookies must use the Secure flag in production or behind a trusted HTTPS proxy.

    Secure is also required whenever auth is on or the public app URL is
    https, regardless of environment label casing (app_env is normalized
    at settings load; the lower() here keeps monkeypatched values honest).
    """
    if str(settings.app_env).lower() == "production":
        return True
    if settings.require_auth:
        return True
    if str(settings.app_url or "").lower().startswith("https://"):
        return True
    if request:
        proto = forwarded_proto(
            request.client.host if request.client else None,
            request.headers.get("x-forwarded-proto"),
            behind_proxy=settings.behind_proxy,
            trusted_proxies=settings.trusted_proxies,
        )
        return proto == "https"
    return False


async def _verify_resource_identity(
    server_url: str, client_identifier: str, access_token: str
) -> tuple[bool, str | None]:
    """Whether *server_url* is the Plex server identified by *client_identifier*.

    Probes the root endpoint of *server_url* and compares the returned
    ``machineIdentifier`` to the resource's ``clientIdentifier``. This binds a
    discovered token to the *actual* reachable server, so reverse-proxy /
    custom-DNS / localhost setups are allowed while an arbitrary destination
    fails.

    Returns ``(matched, reason)``; *reason* is only set when the check fails.
    """
    if not client_identifier:
        return False, "missing client identifier"
    machine_id, error = await _fetch_machine_identifier(server_url, access_token)
    if machine_id is None:
        return False, error or "server did not report a machineIdentifier"
    if machine_id != client_identifier:
        return False, f"machineIdentifier mismatch (got: {machine_id})"
    return True, None


async def _fetch_machine_identifier(
    server_url: str, access_token: str
) -> tuple[str | None, str | None]:
    """Return the Plex ``machineIdentifier`` advertised at *server_url*, and error reason if any.

    Calls GET / on the Plex server and parses the XML root element.
    Requires the access_token to authenticate the request.

    Returns: (machine_id, error_reason) where machine_id is None if unreachable/failed.
    """
    url = server_url.rstrip("/")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None, "invalid server URL"
        origin = (parsed.scheme, parsed.hostname.lower(), parsed.port)

        # Follow redirects manually: httpx would attach X-Plex-Token to every
        # hop, including redirects to a different origin.
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            for _ in range(6):
                resp = await client.get(url, headers={"X-Plex-Token": access_token})
                location = resp.headers.get("location")
                if resp.status_code in (301, 302, 303, 307, 308) and location:
                    next_url = urljoin(url, location)
                    next_parsed = urlsplit(next_url)
                    next_origin = (
                        next_parsed.scheme,
                        (next_parsed.hostname or "").lower(),
                        next_parsed.port,
                    )
                    if next_parsed.scheme not in ("http", "https") or next_origin != origin:
                        return None, "cross-origin redirect blocked"
                    url = next_url
                    continue

                resp.raise_for_status()
                root = ET.fromstring(resp.text)
                machine_id = root.get("machineIdentifier", "")
                return (machine_id or None, None)
        return None, "too many redirects"
    except Exception as exc:
        exc_name = type(exc).__name__
        return (None, f"{exc_name}: {str(exc)}")


# ── Schemas ───────────────────────────────────────────────────────────


class PlexResourceConnection(BaseModel):
    uri: str
    local: bool = False
    relay: bool = False
    status: int = 0


class PlexResource(BaseModel):
    name: str
    client_identifier: str
    connections: list[PlexResourceConnection]
    owned: bool = False
    product: str = ""
    product_version: str = ""


class PlexResourcesResponse(BaseModel):
    servers: list[PlexResource]


# ── Routes ──────────────────────────────────────────────────────────────


@router.get("/plex/login")
async def plex_login(request: Request):
    """Begin Plex OAuth: create a PIN and redirect the user to plex.tv.

    Rate-limited to prevent PIN enumeration attacks: max 10 PIN requests per IP per 5 minutes.

    Accepts `?setup=true` query parameter to indicate this is part of initial setup.
    """
    if not settings.require_auth:
        return RedirectResponse("/")

    # Check if this is a setup flow
    setup_mode = request.query_params.get("setup") == "true"

    # Rate-limit PIN generation attempts per client IP
    # Only trust X-Forwarded-For when behind a configured reverse proxy
    # AND the request comes from a trusted proxy IP. Without BEHIND_PROXY
    # every client behind the proxy shares the proxy's IP — and therefore
    # one rate-limit bucket.
    client_ip = request.client.host if request.client else "unknown"
    if (
        settings.behind_proxy
        and request.client
        and is_trusted_proxy(request.client.host, settings.trusted_proxies)
    ):
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            # Take the first IP in the chain (original client)
            client_ip = forwarded_for.split(",")[0].strip()
    rate_limit_key = f"ampy3:pin-attempts:{client_ip}"
    rate_limit_window = 300  # 5 minutes
    max_attempts = 10

    try:
        # Async client: this runs in the event loop, a blocking call would
        # stall the whole worker. INCR + EXPIRE run as one Lua script so the
        # counter can never end up without a TTL.
        valkey_client = ValkeyService.get_instance()
        attempt_count = await valkey_client.eval(
            RATE_LIMIT_SCRIPT, 1, rate_limit_key, rate_limit_window
        )

        if attempt_count > max_attempts:
            logger.warning(
                f"PIN generation rate limit exceeded for IP {client_ip}: {attempt_count} attempts"
            )
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many PIN requests. Try again in 5 minutes."},
            )
    except Exception as e:
        logger.error(f"Rate limit check failed: {e}")
        # Fail closed: an outage must not silently turn off brute-force
        # protection on the PIN endpoint.
        return JSONResponse(
            status_code=503,
            content={"detail": "Rate limiter unavailable. Try again shortly."},
        )

    client_id = await _get_client_id()

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"{PLEX_TV_API}/pins",
            params={"strong": "true"},
            headers={
                "Accept": "application/json",
                "X-Plex-Client-Identifier": client_id,
                "X-Plex-Product": "Ampy3",
            },
        )
        resp.raise_for_status()
        pin = resp.json()

    pin_id = pin["id"]
    pin_code = pin["code"]

    base = settings.app_url.rstrip("/")
    forward_url = f"{base}/api/auth/plex/callback"

    auth_url = (
        f"{PLEX_AUTH_URL}#?"
        f"clientID={client_id}&"
        f"code={pin_code}&"
        f"forwardUrl={forward_url}&"
        f"context%5Bdevice%5D%5Bproduct%5D=Ampy3"
    )

    resp = RedirectResponse(auth_url)
    resp.set_cookie(
        "plex_pin_data",
        f"{pin_id}:{pin_code}",
        max_age=300,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="lax",
        path="/",
    )
    # Store setup mode in a cookie to preserve it through the OAuth flow
    if setup_mode:
        resp.set_cookie(
            "plex_setup_mode",
            "true",
            max_age=300,
            httponly=True,
            secure=_cookie_secure(request),
            samesite="lax",
            path="/",
        )
    return resp


@router.get("/plex/callback")
async def plex_callback(
    request: Request,
):
    """Handle the OAuth callback from plex.tv."""
    if not settings.require_auth:
        return RedirectResponse("/")

    # Check if this is a setup flow
    setup_mode = request.cookies.get("plex_setup_mode") == "true"

    # ── 1. Retrieve the PIN credentials from the temporary cookie ──────
    pin_data = request.cookies.get("plex_pin_data") if request else None
    if not pin_data:
        return RedirectResponse("/login?error=missing_pin")

    def _fail(reason: str) -> RedirectResponse:
        resp = RedirectResponse(f"/login?error={reason}")
        resp.delete_cookie("plex_pin_data", path="/")
        resp.delete_cookie("plex_setup_mode", path="/")
        return resp

    try:
        pin_id_str, pin_code = pin_data.split(":", 1)
        pin_id = int(pin_id_str)
    except ValueError, TypeError:
        return _fail("invalid_pin")

    # ── 2. Exchange the PIN for the user's access token ───────────────
    client_id = await _get_client_id()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{PLEX_TV_API}/pins/{pin_id}",
                params={"code": pin_code},
                headers={
                    "Accept": "application/json",
                    "X-Plex-Client-Identifier": client_id,
                    "X-Plex-Product": "Ampy3",
                },
            )
            resp.raise_for_status()
            pin = resp.json()
            # The pin must have been issued to *this* app instance. A pin
            # belonging to a different client identifier is never exchanged.
            if pin.get("clientIdentifier") != client_id:
                logger.warning(
                    "PIN client mismatch (ours=%s, pin=%s)",
                    client_id,
                    pin.get("clientIdentifier"),
                )
                return _fail("pin_mismatch")
            auth_token = pin.get("authToken")
    except Exception:
        logger.exception("Failed to exchange Plex PIN")
        return _fail("token_exchange_failed")

    if not auth_token:
        return _fail("auth_failed")

    # ── 3. Fetch user profile ─────────────────────────────────────────
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{PLEX_TV_API}/user",
                headers={
                    "Accept": "application/json",
                    "X-Plex-Token": auth_token,
                },
            )
            resp.raise_for_status()
            user_data = resp.json()
    except Exception:
        logger.exception("Failed to fetch Plex user profile")
        return _fail("profile_fetch_failed")

    plex_user_id = str(user_data.get("id", ""))
    username = user_data.get("username", "")
    email = user_data.get("email")
    thumb = user_data.get("thumb")

    # ── 4. Owner check (first user = owner) ───────────────────────────
    owner_id = await _get_owner_id()

    if owner_id is None:
        # First user — claim the owner role atomically. A concurrent login may
        # win the race; in that case re-read the stored owner before deciding.
        if await _try_register_owner(plex_user_id, auth_token):
            owner_id = plex_user_id
            logger.info("Owner registered: %s (%s)", username, plex_user_id)
            await log_event(
                "owner_registered",
                f"Owner registered: {username} (plex_user_id={plex_user_id})",
                resource_type="user",
                resource_id=plex_user_id,
            )
        else:
            owner_id = await _get_owner_id()

    if owner_id != plex_user_id:
        logger.warning("Rejected login from non-owner: %s (%s)", username, plex_user_id)
        await log_event(
            "login_rejected",
            f"Login rejected: {username} (plex_user_id={plex_user_id}) is not the owner",
            resource_type="user",
            resource_id=plex_user_id,
        )
        return _fail("not_authorized")

    # ── 5. Create server-side session ─────────────────────────────────
    user_profile = {
        "plex_user_id": plex_user_id,
        "username": username,
        "email": email,
        "thumb": thumb,
    }
    cookie_value = await create_session(
        user_data=user_profile,
        plex_token=auth_token,
        secret=get_session_signing_key(),
        ttl_hours=settings.session_ttl_hours,
    )

    # Determine redirect target
    redirect_target = "/setup?step=target" if setup_mode else "/"

    resp = RedirectResponse(redirect_target)
    resp.set_cookie(
        SESSION_COOKIE,
        cookie_value,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="lax",
        path="/",
    )
    # Clear the temporary cookies
    resp.delete_cookie("plex_pin_data", path="/")
    resp.delete_cookie("plex_setup_mode", path="/")

    logger.info("User logged in: %s (%s)", username, plex_user_id)
    await log_event(
        "login",
        f"Login: {username} (plex_user_id={plex_user_id})",
        resource_type="user",
        resource_id=plex_user_id,
    )
    return resp


@router.get("/plex/resources", response_model=PlexResourcesResponse)
async def plex_resources(
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Discover the authenticated user's Plex Media Servers.

    Calls the Plex.tv resources API to list servers the user has access to.
    """
    plex_token = user.get("plex_token", "")
    if not plex_token:
        raise HTTPException(status_code=400, detail="No Plex token available")

    client_id = await _get_client_id()

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"{PLEX_TV_API}/resources",
            headers={
                "Accept": "application/json",
                "X-Plex-Token": plex_token,
                "X-Plex-Client-Identifier": client_id,
            },
        )
        resp.raise_for_status()
        raw = resp.json()

    servers = []
    for r in raw or []:
        if r.get("product") != "Plex Media Server":
            continue
        connections = [
            PlexResourceConnection(
                uri=c["uri"],
                local=c.get("local", False),
                relay=c.get("relay", False),
                status=c.get("status", 0),
            )
            for c in r.get("connections", [])
        ]
        if not connections:
            continue
        servers.append(
            PlexResource(
                name=r.get("name", ""),
                client_identifier=r.get("clientIdentifier", ""),
                connections=connections,
                owned=r.get("owned", True),
                product=r.get("product", ""),
                product_version=r.get("productVersion", ""),
            )
        )

    return PlexResourcesResponse(servers=servers)


class PlexSetupRequest(BaseModel):
    server_url: str
    client_identifier: str


@router.post("/plex/setup")
async def plex_setup(
    body: PlexSetupRequest,
    user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Configure the Plex target from a discovered server.

    Saves the selected server URL and token so the PlexTarget factory
    can connect without manual configuration.
    """
    server_url = body.server_url.strip().rstrip("/")
    client_identifier = body.client_identifier.strip()

    if not server_url or not client_identifier:
        raise HTTPException(status_code=400, detail="server_url and client_identifier are required")

    # Reject malformed URLs before any network interaction.
    try:
        validate_server_url(server_url, field="server_url")
    except InvalidServerUrlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Re-fetch Plex resources using the user's token to get the access_token
    # for the selected server (never accept token from client).
    plex_token = user.get("plex_token", "")
    if not plex_token:
        raise HTTPException(status_code=400, detail="No Plex token available")

    client_id = await _get_client_id()

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"{PLEX_TV_API}/resources",
            headers={
                "Accept": "application/json",
                "X-Plex-Token": plex_token,
                "X-Plex-Client-Identifier": client_id,
            },
        )
        resp.raise_for_status()
        raw = resp.json()

    # Find the selected server by client_identifier
    access_token = None
    resource_connections: list[dict[str, Any]] = []
    for r in raw or []:
        if r.get("clientIdentifier") == client_identifier:
            access_token = r.get("accessToken", "")
            resource_connections = r.get("connections", [])
            break

    if not access_token:
        raise HTTPException(status_code=404, detail="Selected Plex server not found")

    # Bind the submitted URL to the actual Plex server: any hostname works
    # (reverse proxy, custom DNS, localhost), but /identity must identify this
    # exact server. A discovered credential is never combined with a server
    # that does not answer as the selected one.
    #
    # Try the user's selected URL first, then fall back to other advertised
    # URLs if it fails (e.g., private IP unreachable from backend).
    urls_to_try = [server_url]
    for conn in resource_connections:
        conn_uri = conn.get("uri", "").rstrip("/")
        if conn_uri and conn_uri != server_url:
            urls_to_try.append(conn_uri)

    logger.info(
        f"Plex setup: attempting to verify server {client_identifier} "
        f"against {len(urls_to_try)} URL(s): {urls_to_try}"
    )

    working_url = None
    for i, url in enumerate(urls_to_try, 1):
        matched, error = await _verify_resource_identity(url, client_identifier, access_token)
        if matched:
            working_url = url
            logger.info(
                f"Plex server verified at URL {i}/{len(urls_to_try)}: {url} "
                f"(machineIdentifier: {client_identifier})"
            )
            break
        logger.warning(f"Plex setup URL {i}/{len(urls_to_try)} failed for {url}: {error}")

    if not working_url:
        advertised = ", ".join(c.get("uri", "") for c in resource_connections if c.get("uri"))
        hint = f" Advertised: {advertised}" if advertised else ""
        error_detail = (
            f"server_url does not resolve to the selected Plex server "
            f"(expected machineIdentifier {client_identifier}).{hint}"
        )
        logger.error(f"Plex setup failed: {error_detail}")
        raise HTTPException(status_code=400, detail=error_detail)

    # Use the verified working URL instead of the user's selection
    server_url = working_url

    async with AsyncSessionLocal() as session:
        from sqlalchemy import select

        for key, value in [("plex_host", server_url), ("plex_token", encrypt_token(access_token))]:
            stmt = select(Config).where(Config.key == key)
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row:
                row.value = value
                row.updated_at = datetime.now(UTC)
            else:
                session.add(Config(key=key, value=value, updated_at=datetime.now(UTC)))

        await session.commit()

    from src.app.services.target import TargetService

    TargetService.reset()

    await log_event(
        "plex_target_configured",
        f"Plex target configured via SSO setup: {server_url}",
        resource_type="target",
        resource_id="Plex",
    )

    return {"status": "ok"}


@router.get("/me")
async def auth_me(user: dict[str, Any] = Depends(get_current_user)):  # noqa: B008
    """Return the current authenticated user."""
    return {
        "plex_user_id": user["plex_user_id"],
        "username": user["username"],
        "email": user.get("email"),
        "thumb": user.get("thumb"),
        "require_auth": settings.require_auth,
    }


@router.post("/logout")
async def auth_logout(user: dict[str, Any] = Depends(get_current_user)):  # noqa: B008
    """Revoke the session server-side and clear the cookie."""
    session_id = user.get("session_id")
    if session_id:
        await destroy_session(session_id)

    await log_event(
        "logout",
        f"Logout: {user.get('username', 'unknown')}",
        resource_type="user",
        resource_id=user.get("plex_user_id"),
    )
    resp = JSONResponse({"status": "ok"})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp
