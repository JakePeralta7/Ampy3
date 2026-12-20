"""Typed auth-lifecycle responses shared by the Plex and OIDC routers."""

from pydantic import BaseModel


class AuthMeResponse(BaseModel):
    """The authenticated caller as exposed to the SPA."""

    plex_user_id: str
    username: str
    email: str | None = None
    thumb: str | None = None
    require_auth: bool


class StatusResponse(BaseModel):
    """Generic success acknowledgement."""

    status: str


class OidcConfigResponse(BaseModel):
    """Public OIDC probe so the login page knows whether to show SSO."""

    enabled: bool
