"""Async service-tier unit-of-work-lite (Wave 5 T61b, G4b).

This is the async mirror of the sync pipeline boundary in
``app/worker/session.py`` (``pipeline_uow`` / ``unit_of_work``): same
join-or-open semantics, same savepoint idiom, same commit-once/rollback-on-
failure outermost behaviour — adapted only where ``AsyncSession`` requires
it (``begin_nested()`` is awaitable there, and the caller-owned injected
session must not be closed by the service). It is deliberately not a second
*semantic* idiom: nested entry joins through a savepoint with no inner
commit, outermost entry commits exactly once on success and rolls back on
any exception.

Converted multi-step service flows (``schedule_service``) split into:

* public entry points, which open (or join) this boundary and run
  post-commit external effects (scheduler reload/trigger, task revocation)
  only when they owned the outermost boundary; and
* private flush-only helpers, which resolve their session through
  :func:`active_service_session` — calling one directly outside a boundary
  raises :class:`ServiceUOWError` (the T61a forgotten-boundary tripwire,
  plan.md:277) instead of silently writing through a private session.

Tier-S single-aggregate flows do not use this module: they keep committing
at their own service boundary, unchanged. ``expire_on_commit`` stays ``True``
(global production default, Task 13 audit in ``app/db.py``): converted
helpers capture ids before the boundary commits and public entries refetch
after it, exactly like the pre-T61b code did around its inline commits.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import AsyncSessionLocal

logger = logging.getLogger(__name__)


class ServiceUOWError(RuntimeError):
    """Service session requested outside an active service unit of work.

    The loud forgotten-boundary tripwire for converted multi-step service
    helpers: they must run inside ``service_uow()`` (their public entry
    point enters one) so an accidental standalone call fails here instead
    of silently committing — or silently losing — writes through a
    session nobody owns a boundary for.
    """


_active_service_session: ContextVar[AsyncSession | None] = ContextVar(
    "ampy3_service_uow_session", default=None
)
_after_commit_callbacks: ContextVar[list[Callable[[], Awaitable[None]]] | None] = ContextVar(
    "ampy3_service_uow_after_commit", default=None
)


def active_service_session() -> AsyncSession:
    """Return the session bound by the enclosing ``service_uow()``.

    Raises:
        ServiceUOWError: when no service unit of work is active in this
            context (the forgotten-boundary tripwire).
    """
    session = _active_service_session.get()
    if session is None:
        raise ServiceUOWError(
            "Service session requested outside an active service unit of work. "
            "Enter service_uow() first (the public schedule_service entry "
            "points do); Tier-S flows that are deliberately outside a UoW "
            "use their injected session directly."
        )
    return session


def has_active_service_uow() -> bool:
    """Whether a ``service_uow()`` boundary is active in this context.

    Public entries use this to tell an owning (outermost) call from a
    joined one: post-commit external effects run only for the owner.
    """
    return _active_service_session.get() is not None


def register_after_service_commit(callback: Callable[[], Awaitable[None]]) -> None:
    """Run *callback* after the outermost ``service_uow()`` commits.

    Joined (nested) boundaries defer to the outermost boundary so callbacks
    never fire for a rolled-back inner/outer transaction. Raises
    :class:`ServiceUOWError` outside an active boundary.
    """
    callbacks = _after_commit_callbacks.get()
    if callbacks is None:
        raise ServiceUOWError(
            "register_after_service_commit() called outside an active service unit of work"
        )
    callbacks.append(callback)


async def _run_after_commit_callbacks(callbacks: list[Callable[[], Awaitable[None]]]) -> None:
    for callback in callbacks:
        try:
            await callback()
        except Exception:
            logger.warning("Service UoW after-commit callback failed", exc_info=True)


@asynccontextmanager
async def service_uow(
    session: AsyncSession | None = None,
    *,
    session_factory: Any = None,
) -> AsyncIterator[AsyncSession]:
    """Unit-of-work-lite boundary for async service flows.

    Join-or-open, mirroring ``pipeline_uow``:

    * already active — join through a savepoint (``begin_nested()``): no
      inner commit, and an inner exception rolls back to the savepoint so
      the outer block can catch it and continue. Passing a *different*
      session than the bound one is a loud :class:`ServiceUOWError`.
    * ``session`` injected (the FastAPI route dependency shape) — bind it,
      commit exactly once on successful exit, roll back on exception;
      never close it (its owner does).
    * neither — open a session from ``session_factory`` (default the
      module-global ``AsyncSessionLocal``, resolved at entry like the
      other service session scopes), commit/roll back the same way, and
      close it.

    ``expire_on_commit`` is not touched: the production factory keeps the
    global ``True`` (Task 13 audit); callers capture ids before commit
    and refetch after, as they did around the previous inline commits.
    """
    existing = _active_service_session.get()
    if existing is not None:
        if session is not None and session is not existing:
            raise ServiceUOWError(
                "service_uow() was given a session different from the one "
                "bound by the enclosing unit of work; nested service flows "
                "must join the bound session, not open a second one."
            )
        # Dialect note: on PostgreSQL (production) savepoint release
        # never commits the outer transaction. On SQLite's
        # aiosqlite/pysqlite drivers, RELEASE of an outermost savepoint
        # commits if the outer transaction has not begun with a write
        # yet — the same flush-first shape the T61a pipeline tests use.
        # Outer owners that write in their transaction before delegating
        # to a joined helper (the normal case) are unaffected everywhere.
        async with existing.begin_nested():
            yield existing
        return

    if session is not None:
        token = _active_service_session.set(session)
        callbacks: list[Callable[[], Awaitable[None]]] = []
        cb_token = _after_commit_callbacks.set(callbacks)
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            logger.debug("Service UoW rolled back", exc_info=True)
            raise
        finally:
            _after_commit_callbacks.reset(cb_token)
            _active_service_session.reset(token)
        await _run_after_commit_callbacks(callbacks)
        return

    factory = session_factory if session_factory is not None else AsyncSessionLocal
    async with factory() as owned:
        token = _active_service_session.set(owned)
        callbacks = []
        cb_token = _after_commit_callbacks.set(callbacks)
        try:
            yield owned
            await owned.commit()
        except Exception:
            await owned.rollback()
            logger.debug("Service UoW rolled back", exc_info=True)
            raise
        finally:
            _after_commit_callbacks.reset(cb_token)
            _active_service_session.reset(token)
        await _run_after_commit_callbacks(callbacks)


# Generic alias, mirroring worker.session.unit_of_work for the sync side.
async_unit_of_work = service_uow

__all__ = [
    "ServiceUOWError",
    "active_service_session",
    "async_unit_of_work",
    "has_active_service_uow",
    "register_after_service_commit",
    "service_uow",
]
