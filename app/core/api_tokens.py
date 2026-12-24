"""Pure API-token policy shared by the auth, service and API layers.

No database or FastAPI imports live here: the token format and at-rest
digest, scope normalisation, the method/scope rule and the path families a
bearer token may never reach. The persistence (models.ApiToken), the bearer
validation used by the session middleware and the lifecycle service all
build on these rules so they can never drift apart.

Token contract (hub ADR 0022): an "amp_" prefix, at least 256 bits of
cryptographic randomness, shown once in plaintext, stored only as the
SHA-256 hex digest. Scopes are "read" and "write"; write implies read and
read is the default.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping

from quoin_auth import hash_session_token

#: Per-app token prefix (Ampy3).
TOKEN_PREFIX = "amp_"
#: 32 random bytes = 256 bits of entropy before URL-safe encoding.
TOKEN_BYTES = 32
#: Supported scopes, in canonical (read-then-write) order.
TOKEN_SCOPES: tuple[str, ...] = ("read", "write")
#: Methods that only need read (or write, which implies read).
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

# Families a bearer token may never call. Kept here (not in the middleware)
# so the OpenAPI contract, the documentation and the tests share one list.
_TOKEN_FORBIDDEN_PREFIXES = (
    "/api/v1/tokens",
    "/api/v1/settings",
    "/api/v1/integrations",
    "/api/v1/sources/test",
    "/api/v1/targets/test",
    "/api/v1/ws",
)
# The only auth-lifecycle route a token may read.
_TOKEN_READABLE_AUTH_PATHS = frozenset({"/api/auth/me"})
_AUTH_PREFIX = "/api/auth/"
# Mutating routes that stay CSRF-bound even when a bearer token validated:
# login/logout/OIDC/bootstrap/setup and master-key rotation.
_TOKEN_CSRF_NEVER_EXEMPT_PATHS = frozenset(
    {
        "/api/auth/plex/login",
        "/api/auth/plex/callback",
        "/api/auth/oidc/login",
        "/api/auth/oidc/callback",
        "/api/auth/logout",
        "/api/v1/settings/rotate-secret-key",
    }
)
_TOKEN_CSRF_NEVER_EXEMPT_PREFIXES = ("/api/v1/settings/setup",)


def generate_token() -> str:
    """A fresh plaintext token; callers show it once and store only its hash."""
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(plaintext: str) -> str:
    """The SHA-256 hex digest persisted in place of the plaintext token."""
    return hash_session_token(plaintext)


def bearer_plaintext(headers: Mapping[str, str] | None) -> str | None:
    """The bearer credential when the Authorization header uses Bearer.

    Returns None for a missing header or another scheme, and the (possibly
    empty) credential for "Bearer ..." so an empty credential is validated --
    and rejected -- instead of silently falling back to the session cookie.
    """
    header = headers.get("authorization", "") if headers else ""
    if not isinstance(header, str):
        return None
    scheme, _, credential = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return credential.strip()


def normalize_scopes(raw: object) -> list[str]:
    """Validate and normalise requested scopes; raises ValueError.

    None/empty defaults to ["read"]; duplicates collapse and the result is
    always read-then-write. Unknown scopes are rejected.
    """
    if raw is None:
        return ["read"]
    if not isinstance(raw, Iterable) or isinstance(raw, (str, bytes)):
        raise ValueError("scopes must be a list of strings")
    values = list(raw)
    if any(not isinstance(item, str) for item in values):
        raise ValueError("scopes must be a list of strings")
    unknown = sorted({item for item in values if item not in TOKEN_SCOPES})
    if unknown:
        raise ValueError(f"unknown scope(s): {', '.join(unknown)}")
    if not values:
        return ["read"]
    return [scope for scope in TOKEN_SCOPES if scope in values]


def scopes_allow_method(scopes: Iterable[str], method: str) -> bool:
    """Whether scopes permit method: safe methods need read, unsafe need write."""
    granted = set(scopes)
    if method.upper() in SAFE_METHODS:
        return bool(granted & {"read", "write"})
    return "write" in granted


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def is_token_forbidden_path(path: str, method: str = "GET") -> bool:
    """Whether bearer auth may never call path for method.

    Always forbidden: token management, settings/config/secrets,
    integrations, source/target credential tests, websocket tickets and the
    auth lifecycle (login/logout/OIDC/bootstrap/setup). GET /api/auth/me is
    the single readable auth route.
    """
    if method.upper() in SAFE_METHODS and path.rstrip("/") in _TOKEN_READABLE_AUTH_PATHS:
        return False
    if path.startswith(_AUTH_PREFIX):
        return True
    return any(_under(path, prefix) for prefix in _TOKEN_FORBIDDEN_PREFIXES)


def is_csrf_never_exempt_path(path: str) -> bool:
    """Login/logout/OIDC/setup/master-key rotation stay CSRF-bound always."""
    if path in _TOKEN_CSRF_NEVER_EXEMPT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _TOKEN_CSRF_NEVER_EXEMPT_PREFIXES)
