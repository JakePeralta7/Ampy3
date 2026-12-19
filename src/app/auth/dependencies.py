"""FastAPI dependency for extracting the current user from the session.

The dependency boundary converts the session layer's user dict (see
``auth.tokens.verify_session``) into the typed :class:`CurrentUser`;
route handlers consume attributes, never dict keys. Failures raise the
domain :class:`UnauthorizedError` (mapped to its 401 wire shape by the
API error handlers) instead of ``HTTPException``.
"""

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request

from src.app.auth.csrf import SESSION_COOKIE
from src.app.core.errors import UnauthorizedError
from src.app.settings_context import current_settings
from src.app.startup import resolve_configured


@dataclass(frozen=True, slots=True)
class CurrentUser:
    """The authenticated caller, as consumed by route handlers.

    Mirrors the session dict produced by ``verify_session``: ``session_id``
    is the server-side session row id (``None`` for the auth-off stub,
    which has no credential to revoke) and ``plex_token`` is the decrypted
    Plex token (empty for the stub).
    """

    plex_user_id: str
    username: str = ""
    email: str | None = None
    thumb: str | None = None
    plex_token: str = ""
    session_id: str | None = None


def _to_current_user(user: dict[str, Any] | CurrentUser) -> CurrentUser:
    """Convert a session-layer user dict to :class:`CurrentUser`."""
    if isinstance(user, CurrentUser):
        return user
    return CurrentUser(
        plex_user_id=user.get("plex_user_id", ""),
        username=user.get("username", ""),
        email=user.get("email"),
        thumb=user.get("thumb"),
        plex_token=user.get("plex_token", ""),
        session_id=user.get("session_id"),
    )


def get_current_user(request: Request) -> CurrentUser:
    """Return the authenticated user set by the session middleware.

    Raises ``401`` if auth is required and no valid session is present.

    When ``REQUIRE_AUTH=false`` this always returns a stub user so that
    routes never need to guard against ``None`` -- but only on a configured
    instance. Auth-off is a persisted post-setup choice; before setup (no
    secret_key config row, as recorded on ``app.state`` by the lifespan)
    there is no authenticated context at all.
    """
    current = current_settings()
    if not current.require_auth:
        app_state = getattr(getattr(request, "app", None), "state", None)
        if not resolve_configured(app_state, current):
            raise UnauthorizedError("not configured")
        return CurrentUser(plex_user_id="local", username="local")

    user = getattr(request.state, "user", None)
    if user is None:
        raise UnauthorizedError("unauthenticated")
    return _to_current_user(user)


#: Route-parameter alias for handlers (see ``src.app.api.deps`` for the full
#: alias set). Defined here, next to the dependency it binds, so the auth
#: router can consume it without importing the API package (cycle-free).
CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
