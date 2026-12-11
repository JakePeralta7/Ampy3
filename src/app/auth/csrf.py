"""Double-submit CSRF protection for state-changing API requests.

The session cookie is ``SameSite=Lax``, which stops cross-site POSTs from most
browsers but is not a defence-in-depth layer. Every mutating ``/api`` request
must echo the CSRF cookie in the ``X-CSRF-Token`` header; because a cross-origin
attacker can neither read nor set that cookie for our origin, a forged request
cannot supply a matching pair.

The token is deliberately readable by JavaScript (``HttpOnly=False``): the SPA
must echo it. It is not a secret from the user, only from other origins.
"""

from __future__ import annotations

import secrets

from fastapi import Request, Response

CSRF_COOKIE = "ampy3_csrf"
CSRF_HEADER = "x-csrf-token"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

# Reachable before a session (and therefore before a token) exists.
CSRF_EXEMPT_PATHS = frozenset(
    {
        "/api/auth/plex/login",
        "/api/auth/plex/callback",
        "/api/auth/plex/pin",
        "/api/v1/settings/setup",
    }
)

_CSRF_MAX_AGE = 60 * 60 * 24 * 365


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def requires_csrf(request: Request) -> bool:
    """Whether *request* is a mutating API call that must carry a token."""
    path = request.url.path
    return (
        request.method not in SAFE_METHODS
        and path.startswith("/api/")
        and path not in CSRF_EXEMPT_PATHS
    )


def csrf_token_matches(request: Request) -> bool:
    """Constant-time comparison of the cookie and header tokens."""
    cookie = request.cookies.get(CSRF_COOKIE)
    header = request.headers.get(CSRF_HEADER)
    if not cookie or not header:
        return False
    # compare_digest on str raises TypeError for non-ASCII input; compare the
    # encoded bytes so a forged non-ASCII pair is a mismatch, not a 500.
    try:
        return secrets.compare_digest(cookie.encode(), header.encode())
    except TypeError, UnicodeEncodeError, ValueError:
        return False


def set_csrf_cookie(response: Response, request: Request, *, secure: bool) -> None:
    """Issue the token cookie when the client does not have one yet."""
    response.set_cookie(
        CSRF_COOKIE,
        new_csrf_token(),
        max_age=_CSRF_MAX_AGE,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )
