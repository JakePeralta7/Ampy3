"""WebSocket endpoints for real-time sync and pipeline updates."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from fastapi import APIRouter
from fastapi.websockets import WebSocket
from quoin_net import origin_allowed, origin_tuple

from app.auth.dependencies import SESSION_COOKIE
from app.auth.tokens import verify_session
from app.services.audit import log_security_event, set_audit_actor
from app.services.crypto import get_session_signing_key
from app.services.dashboard_protocol import (
    DASHBOARD_HEARTBEAT_TYPE,
    DASHBOARD_SNAPSHOT_TYPE,
    dashboard_envelope,
    utc_now_iso,
)
from app.services.dashboard_realtime import (
    DASHBOARD_HEARTBEAT_SECONDS,
    build_dashboard_snapshot,
)
from app.services.schedule_service import user_owns_schedule
from app.services.websocket_manager import OutboundConnection, get_websocket_manager
from app.settings_context import current_settings
from app.startup import resolve_configured

logger = logging.getLogger(__name__)

# Custom WebSocket close codes (4000-4999 range)
WS_CLOSE_UNAUTHORIZED = 4001
WS_CLOSE_INVALID_SYNC_ID = 4002
WS_CLOSE_FORBIDDEN = 4003
WS_CLOSE_BAD_ORIGIN = 4004
WS_CLOSE_SESSION_EXPIRED = 4005

# How often a long-lived socket re-verifies its session. The connection
# is also hard-capped at the session TTL (see _serve_websocket).
WS_REVALIDATION_INTERVAL_SECONDS = 60

# Optional explicit lifetime cap in seconds overriding the session-TTL
# cap (None = use session TTL). Exists for tests/operators; production
# behaviour is the session TTL documented above.
WS_MAX_CONNECTION_SECONDS: float | None = None

router = APIRouter(tags=["realtime"])


async def _reject(
    websocket: WebSocket,
    code: int,
    reason: str,
    *,
    audit_reason: str | None = None,
    audit_actor: str | None = None,
) -> None:
    """Close a socket with a meaningful close code.

    A close frame can only be delivered *after* the handshake. Closing before
    ``accept()`` makes the ASGI server reject the handshake with a plain HTTP
    403 and the client never sees the close code — the custom codes below
    would be dead letters.
    """
    if audit_reason is not None:
        await log_security_event(
            "security.websocket_rejected",
            f"WebSocket rejected: {audit_reason}",
            resource_type="websocket",
            details={"reason": audit_reason, "code": code},
            actor_user_id=audit_actor,
        )
    try:
        await websocket.accept()
    except Exception as e:
        logger.debug(f"WebSocket accept failed (expected if already closed): {e}")
        return
    try:
        await websocket.close(code=code, reason=reason)
    except Exception as e:
        logger.debug(f"WebSocket close failed: {e}")


def _origin_allowed(websocket: WebSocket) -> bool:
    """Whether the handshake ``Origin`` is an allowed origin for this app.

    Enforced only when auth is on (per the Task-11 ruling): browsers
    always send ``Origin`` on a WebSocket handshake, and a cross-site
    page must not be able to ride the victim's session cookie into a
    socket (CSWSH). Allowed origins are the configured public
    ``app_url`` origin and the same origin the socket was opened
    against (scheme + Host). A missing Origin header means a
    non-browser client, which is not a CSWSH vector, so it is allowed.
    """
    settings = current_settings()
    if not settings.require_auth:
        return True
    headers = getattr(websocket, "headers", None) or {}
    try:
        origin = headers.get("origin")
    except AttributeError:
        return True
    if not origin:
        return True
    if origin_tuple(origin) is None:
        return False

    candidates: list[str] = []
    if settings.app_url:
        candidates.append(settings.app_url)

    url = getattr(websocket, "url", None)
    url_scheme = ""
    if url is not None:
        url_text = str(url)
        url_scheme = url_text.split("://", 1)[0].lower()
        candidates.append(url_text)

    try:
        host = headers.get("host")
    except AttributeError:
        host = None
    if host:
        scheme = "https" if url_scheme in ("wss", "https") else "http"
        candidates.append(f"{scheme}://{host}")

    return origin_allowed(origin, candidates, allow_missing=False)


async def _authenticate(websocket: WebSocket) -> dict[str, Any] | None:
    """Resolve the user behind a WebSocket connection.

    Mirrors :func:`app.auth.dependencies.get_current_user`: when
    ``REQUIRE_AUTH`` is disabled a stub ``local`` user is returned, otherwise
    the session cookie must carry a valid session. Returns ``None`` when the
    connection is not authorized.
    """
    settings = current_settings()
    if not settings.require_auth:
        # Auth-off is a persisted post-setup choice only; an unconfigured
        # instance (no secret_key config row, as recorded on app.state)
        # has no stub identity to offer.
        app_state = getattr(getattr(websocket, "app", None), "state", None)
        if not resolve_configured(app_state, settings):
            return None
        return {
            "plex_user_id": "local",
            "username": "local",
            "email": None,
            "thumb": None,
            "plex_token": "",
        }

    try:
        user = await verify_session(
            websocket.cookies.get(SESSION_COOKIE, ""), get_session_signing_key()
        )
    except Exception:
        return None

    return user or None


async def _dashboard_outbox_writer(
    websocket: WebSocket,
    outbox: OutboundConnection,
    heartbeat_seconds: float,
) -> None:
    """Serialize dashboard sends and emit periodic heartbeats while idle."""
    while True:
        try:
            message = await outbox.next_message(heartbeat_seconds)
        except TimeoutError:
            message = json.dumps(
                dashboard_envelope(
                    DASHBOARD_HEARTBEAT_TYPE,
                    {"server_time": utc_now_iso()},
                )
            )
        if message is None:
            if outbox.overflowed:
                with suppress(Exception):
                    await websocket.close(code=1011, reason="Outbound buffer overflow")
            return
        try:
            await websocket.send_text(message)
        except Exception as exc:
            logger.warning("Failed to send dashboard WebSocket message: %s", type(exc).__name__)
            outbox.close()
            with suppress(Exception):
                await websocket.close()
            return


async def _serve_websocket(
    websocket: WebSocket,
    user: dict[str, Any],
    subscription_type: str,
    *,
    outbox: OutboundConnection | None = None,
    initial_message: Callable[[], Awaitable[str]] | None = None,
    heartbeat_seconds: float | None = None,
) -> None:
    """Accept, register, and keep a socket alive with session revalidation.

    Revalidation is driven by elapsed monotonic time, checked at the top
    of every loop iteration (i.e. after *every* ``receive_text()`` return,
    not only on timeout): a client sending frames more often than the
    interval cannot starve revalidation, and the wait timeout is the
    time remaining until the next revalidation is due rather than a
    fresh interval per frame. Only the due check runs per frame (cheap);
    the DB re-verification happens at most once per interval.
    The connection is also hard-capped at the session TTL so no socket
    outlives the session it was opened under.

    Dashboard connections pass an :class:`OutboundConnection` and an initial
    message factory. The socket is registered before the snapshot is built
    (holding incoming deltas), the snapshot is sent first, then the outbox is
    activated and a single writer task serializes all later deltas/heartbeats.
    """
    manager = get_websocket_manager()
    user_id = user["plex_user_id"]
    heartbeat_interval = (
        DASHBOARD_HEARTBEAT_SECONDS if heartbeat_seconds is None else heartbeat_seconds
    )
    session_cap = max(int(getattr(current_settings(), "session_ttl_hours", 168) or 168) * 3600, 1)
    max_lifetime = WS_MAX_CONNECTION_SECONDS or session_cap
    revalidation_interval = float(WS_REVALIDATION_INTERVAL_SECONDS)
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    last_revalidated_at = started_at
    writer_task: asyncio.Task[None] | None = None
    try:
        await manager.connect(websocket, subscription_type, user_id=user_id, outbox=outbox)
        logger.info(f"Client {user_id} connected to {subscription_type} WebSocket")
        if outbox is not None:
            try:
                initial = await initial_message() if initial_message is not None else None
            except Exception as exc:
                logger.warning(
                    "Failed to build %s snapshot: %s", subscription_type, type(exc).__name__
                )
                await websocket.close(code=1011, reason="Internal error")
                return
            if initial is not None:
                await websocket.send_text(initial)
            outbox.activate()
            writer_task = asyncio.create_task(
                _dashboard_outbox_writer(websocket, outbox, heartbeat_interval),
                name=f"ampy3-{subscription_type}-writer",
            )
        while True:
            now = loop.time()
            if now - last_revalidated_at >= revalidation_interval:
                fresh_user = await _authenticate(websocket)
                last_revalidated_at = loop.time()
                if fresh_user is None or fresh_user.get("plex_user_id") != user_id:
                    await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Unauthorized")
                    break
                now = loop.time()

            elapsed = now - started_at
            remaining = max_lifetime - elapsed
            if remaining <= 0:
                await websocket.close(code=WS_CLOSE_SESSION_EXPIRED, reason="Session expired")
                break
            due_in = revalidation_interval - (now - last_revalidated_at)
            if due_in <= 0:
                continue  # loop top revalidates now that it is due
            timeout = min(due_in, remaining)
            try:
                # Keep the connection alive by listening for messages. In
                # practice clients don't send data on these endpoints,
                # but we keep the socket open and wait.
                await asyncio.wait_for(websocket.receive_text(), timeout=timeout)
            except TimeoutError:
                continue  # loop top: revalidation is now due (or lifetime cap)
    except Exception as e:
        logger.warning(f"WebSocket error in {subscription_type}: {e}")
    finally:
        if writer_task is not None:
            writer_task.cancel()
            with suppress(asyncio.CancelledError):
                await writer_task
        if outbox is not None:
            outbox.close()
        await manager.disconnect(websocket)


@router.websocket("/ws/syncs")
async def websocket_syncs(websocket: WebSocket):
    """WebSocket endpoint for real-time sync updates.

    Clients connect here to receive live updates about sync status changes,
    creation, deletion, and manual triggers.

    Message types sent to clients:
    - sync_updated: A sync's status or fields changed
    - sync_created: A new sync was created
    - sync_deleted: A sync was deleted

    Requires authentication via session cookie.
    """
    if not _origin_allowed(websocket):
        await _reject(websocket, WS_CLOSE_BAD_ORIGIN, "Bad Origin", audit_reason="bad_origin")
        return

    # Extract and validate session before accepting connection
    user = await _authenticate(websocket)

    if not user:
        await _reject(
            websocket,
            WS_CLOSE_UNAUTHORIZED,
            "Unauthorized",
            audit_reason="unauthorized",
        )
        return

    # Audit rows written by anything this connection calls belong to the
    # authenticated user, just as they do for HTTP requests.
    set_audit_actor(user)

    await _serve_websocket(websocket, user, "syncs")


@router.websocket("/ws/pipeline/{sync_id}")
async def websocket_pipeline(websocket: WebSocket, sync_id: str):
    """WebSocket endpoint for real-time pipeline updates.

    Clients connect here to receive live updates about a specific sync's
    pipeline execution, including stage changes and track matching progress.

    Path parameters:
    - sync_id: The UUID of the scheduled sync to monitor

    Message types sent to clients:
    - pipeline_stage_changed: The pipeline moved to a new stage
    - track_matched: A track was matched to a target (progress update)
    - pipeline_error: An error occurred during pipeline execution
    - pipeline_complete: The pipeline finished execution

    Requires authentication via session cookie. Only the sync owner can access.
    """
    if not _origin_allowed(websocket):
        await _reject(websocket, WS_CLOSE_BAD_ORIGIN, "Bad Origin", audit_reason="bad_origin")
        return

    # Extract and validate session before accepting connection
    user = await _authenticate(websocket)

    if not user:
        await _reject(
            websocket,
            WS_CLOSE_UNAUTHORIZED,
            "Unauthorized",
            audit_reason="unauthorized",
        )
        return

    # Audit rows written by anything this connection calls belong to the
    # authenticated user, just as they do for HTTP requests.
    set_audit_actor(user)

    # Verify user owns this sync
    if not sync_id.isdigit():
        await _reject(
            websocket,
            WS_CLOSE_INVALID_SYNC_ID,
            "Invalid sync ID",
            audit_reason="invalid_sync_id",
            audit_actor=user["plex_user_id"],
        )
        return

    sync_id_int = int(sync_id)
    if sync_id_int <= 0:
        await _reject(
            websocket,
            WS_CLOSE_INVALID_SYNC_ID,
            "Invalid sync ID",
            audit_reason="invalid_sync_id",
            audit_actor=user["plex_user_id"],
        )
        return

    if not await user_owns_schedule(sync_id_int, user["plex_user_id"]):
        await _reject(
            websocket,
            WS_CLOSE_FORBIDDEN,
            "Forbidden",
            audit_reason="forbidden",
            audit_actor=user["plex_user_id"],
        )
        return

    await _serve_websocket(websocket, user, f"pipeline_{sync_id}")


@router.websocket("/ws/dashboard")
async def websocket_dashboard(websocket: WebSocket):
    """Owner-scoped realtime dashboard channel (protocol v1).

    On connect the socket receives one complete authoritative
    ``dashboard.snapshot`` envelope containing every schedule for the
    authenticated owner (same shape as ``GET /api/v1/schedules/``) plus the
    sanitized source catalog. Later mutations arrive as owner-only
    ``dashboard.delta`` envelopes (atomic upsert/delete batches) and
    ``dashboard.heartbeat`` envelopes every ~30s.

    Requires authentication via session cookie and the same Origin/CSWSH,
    revalidation, lifetime cap, logout and secret-rotation rules as the other
    realtime endpoints.
    """
    if not _origin_allowed(websocket):
        await _reject(websocket, WS_CLOSE_BAD_ORIGIN, "Bad Origin", audit_reason="bad_origin")
        return

    user = await _authenticate(websocket)
    if not user:
        await _reject(
            websocket,
            WS_CLOSE_UNAUTHORIZED,
            "Unauthorized",
            audit_reason="unauthorized",
        )
        return

    set_audit_actor(user)
    user_id = user["plex_user_id"]
    outbox = OutboundConnection()

    async def _snapshot_message() -> str:
        data = await build_dashboard_snapshot(user_id)
        return json.dumps(dashboard_envelope(DASHBOARD_SNAPSHOT_TYPE, data))

    await _serve_websocket(
        websocket,
        user,
        "dashboard",
        outbox=outbox,
        initial_message=_snapshot_message,
    )
