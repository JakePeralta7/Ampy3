"""Annotated dependency aliases: the one spelling for router dependencies.

Route handlers annotate parameters with these aliases instead of inline
``Depends(...)`` defaults (which trips ruff B008 and scatters the wiring).

Ampy3 adaptation of the Dispatch exemplar: process-wide infra stays behind
the existing lazy singletons -- ``get_async_session`` yields sessions from
the async session factory defined in :mod:`src.app.db`, and
``get_settings`` returns the module-level ``settings`` singleton. The
aliases centralize the *spelling*, not the lifetime; no container refactor
is implied.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import CurrentUser, CurrentUserDep
from src.app.db import get_async_session
from src.app.schemas.schedules import bulk_limit_scope
from src.app.settings import Settings, settings

__all__ = [
    "CurrentUser",
    "CurrentUserDep",
    "DbSession",
    "SettingsDep",
    "apply_bulk_limit",
    "get_settings",
]


def get_settings() -> Settings:
    """Return the process-wide settings singleton.

    Kept as a named dependency (rather than importing the singleton in
    handlers) so tests can substitute via ``dependency_overrides`` and the
    settings surface has one seam. Identity is preserved: the same object
    every module already imports.
    """
    return settings


#: Route parameter aliases: one dependency spelling for every router.
#: ``CurrentUserDep`` is re-exported from auth.dependencies, where it is
#: defined next to ``get_current_user``.
DbSession = Annotated[AsyncSession, Depends(get_async_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


async def apply_bulk_limit(settings: SettingsDep) -> AsyncIterator[None]:
    """Bind the live bulk-operation limit while request bodies are validated.

    FastAPI solves dependencies before body parameters, so the context is
    active when the bulk schemas' validators run, and it is reset once the
    response is produced. The schemas therefore never read the mutable
    settings singleton themselves.
    """
    with bulk_limit_scope(settings.max_bulk_operations):
        yield
