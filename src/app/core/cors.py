"""Dynamic CORS middleware that reads DB-backed settings per request.

The middleware is registered at startup (before the lifespan runs) but
delegates each HTTP request to a fresh `starlette.middleware.cors.CORSMiddleware`
instance built from the current `settings` values. This avoids the
"Cannot add middleware after an application has started" error while still
honouring runtime changes to `require_auth` and `app_url`.
"""

import json

from starlette.middleware.cors import CORSMiddleware as StarletteCORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.app.core.problems import PROBLEM_CONTENT_TYPE, problem_payload
from src.app.settings_context import current_settings


def cors_policy(
    settings_obj=None,
) -> tuple[list[str], bool]:
    """Return (allow_origins, allow_credentials) for the current settings.

    - require_auth=true  → ([app_url], True)
    - require_auth=false → (["*"], False)
    - invalid config     → ([], False)  # fail closed: no origin allowed
    """
    s = settings_obj or current_settings()
    if s.require_auth:
        if not s.app_url:
            # Invalid config: require_auth=true but no APP_URL.
            # Return deny-all so requests fail closed rather than 500.
            return [], False
        return [s.app_url], True
    # Auth disabled: wildcard, no credentials
    return ["*"], False


def validate_cors_settings(settings_obj=None) -> None:
    """Validate CORS-related settings at startup.

    Raises RuntimeError if `require_auth=true` but `app_url` is not set.
    """
    s = settings_obj or current_settings()
    if s.require_auth and not s.app_url:
        raise RuntimeError("APP_URL must be set when REQUIRE_AUTH=true")


def _canonical_rejection(scope: Scope, send: Send) -> Send:
    """Rewrite CORSMiddleware's plain-text preflight rejection as a problem.

    Starlette answers a rejected preflight with a bare 400
    ``PlainTextResponse`` ("Disallowed CORS origin/method/headers"). The
    response is held back and re-emitted as the canonical RFC 9457 envelope
    with the same status and the original detail text; every other response
    passes through untouched.
    """
    rejected = False

    async def wrapped(message: Message) -> None:
        nonlocal rejected
        if message["type"] == "http.response.start" and message["status"] == 400:
            headers = {key.lower(): value for key, value in message.get("headers") or []}
            if headers.get(b"content-type", b"").startswith(b"text/plain"):
                rejected = True
                return
        if rejected and message["type"] == "http.response.body":
            rejected = False
            detail = bytes(message.get("body") or b"").decode("latin-1") or "Invalid CORS request"
            payload = problem_payload(
                status=400,
                detail=detail,
                instance=str(scope.get("path") or "") or None,
            )
            body = json.dumps(payload).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 400,
                    "headers": [
                        (b"content-type", PROBLEM_CONTENT_TYPE.encode()),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await send(message)

    return wrapped


class DynamicCORSMiddleware:
    """ASGI middleware that applies CORS from current settings per request.

    Non-HTTP scopes (lifespan, websocket) pass through unchanged.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Build a fresh CORSMiddleware from current settings for this request.
        allow_origins, allow_credentials = cors_policy()
        cors_middleware = StarletteCORSMiddleware(
            self.app,
            allow_origins=allow_origins,
            allow_credentials=allow_credentials,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        await cors_middleware(scope, receive, _canonical_rejection(scope, send))
