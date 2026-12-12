"""FastAPI dependency for extracting the current user from the session."""

from typing import Any

from fastapi import HTTPException, Request

from src.app.core.startup import resolve_configured
from src.app.settings import settings

SESSION_COOKIE = "ampy3_session"


def get_current_user(request: Request) -> dict[str, Any]:
    """Return the authenticated user dict set by the session middleware.

    Raises ``401`` if auth is required and no valid session is present.

    When ``REQUIRE_AUTH=false`` this always returns a stub user so that
    routes never need to guard against ``None`` -- but only on a configured
    instance. Auth-off is a persisted post-setup choice; before setup (no
    secret_key config row, as recorded on ``app.state`` by the lifespan)
    there is no authenticated context at all.
    """
    if not settings.require_auth:
        app_state = getattr(getattr(request, "app", None), "state", None)
        if not resolve_configured(app_state, settings):
            raise HTTPException(status_code=401, detail="not configured")
        return {
            "plex_user_id": "local",
            "username": "local",
            "email": None,
            "thumb": None,
            "plex_token": "",
        }

    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="unauthenticated")
    return user
