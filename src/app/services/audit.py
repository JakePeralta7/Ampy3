"""Audit logging service for tracking important operations."""

import logging
import time
from contextvars import ContextVar
from typing import Any

from src.app.db import AsyncSessionLocal
from src.app.models import AuditLog

logger = logging.getLogger(__name__)

_actor_user_id: ContextVar[str | None] = ContextVar("actor_user_id", default=None)

# Sentinel distinguishing "no actor argument" (fall back to the request
# context) from an explicit ``actor_user_id=None`` (a genuinely
# unattributed system event, e.g. setup completion).
_ACTOR_UNSET: Any = object()

# Event types that are legitimately unattributed (actor NULL) and therefore
# remain visible to every caller in list_logs: setup completion, the
# Plex owner claim / rejected logins (which happen pre-session by
# definition), and the sampled security-rejection events. NULL rows of any
# other type are legacy user actions written before attribution existed;
# they are no longer shown to every user by default.
SYSTEM_EVENT_TYPES = frozenset(
    {
        "settings.setup_completed",
        "owner_registered",
        "login_rejected",
        "security.unauthenticated",
        "security.csrf_rejected",
        "security.bearer_rejected",
        "security.websocket_rejected",
    }
)


def _resolve_actor(actor_user_id: Any) -> str | None:
    if actor_user_id is _ACTOR_UNSET:
        return get_audit_actor()
    return actor_user_id


def set_audit_actor(user: dict[str, Any] | None) -> None:
    """Record the acting user for the current request context.

    Captured by the session middleware in ``main.py`` so ``log_event`` can
    attribute entries without threading an actor parameter through callers.
    """
    _actor_user_id.set((user or {}).get("plex_user_id"))


def get_audit_actor() -> str | None:
    """Return the user id attributed to the current request, if any."""
    return _actor_user_id.get()


async def log_event(
    event_type: str,
    summary: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
    actor_user_id: Any = _ACTOR_UNSET,
) -> None:
    actor_user_id = _resolve_actor(actor_user_id)
    try:
        async with AsyncSessionLocal() as session:
            entry = AuditLog(
                event_type=event_type,
                resource_type=resource_type,
                resource_id=resource_id,
                actor_user_id=actor_user_id,
                summary=summary,
                details=details,
            )
            session.add(entry)
            await session.commit()
    except Exception as e:
        logger.error("Failed to write audit log: %s", e)


async def list_logs(
    *,
    actor_user_id: str,
    limit: int,
    offset: int,
    event_type: str | None = None,
) -> tuple[list[AuditLog], int]:
    """Return the caller's audit entries and the total matching count.

    Entries attributed to a user are private to that user. Unattributed
    (NULL-actor) rows are visible only for ``SYSTEM_EVENT_TYPES`` -- setup
    completion and the security-rejection events that have no user to
    attribute to -- instead of every legacy NULL row being shown to every
    caller.
    """
    from sqlalchemy import and_, desc, func, or_, select

    actor_filter = or_(
        AuditLog.actor_user_id == actor_user_id,
        and_(
            AuditLog.actor_user_id.is_(None),
            AuditLog.event_type.in_(sorted(SYSTEM_EVENT_TYPES)),
        ),
    )

    async with AsyncSessionLocal() as session:
        stmt = select(AuditLog).where(actor_filter).order_by(desc(AuditLog.created_at))
        count_stmt = select(func.count()).select_from(AuditLog).where(actor_filter)
        if event_type:
            stmt = stmt.where(AuditLog.event_type == event_type)
            count_stmt = count_stmt.where(AuditLog.event_type == event_type)

        total = (await session.execute(count_stmt)).scalar_one()
        result = await session.execute(stmt.offset(offset).limit(limit))
        return list(result.scalars().all()), total


# ── Sampled security-event auditing ─────────────────────────────────────
# Middleware/WebSocket rejections can be triggered at attacker-controlled
# rates; writing a DB row for every one would let an unauthenticated client
# flood the audit table (and slow every rejected request on a DB write).
# Instead, per event type, at most SECURITY_AUDIT_MAX_PER_WINDOW rows are
# written per fixed window in-process. The rejection itself is never
# affected by sampling, and log_event already swallows DB failures.

SECURITY_AUDIT_WINDOW_SECONDS = 60
SECURITY_AUDIT_MAX_PER_WINDOW = 10

_security_audit_state: dict[str, tuple[float, int]] = {}


def _security_audit_allowed(event_type: str, *, now: float | None = None) -> bool:
    current = time.monotonic() if now is None else now
    window_start, count = _security_audit_state.get(event_type, (current, 0))
    if current - window_start >= SECURITY_AUDIT_WINDOW_SECONDS:
        window_start, count = current, 0
    if count >= SECURITY_AUDIT_MAX_PER_WINDOW:
        _security_audit_state[event_type] = (window_start, count)
        return False
    _security_audit_state[event_type] = (window_start, count + 1)
    return True


async def log_security_event(
    event_type: str,
    summary: str,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
    actor_user_id: Any = _ACTOR_UNSET,
) -> None:
    """Write a rejection audit row, sampled per event type (see above)."""
    if not _security_audit_allowed(event_type):
        return
    await log_event(
        event_type,
        summary,
        resource_type=resource_type,
        resource_id=resource_id,
        details=details,
        actor_user_id=actor_user_id,
    )


def log_event_sync(
    event_type: str,
    summary: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
    actor_user_id: Any = _ACTOR_UNSET,
) -> None:
    """Write one audit row, participating in any active unit of work.

    T61b: this sync helper now enters the shared worker boundary
    (worker.session.unit_of_work, the generic name for pipeline_uow)
    instead of opening a private SessionLocal and committing inline.
    Inside an active pipeline UoW it joins through a savepoint and
    flushes only — an audit row for writes that later roll back must
    not survive as fact, and a failed audit flush rolls back to its
    savepoint leaving the outer session usable (best-effort preserved:
    failures are still logged and swallowed here). Standalone (the
    task-level started/completed/failed call sites, which run outside
    any UoW) it opens the boundary itself and commits exactly once,
    as before.
    """
    actor_user_id = _resolve_actor(actor_user_id)
    try:
        from src.app.worker.session import unit_of_work

        with unit_of_work() as db:
            entry = AuditLog(
                event_type=event_type,
                resource_type=resource_type,
                resource_id=resource_id,
                actor_user_id=actor_user_id,
                summary=summary,
                details=details,
            )
            db.add(entry)
            db.flush()
    except Exception as e:
        logger.error("Failed to write audit log: %s", e)
