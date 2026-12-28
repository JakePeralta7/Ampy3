"""Assemble the versioned domain routers into the single ``/api/v1`` router.

Each domain router owns only its final segment now (``/schedules``,
``/match-rules``, ...); the version prefix lives exactly once, in
:data:`API_PREFIX`, applied at include time in
:func:`app.api.register_routers`. Paths are byte-identical to the
pre-centralization layout, where every router carried its own
``/api/v1/...`` prefix.

Deliberately NOT part of ``api_router``:

- the auth router (``/api/auth/...``) -- unversioned and pre-existing;
  folding it under ``API_PREFIX`` would change its URLs.
- the ops/health endpoints -- registered directly on the app in
  ``app.main`` and kept separate per the catalog (B8).
"""

from fastapi import APIRouter

from app.api.audit import router as audit_router
from app.api.explore import router as explore_router
from app.api.integrations import router as integrations_router
from app.api.match_rules import router as match_rules_router
from app.api.playlists import router as playlists_router
from app.api.schedules import router as schedules_router
from app.api.settings import router as settings_router
from app.api.sources import router as sources_router
from app.api.syncs import router as syncs_router
from app.api.system import router as system_router
from app.api.targets import router as targets_router
from app.api.tokens import router as tokens_router
from app.api.trusted_cas import router as trusted_cas_router
from app.api.websocket import router as websocket_router

__all__ = ["API_PREFIX", "api_router"]

API_PREFIX = "/api/v1"

api_router = APIRouter()
api_router.include_router(audit_router)
api_router.include_router(explore_router)
api_router.include_router(integrations_router)
api_router.include_router(match_rules_router)
api_router.include_router(playlists_router)
api_router.include_router(schedules_router)
api_router.include_router(trusted_cas_router)
api_router.include_router(settings_router)
api_router.include_router(sources_router)
api_router.include_router(syncs_router)
api_router.include_router(system_router)
api_router.include_router(tokens_router)
api_router.include_router(targets_router)
api_router.include_router(websocket_router)
