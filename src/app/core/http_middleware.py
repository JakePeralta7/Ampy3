"""Pure-ASGI HTTP middleware: request-ID correlation, security headers,
body-size cap, RED metrics.

All middlewares here are plain ASGI (no ``BaseHTTPMiddleware`` response
streaming tricks) and only act on ``http`` scopes.

``RequestIdMiddleware`` is registered outermost so every response
carries the correlation header (see its docstring).
``SecurityHeadersMiddleware`` sits just inside it so even the
session middleware's early 401/403 responses and the body-limit 413
carry the headers. ``RequestBodyLimitMiddleware`` buffers the request
body (bounded by the cap itself) and replays it downstream, rejecting
oversized bodies with 413 before authentication or routing run.
``MetricsMiddleware`` sits just inside ``RequestIdMiddleware`` and counts
every HTTP response (see its docstring) with fail-open collection.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.app.core.problems import PROBLEM_CONTENT_TYPE, problem_payload
from src.app.core.trusted_proxies import forwarded_proto
from src.app.log_config import request_id_var
from src.app.metrics import record_http_request
from src.app.settings_context import (
    app_settings,
    bind_settings,
    current_settings,
    reset_settings,
)

logger = logging.getLogger(__name__)

# Report-Only by deliberate ruling (Task 11): the directive set is the
# intended enforcement policy, but shipping it as Report-Only first lets
# us collect violations from real deployments before blocking anything.
# Follow-up to enforce: rename the header to Content-Security-Policy
# (single-flag change here) once Report-Only violations are reviewed --
# the inline theme script has already been externalised to /theme.js,
# so it does not block enforcement. Note the policy deliberately scopes
# img-src to 'self' data:; if provider artwork ever needs remote images
# that directive must be widened at enforcement time.
CSP_REPORT_ONLY = (
    "default-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'self'; img-src 'self' data:"
)

REFERRER_POLICY = "no-referrer"

HSTS_HEADER_VALUE = "max-age=31536000; includeSubDomains"

MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024

# Responses that must never be cached by any intermediary/browser:
# the secret-rotation reply (contains a freshly generated key when one
# was auto-generated), the settings read (credential presence/shape),
# and the audit log read.
_NO_STORE_PATHS = frozenset(
    {
        "/api/v1/settings/rotate-secret-key",
        "/api/v1/audit/logs",
    }
)
_NO_STORE_GET_PATHS = frozenset({"/api/v1/settings"})


def _normalized_path(scope: Scope) -> str:
    return (scope.get("path") or "").rstrip("/") or "/"


def _is_no_store(scope: Scope) -> bool:
    path = _normalized_path(scope)
    if path in _NO_STORE_PATHS:
        return True
    return scope.get("method") == "GET" and path in _NO_STORE_GET_PATHS


def _header_value(scope: Scope, name: bytes) -> str:
    headers: list[tuple[bytes, bytes]] = scope.get("headers") or []
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1", "ignore")
    return ""


def _should_send_hsts(scope: Scope) -> bool:
    """HSTS when the request is HTTPS or the deployment is production/https.

    Behind a trusted proxy the forwarded proto (right-walked against
    ``trusted_proxies``) counts as HTTPS, mirroring ``_cookie_secure``.
    """
    current = current_settings()
    if str(current.app_env).lower() == "production":
        return True
    if str(current.app_url or "").lower().startswith("https://"):
        return True
    if scope.get("scheme") == "https":
        return True
    client = scope.get("client")
    peer_ip = client[0] if client else None
    proto = forwarded_proto(
        peer_ip,
        _header_value(scope, b"x-forwarded-proto") or None,
        behind_proxy=current.behind_proxy,
        trusted_proxies=current.trusted_proxies,
        forwarded_for=_header_value(scope, b"x-forwarded-for") or None,
    )
    return proto == "https"


def _apply_security_headers(scope: Scope, headers: list[tuple[bytes, bytes]]) -> None:
    present = {key.lower() for key, _ in headers}

    def add(name: str, value: str) -> None:
        lowered = name.lower().encode()
        if lowered not in present:
            headers.append((lowered, value.encode()))
            present.add(lowered)

    add("Content-Security-Policy-Report-Only", CSP_REPORT_ONLY)
    add("X-Content-Type-Options", "nosniff")
    add("Referrer-Policy", REFERRER_POLICY)
    if _should_send_hsts(scope):
        add("Strict-Transport-Security", HSTS_HEADER_VALUE)
    if _is_no_store(scope):
        # Replace any Cache-Control the handler set: these responses are
        # never cacheable, regardless of handler defaults.
        headers[:] = [(k, v) for k, v in headers if k.lower() != b"cache-control"]
        headers.append((b"cache-control", b"no-store"))


class SecurityHeadersMiddleware:
    """Add CSP-Report-Only/nosniff/Referrer-Policy/HSTS headers to responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers") or []]
                _apply_security_headers(scope, headers)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class SettingsContextMiddleware:
    """Bind the serving app's settings snapshot to each request context.

    Pure ASGI, registered just inside the outermost request-id middleware and
    outside every settings-consuming middleware, so the session middleware,
    CORS/security/body-limit middlewares, route handlers and the services they
    call all resolve the same immutable view through
    ``settings_context.current_settings()``. HTTP and WebSocket scopes are
    covered; lifespan keeps the process bootstrap settings.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        token = bind_settings(app_settings(scope.get("app")))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_settings(token)


async def _send_problem(send: Send, scope: Scope, status_code: int, detail: str) -> None:
    """Send the canonical problem envelope for a pre-routing rejection."""
    payload = problem_payload(
        status=status_code,
        detail=detail,
        instance=str(scope.get("path") or "") or None,
    )
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", PROBLEM_CONTENT_TYPE.encode()),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestBodyLimitMiddleware:
    """Reject request bodies over ``MAX_REQUEST_BODY_BYTES`` (2 MB) with 413.

    The cap is generous for the largest legitimate payload (the pasted
    YouTube Music auth JSON in settings) while bounding memory/CPU a
    client can make the API spend parsing JSON. A declared
    ``Content-Length`` over the cap is rejected immediately; otherwise
    the body is buffered (at most cap+1 bytes are retained) and replayed.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int = MAX_REQUEST_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        content_length = _header_value(scope, b"content-length")
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    logger.warning(
                        "Rejected oversized request body (%s bytes) for %s",
                        content_length,
                        scope.get("path"),
                    )
                    await _send_problem(send, scope, 413, "Request body too large")
                    return
            except ValueError:
                pass

        buffered: list[Message] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                # e.g. http.disconnect before a complete body: don't try
                # to serve a truncated request downstream.
                return
            body = message.get("body") or b""
            total += len(body)
            if total > self.max_bytes:
                logger.warning(
                    "Rejected oversized request body (>%s bytes) for %s",
                    self.max_bytes,
                    scope.get("path"),
                )
                await _send_problem(send, scope, 413, "Request body too large")
                return
            buffered.append(message)
            if not message.get("more_body"):
                break

        replay = list(buffered)

        async def replay_receive() -> Message:
            if replay:
                return replay.pop(0)
            return await receive()

        await self.app(scope, replay_receive, send)


def _endpoint_label(scope: Scope) -> str:
    """Route template for the request, or the bounded 'unmatched' fallback.

    Starlette stores the matched route on the scope during routing, so
    by response-start the template (e.g. /api/v1/syncs/{sync_id}) is
    available; raw paths and ids never reach the label. Requests rejected
    before routing (auth/CSRF/body-limit) and unknown paths have no route
    and collapse to 'unmatched'.
    """
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and path else "unmatched"


class MetricsMiddleware:
    """Record HTTP RED metrics with bounded labels; collection is fail-open.

    Pure ASGI (no BaseHTTPMiddleware response streaming), registered in
    main.py just inside RequestIdMiddleware and outside the security,
    body-limit, CORS, and session middlewares, so even their early
    401/403/413 responses are counted (as 'unmatched' when routing
    never ran). Latency is measured until the response starts (time to
    first byte), which keeps long-lived streams from skewing the
    histogram for their whole duration; Ampy3 has no SSE/StreamingResponse
    endpoints, and WebSocket scopes (type != http) pass through unrecorded.

    Scrapes of /metrics itself and the /assets/ static mount are excluded
    so instrumentation cannot feed on its own traffic. Any failure inside
    recording is swallowed (debug-logged) -- metrics must never break a
    request. A downstream exception before response-start is recorded as
    status 500 and re-raised unchanged.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        if path == "/metrics" or path.startswith("/assets/"):
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        recorded = False

        def _record(status: int) -> None:
            try:
                record_http_request(
                    str(scope.get("method") or ""),
                    _endpoint_label(scope),
                    status,
                    time.perf_counter() - started,
                )
            except Exception as exc:  # noqa: BLE001 - fail open by design
                logger.debug("HTTP metrics recording failed: %s", exc)

        async def send_wrapper(message: Message) -> None:
            nonlocal recorded
            if message["type"] == "http.response.start" and not recorded:
                recorded = True
                _record(int(message["status"]))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if not recorded:
                recorded = True
                _record(500)
            raise


class RequestIdMiddleware:
    """Honor-or-generate ``X-Request-ID`` and echo it on every response.

    Pure ASGI, registered outermost (added last in ``main.py``) so the
    header is stamped on handler responses, session 401/403s, body-limit
    413s, CORS preflights, and probe-shaped JSON 404s alike -- only the
    ``http.response.start`` header list changes; body, status, and
    content-type are untouched. A present non-blank inbound header wins
    (surrounding whitespace stripped); otherwise a UUID4 is generated.

    The ID is bound in ``request_id_var`` for the duration of the request
    so log records emitted while handling it -- including uvicorn's
    access line, which its ``send()`` emits at response-start, still
    inside this middleware's ``try`` -- carry ``request_id``. The token
    reset in ``finally`` runs on success, error, and cancellation alike,
    so no ID can leak into the next request handled on this context.

    If an unhandled exception escapes before the response starts, the
    canonical problem envelope for a 500 is emitted through the
    stamping ``send`` and the exception re-raised:
    ``ServerErrorMiddleware`` sits outside the user stack, sees the
    response has started, and sends no second response, while still
    logging/propagating the error. Cancellation needs no handling:
    on Python 3.14 ``asyncio.CancelledError`` derives directly from
    ``BaseException``, so ``except Exception`` never catches it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _header_value(scope, b"x-request-id").strip() or str(uuid.uuid4())
        token = request_id_var.set(request_id)
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = [
                    (name, value)
                    for name, value in message.get("headers") or []
                    if name.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            if not response_started:
                await _send_problem(send_with_request_id, scope, 500, "Internal Server Error")
            raise
        finally:
            request_id_var.reset(token)


def origin_tuple(value: str) -> tuple[str, str, int] | None:
    """Normalize an origin/URL to (scheme, host, effective port), or None."""
    if not value:
        return None
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https", "ws", "wss") or not host:
        return None
    if scheme == "ws":
        scheme = "http"
    elif scheme == "wss":
        scheme = "https"
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)
