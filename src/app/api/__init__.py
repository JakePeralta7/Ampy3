"""Centralized API router registration.

``register_routers`` is the single entry point ``src.main`` calls: it
includes the assembled versioned ``api_router`` once under
:data:`src.app.api.router.API_PREFIX` and the unversioned auth router
(``/api/auth``) separately. Ops/health routes stay registered directly
on the app in ``src.main``.
"""

from fastapi import FastAPI

from src.app.api.router import API_PREFIX, api_router
from src.app.auth.oidc_router import router as oidc_auth_router
from src.app.auth.router import router as auth_router

__all__ = [
    "API_PREFIX",
    "api_router",
    "auth_router",
    "oidc_auth_router",
    "register_routers",
]


def register_routers(app: FastAPI) -> None:
    """Register all API routers with the FastAPI application."""
    app.include_router(auth_router)
    app.include_router(oidc_auth_router)
    app.include_router(api_router, prefix=API_PREFIX)
