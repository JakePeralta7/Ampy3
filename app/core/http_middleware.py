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
from typing import Any

from quoin_metrics import MetricsMiddleware as _MetricsMiddleware
from quoin_net import (
    InvalidHopPolicy,
    SchemePolicy,
    apply_forwarded_headers,
    origin_tuple,
)
from quoin_web import (
    ASGIScope,
    ProblemResponse,
)
from quoin_web import (
    RequestIdMiddleware as _QuoinRequestIdMiddleware,
)
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.problems import PROBLEM_CONTENT_TYPE, problem_payload
from app.core.trusted_proxies import forwarded_proto, trusted_networks
from app.metrics import HTTP_METRICS
from app.settings_context import (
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


class TrustedProxyMiddleware:
    """Resolve forwarded headers once, from the per-request settings.

    Ampy3 policy is fixed here (ADR 0019): forwarded values are honoured
    only when ``behind_proxy`` is on and the direct peer is a configured
    trusted proxy; invalid hops use ``InvalidHopPolicy.HOP`` and
    ``X-Forwarded-Proto`` aligns to the first untrusted hop. The adapter
    rewrites ``scope["client"]`` and ``scope["scheme"]``, so downstream
    consumers (WebSocket URL/Origin checks, HSTS) see the same resolved
    request without uvicorn's independent proxy layer.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            current = current_settings()
            if current.behind_proxy:
                apply_forwarded_headers(
                    scope,
                    trusted_networks(current.trusted_proxies),
                    invalid_hop=InvalidHopPolicy.HOP,
                    scheme_policy=SchemePolicy.ALIGNED,
                )
        await self.app(scope, receive, send)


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


class MetricsMiddleware(_MetricsMiddleware):
    """Ampy3 wiring for the shared quoin-metrics ASGI middleware.

    quoin_metrics.MetricsMiddleware owns the RED seam: pure ASGI, route
    templates from scope["route"].path with the bounded 'unmatched'
    fallback, time-to-first-byte timing, 500-on-exception recording
    followed by re-raise, and fail-open recording. This wrapper supplies
    Ampy3's module-level RED pair and its scrape/static exclusions
    (/metrics and the /assets/ mount), so instrumentation cannot feed on
    its own traffic.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app, HTTP_METRICS, skip_prefixes=("/metrics", "/assets/"))


async def _request_id_error_responder(
    scope: ASGIScope,
    request_id: str,
    exc: BaseException,
) -> ProblemResponse:
    """Build Ampy3's canonical pre-response 500 problem envelope.

    quoin-web's default responder omits ``instance`` (paths can carry
    capability tokens). Ampy3's existing 500 wire contract includes the request
    path as ``instance`` and relies on ``problem_payload``'s active
    request-id provider; both are kept via the package's responder hook.
    """
    del request_id, exc
    payload = problem_payload(
        status=500,
        detail="Internal Server Error",
        instance=str(scope.get("path") or "") or None,
    )
    body = json.dumps(payload).encode()
    return ProblemResponse(
        status=500,
        body=body,
        headers=(
            (b"content-type", PROBLEM_CONTENT_TYPE.encode()),
            (b"content-length", str(len(body)).encode()),
        ),
    )


class RequestIdMiddleware(_QuoinRequestIdMiddleware):
    """Honor-or-generate ``X-Request-ID`` and echo it on every response.

    Thin host wrapper around ``quoin_web.RequestIdMiddleware``: the package
    owns bounded inbound validation, UUID4 generation, response-header
    replacement, contextvar binding and pre-response 500 timing. Ampy3 keeps
    its canonical 500 problem envelope (including the request path as
    ``instance``) through the package's ``error_responder`` hook and keeps
    its HTTP-only scope contract: websocket and lifespan scopes pass through
    unbound, mirroring the pre-adoption middleware.

    The ID is bound in the shared quoin-web ``request_id_var`` for the
    duration of the request so log records emitted while handling it --
    including uvicorn's access line, which its ``send()`` emits at
    response-start, still inside this middleware's ``try`` -- carry
    ``request_id``. The token reset in ``finally`` runs on success, error,
    and cancellation alike, so no ID can leak into the next request handled
    on this context.

    An inbound token is echoed after surrounding whitespace is stripped only
    when it is at most 128 characters and matches
    ``[A-Za-z0-9][A-Za-z0-9._:-]*`` (printable ASCII, no whitespace; printable
    values with ``/``, ``@``, a leading ``+``/``_`` etc. are not accepted); a
    blank or invalid header gets a fresh server UUID4. If an unhandled
    exception escapes before the
    response starts, the canonical 500 problem envelope is emitted through
    the stamping ``send`` and the exception re-raised, so
    ``ServerErrorMiddleware`` sees the response has started and sends no
    second response while still logging/propagating the error.
    """

    def __init__(self, app: ASGIApp, **kwargs: Any) -> None:
        kwargs.setdefault("error_responder", _request_id_error_responder)
        super().__init__(app, **kwargs)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)
