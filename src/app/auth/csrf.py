"""Signed, session-bound double-submit CSRF protection.

Every mutating ``/api`` request must echo the ``ampy3_csrf`` cookie in the
``X-CSRF-Token`` header. The token is *signed*: it carries a random nonce,
an embedded expiry, and an HMAC (domain-separated CSRF key, see
``services/crypto.py``) over ``(binding, nonce, expiry)`` where the binding
is the current session id -- or the ``local`` stub identity when auth is off
on a configured instance, or ``anonymous`` before a session exists. A token
minted for one session therefore cannot be replayed under another, an
expired token is rejected server-side even when its cookie survives, a
forged token cannot be minted without the master secret, and rotating the
secret (which changes the derived CSRF key) invalidates every outstanding
token. Login and logout mint a fresh token for the post-transition binding
explicitly.

The session id used as binding input is read syntactically from the
session cookie (the part before the signature). That is safe here: the
HMAC check proves the presenter holds a token minted under the master
secret for exactly that binding, and the session cookie itself is fully
verified (signature + DB row) by the session middleware immediately
after the CSRF check. An attacker who invents a session id still cannot
produce a matching CSRF signature.

While the instance is *unconfigured* there is no master secret to sign
with (the setup wizard's only writable route is CSRF-exempt, and every
other ``/api`` route is denied 401 by the unconfigured-state gate after
this check). In that narrow window the check falls back to the legacy
plain double-submit equality and tokens are unsigned random values; the
first response after setup re-issues a signed token because the legacy
value fails signature verification.

The token is deliberately readable by JavaScript (``HttpOnly=False``):
the SPA must echo it. It is not a secret from the user, only from other
origins, and its format is opaque to the frontend.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from fastapi import Request, Response

from src.app.services.crypto import get_csrf_signing_key
from src.app.settings_context import current_settings
from src.app.startup import resolve_configured

CSRF_COOKIE = "ampy3_csrf"
CSRF_HEADER = "x-csrf-token"
SESSION_COOKIE = "ampy3_session"

ANONYMOUS_BINDING = "anonymous"
LOCAL_BINDING = "local"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

_TOKEN_VERSION = "csrf-v1"
_MAX_TOKEN_LEN = 256

# Reachable before a session (and therefore before a token) exists.
CSRF_EXEMPT_PATHS = frozenset(
    {
        "/api/auth/plex/login",
        "/api/auth/plex/callback",
        "/api/v1/settings/setup",
    }
)


def _session_max_age() -> int:
    """CSRF cookie lifetime: never longer than the session it is bound to."""
    try:
        ttl_hours = int(getattr(current_settings(), "session_ttl_hours", 168) or 168)
    except TypeError, ValueError:
        ttl_hours = 168
    return max(ttl_hours, 1) * 3600


def csrf_binding_id(request: Request) -> str:
    """Return the binding a CSRF token for *request* must be minted under.

    Auth-off on a configured instance binds to the Task-3 ``local`` stub
    identity; auth-on binds to the (syntactic) session id from the session
    cookie; anything pre-session binds to ``anonymous``.
    """
    current = current_settings()
    if not current.require_auth:
        try:
            app_state = getattr(getattr(request, "app", None), "state", None)
        except Exception:  # noqa: BLE001 - hand-built requests may lack scope["app"]
            app_state = None
        return LOCAL_BINDING if resolve_configured(app_state, current) else ANONYMOUS_BINDING
    cookie = ""
    try:
        cookie = request.cookies.get(SESSION_COOKIE) or ""
    except AttributeError:
        cookie = ""
    session_id = cookie.rpartition(".")[0] if cookie else ""
    return session_id or ANONYMOUS_BINDING


def _sign(binding_id: str, nonce: str, expiry: int, key: bytes) -> str:
    material = f"{_TOKEN_VERSION}:{binding_id}:{nonce}:{expiry}".encode()
    return hmac.new(key, material, hashlib.sha256).hexdigest()


def mint_csrf_token(
    binding_id: str,
    *,
    nonce: str | None = None,
    now: int | None = None,
    max_age_seconds: int | None = None,
) -> str:
    """Mint a signed ``nonce.expiry.signature`` token for *binding_id*.

    Falls back to an unsigned random token only when no signing key is
    available (unconfigured instance; see module docstring).
    """
    nonce = nonce or secrets.token_urlsafe(32)
    try:
        key = get_csrf_signing_key()
    except RuntimeError:
        return nonce
    issued_at = int(time.time()) if now is None else now
    ttl = _session_max_age() if max_age_seconds is None else max_age_seconds
    expiry = issued_at + ttl
    return f"{nonce}.{expiry}.{_sign(binding_id, nonce, expiry, key)}"


def new_csrf_token(binding_id: str = ANONYMOUS_BINDING) -> str:
    """Mint a fresh token for *binding_id* (kept for existing callers)."""
    return mint_csrf_token(binding_id)


def verify_csrf_token(token: str | None, binding_id: str, *, now: int | None = None) -> bool:
    """Whether *token* is a valid, unexpired signed token for *binding_id*.

    Compared as encoded bytes so forged non-ASCII values are a mismatch,
    not a 500. When no signing key is available (unconfigured window) any
    non-empty token passes -- the legacy double-submit equality in
    :func:`csrf_token_matches` is then the only check, and the
    unconfigured-state gate still denies every non-setup route.
    """
    if not token or not isinstance(token, str) or len(token) > _MAX_TOKEN_LEN:
        return False
    try:
        key = get_csrf_signing_key()
    except RuntimeError:
        return True
    parts = token.split(".")
    if len(parts) != 3:
        return False
    nonce, raw_expiry, sig = parts
    if not nonce or not sig:
        return False
    try:
        expiry = int(raw_expiry)
    except ValueError:
        return False
    current = int(time.time()) if now is None else now
    if expiry < current:
        return False
    try:
        expected = _sign(binding_id, nonce, expiry, key)
        return hmac.compare_digest(sig.encode(), expected.encode())
    except TypeError, UnicodeEncodeError, ValueError:
        return False


def requires_csrf(request: Request) -> bool:
    """Whether *request* is a mutating API call that must carry a token."""
    path = request.url.path
    return (
        request.method not in SAFE_METHODS
        and path.startswith("/api/")
        and path not in CSRF_EXEMPT_PATHS
    )


def csrf_token_matches(request: Request) -> bool:
    """Constant-time cookie/header equality plus signature verification."""
    cookie = request.cookies.get(CSRF_COOKIE)
    header = request.headers.get(CSRF_HEADER)
    if not cookie or not header:
        return False
    try:
        if not secrets.compare_digest(cookie.encode(), header.encode()):
            return False
    except TypeError, UnicodeEncodeError, ValueError:
        return False
    return verify_csrf_token(cookie, csrf_binding_id(request))


def _cookie_args(*, max_age: int, httponly: bool, secure: bool) -> dict[str, Any]:
    """One attribute set for the CSRF and session cookies (HttpOnly differs)."""
    return {
        "path": "/",
        "max_age": max_age,
        "httponly": httponly,
        "secure": secure,
        "samesite": "lax",
    }


def set_csrf_cookie(
    response: Response, request: Request, *, secure: bool, binding_id: str | None = None
) -> None:
    """Issue a signed token cookie for the request's (or given) binding."""
    response.set_cookie(
        CSRF_COOKIE,
        mint_csrf_token(binding_id if binding_id is not None else csrf_binding_id(request)),
        **_cookie_args(max_age=_session_max_age(), httponly=False, secure=secure),
    )


def set_session_cookie(
    response: Response,
    request: Request,
    raw_session_token: str,
    *,
    secure: bool,
) -> None:
    """Set the HttpOnly session cookie and rotate its CSRF companion."""
    response.set_cookie(
        SESSION_COOKIE,
        raw_session_token,
        **_cookie_args(
            max_age=current_settings().session_ttl_hours * 3600,
            httponly=True,
            secure=secure,
        ),
    )
    set_csrf_cookie(
        response,
        request,
        secure=secure,
        binding_id=raw_session_token.rpartition(".")[0],
    )


def clear_session_cookie(response: Response) -> None:
    """Expire the session cookie; the caller rotates CSRF for the new binding."""
    response.delete_cookie(SESSION_COOKIE, path="/")
