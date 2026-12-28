"""Trusted CA CRUD, audit logging and in-memory TLS trust refresh.

The database holds the canonical PEM rows (``trusted_cas``); this service
keeps the process-local ``ssl.SSLContext`` in :mod:`app.core.tls` in step.
Contexts are built *before* a create/delete commits and published atomically
by reference assignment only after the transaction succeeds, so a failed
write never changes the active trust store. A malformed persisted row (or a
refresh failure) fails closed to certifi's public roots: verification is never
relaxed to ``False``. Certificate content is never logged or audited.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.errors import ConflictError, NotFoundError, ValidationFailedError
from app.core.tls import (
    build_ssl_context,
    loaded_ca_digest,
    set_custom_ca_context,
    tls_context_initialized,
    tls_verify,
)
from app.core.trusted_ca import (
    TrustedCAValidationError,
    bundle_digest,
    canonicalize_certificate,
)
from app.models import TrustedCA
from app.services.audit import log_event

logger = logging.getLogger(__name__)

# Process-wide serialisation for trusted-CA mutations and context
# publication (async API/refresh + sync worker refresh). Waiting happens off
# the event loop so a sync publication in another thread cannot deadlock it.
_process_lock = threading.Lock()


@asynccontextmanager
async def _serialized_mutation() -> AsyncIterator[None]:
    """Acquire the process-wide trusted-CA lock without blocking the loop."""
    acquire_task = asyncio.ensure_future(asyncio.to_thread(_process_lock.acquire))
    try:
        await asyncio.shield(acquire_task)
    except BaseException:

        def _release_late(task: asyncio.Future[bool]) -> None:
            if not task.cancelled() and task.exception() is None:
                _process_lock.release()

        acquire_task.add_done_callback(_release_late)
        raise
    try:
        yield
    finally:
        _process_lock.release()


def _duplicate_error() -> ConflictError:
    return ConflictError(
        "This certificate already exists",
        details={"code": "trusted_ca_exists"},
    )


def _normalize_name(name: str) -> str:
    value = (name or "").strip()
    if not value:
        raise ValidationFailedError(
            "Invalid certificate name.",
            details={"name": "Name must not be blank"},
        )
    if len(value) > 100:
        raise ValidationFailedError(
            "Invalid certificate name.",
            details={"name": "Name must be at most 100 characters"},
        )
    return value


def _build_context_or_raise(contents: list[str]):
    """Build the next SSLContext before committing a write; reject if unusable."""
    try:
        return build_ssl_context(contents)
    except Exception as exc:  # noqa: BLE001 - fixed message, never leak input
        logger.warning("Trusted CA certificate bundle could not be loaded (%s)", type(exc).__name__)
        message = "Certificate could not be loaded for TLS verification."
        raise ValidationFailedError(message, details={"content": message}) from exc


def _build_context_fail_closed(contents: list[str]):
    """Build a refresh context; any malformed row falls back to public roots only."""
    if not contents:
        return None
    if any(not isinstance(item, str) or not item.strip() for item in contents):
        logger.warning("Trusted CA row has malformed content; using public roots only")
        return build_ssl_context([])
    try:
        return build_ssl_context(contents)
    except Exception as exc:  # noqa: BLE001 - fail closed, no content in logs
        logger.warning(
            "Trusted CA bundle could not be loaded (%s); using public roots only",
            type(exc).__name__,
        )
        return build_ssl_context([])


def _install_rows(rows: list[TrustedCA], *, force: bool = False) -> None:
    digest = bundle_digest(row.fingerprint for row in rows)
    if not force and tls_context_initialized() and loaded_ca_digest() == digest:
        return
    context = _build_context_fail_closed([row.content for row in rows])
    set_custom_ca_context(context, digest=digest)


async def _load_rows(session: AsyncSession) -> list[TrustedCA]:
    return list((await session.execute(select(TrustedCA).order_by(TrustedCA.id))).scalars().all())


async def _refresh_with_session(session: AsyncSession, *, force: bool) -> None:
    rows = await _load_rows(session)
    _install_rows(rows, force=force)


async def _reset_cached_targets_async() -> None:
    from app.services.target import TargetService

    await TargetService.areset_instances()


def _reset_cached_targets_sync() -> None:
    from app.services.target import TargetService

    TargetService.reset_instances()


async def _publish_after_mutation(session: AsyncSession, *, before_verify: object) -> None:
    """Re-read committed rows and publish; reset cached targets if trust changed."""
    try:
        await _refresh_with_session(session, force=False)
    except Exception as exc:  # noqa: BLE001 - post-commit refresh must fail closed
        logger.warning(
            "Trusted CA TLS context refresh failed after commit (%s); using public roots only",
            type(exc).__name__,
        )
        set_custom_ca_context(None, digest=bundle_digest(()))
    if tls_verify() is not before_verify:
        await _reset_cached_targets_async()


async def refresh_tls_context(session: AsyncSession | None = None, *, force: bool = False) -> None:
    """Refresh the in-memory TLS context from stored trusted CAs (best effort).

    Rebuilds only when the stored bundle identity changed unless ``force``.
    Serialised with trusted-CA mutations so a concurrent refresh cannot
    overwrite a newer committed snapshot. On any database or construction
    failure the active context fails closed to public roots only.
    """
    async with _serialized_mutation():
        try:
            if session is None:
                from app.db import AsyncSessionLocal

                async with AsyncSessionLocal() as own_session:
                    await _refresh_with_session(own_session, force=force)
            else:
                await _refresh_with_session(session, force=force)
        except Exception as exc:  # noqa: BLE001 - fail closed, never disable TLS verify
            logger.warning(
                "Trusted CA TLS context refresh failed (%s); using public roots only",
                type(exc).__name__,
            )
            set_custom_ca_context(None, digest=bundle_digest(()))


async def refresh_tls_context_and_reset_targets(
    session: AsyncSession | None = None, *, force: bool = False
) -> bool:
    """Refresh TLS before a target operation; drop cached targets if it changed.

    Returns whether the effective TLS verify context changed (and cached
    targets were therefore invalidated).
    """
    before = tls_verify()
    await refresh_tls_context(session, force=force)
    changed = tls_verify() is not before
    if changed:
        await _reset_cached_targets_async()
    return changed


def refresh_tls_context_sync(session_factory: Any | None = None, *, force: bool = False) -> None:
    """Synchronous (Celery worker) variant of :func:`refresh_tls_context`."""
    with _process_lock:
        try:
            if session_factory is not None and hasattr(session_factory, "execute"):
                rows = list(
                    session_factory.execute(select(TrustedCA).order_by(TrustedCA.id))
                    .scalars()
                    .all()
                )
                _install_rows(rows, force=force)
                return
            if session_factory is None:
                from app.db import SessionLocal

                factory = SessionLocal
            else:
                factory = session_factory
            with factory() as db:
                rows = list(db.execute(select(TrustedCA).order_by(TrustedCA.id)).scalars().all())
                _install_rows(rows, force=force)
        except Exception as exc:  # noqa: BLE001 - fail closed, never disable TLS verify
            logger.warning(
                "Trusted CA TLS context refresh failed (%s); using public roots only",
                type(exc).__name__,
            )
            set_custom_ca_context(None, digest=bundle_digest(()))


def refresh_tls_context_sync_and_reset_targets(
    session_factory: Any | None = None, *, force: bool = False
) -> bool:
    """Worker-config variant: refresh TLS and reset cached targets on change."""
    before = tls_verify()
    refresh_tls_context_sync(session_factory, force=force)
    changed = tls_verify() is not before
    if changed:
        _reset_cached_targets_sync()
    return changed


async def list_trusted_cas(session: AsyncSession) -> list[TrustedCA]:
    rows = (
        (
            await session.execute(
                select(TrustedCA).order_by(TrustedCA.created_at.desc(), TrustedCA.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_trusted_ca(session: AsyncSession, ca_id: int) -> TrustedCA:
    row = await session.get(TrustedCA, ca_id)
    if row is None:
        raise NotFoundError("Trusted CA certificate not found")
    return row


async def create_trusted_ca(session: AsyncSession, *, name: str, content: str) -> TrustedCA:
    """Validate, canonicalise, persist and activate one trusted CA bundle."""
    clean_name = _normalize_name(name)
    try:
        parsed = canonicalize_certificate(content)
    except TrustedCAValidationError as exc:
        message = str(exc)
        raise ValidationFailedError(message, details={"content": message}) from exc

    async with _serialized_mutation():
        existing = await _load_rows(session)
        if any(row.fingerprint == parsed.fingerprint for row in existing):
            raise _duplicate_error()

        next_contents = [row.content for row in existing] + [parsed.canonical_pem]
        _build_context_or_raise(next_contents)

        row = TrustedCA(
            name=clean_name,
            content=parsed.canonical_pem,
            fingerprint=parsed.fingerprint,
        )
        session.add(row)
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise _duplicate_error() from exc
        await session.refresh(row)
        before_verify = tls_verify()
        # Re-read committed rows: another process may have committed a
        # different CA while this transaction was in flight, and publication
        # must reflect the committed bundle rather than a pre-commit snapshot.
        await _publish_after_mutation(session, before_verify=before_verify)
        await log_event(
            "settings.trusted_ca_created",
            f"Trusted CA certificate added: {row.name}",
            resource_type="trusted_ca",
            resource_id=str(row.id),
            details={
                "ca_id": row.id,
                "name": row.name,
                "fingerprint": row.fingerprint,
            },
        )
        return row


async def delete_trusted_ca(session: AsyncSession, ca_id: int) -> None:
    """Delete one trusted CA and atomically publish the remaining trust set."""
    async with _serialized_mutation():
        row = await get_trusted_ca(session, ca_id)
        name = row.name
        fingerprint = row.fingerprint

        try:
            await session.delete(row)
            await session.commit()
        except StaleDataError as exc:
            await session.rollback()
            raise NotFoundError("Trusted CA certificate not found") from exc

        before_verify = tls_verify()
        await _publish_after_mutation(session, before_verify=before_verify)
        await log_event(
            "settings.trusted_ca_deleted",
            f"Trusted CA certificate deleted: {name}",
            resource_type="trusted_ca",
            resource_id=str(ca_id),
            details={
                "ca_id": ca_id,
                "name": name,
                "fingerprint": fingerprint,
            },
        )


__all__ = [
    "create_trusted_ca",
    "delete_trusted_ca",
    "get_trusted_ca",
    "list_trusted_cas",
    "refresh_tls_context",
    "refresh_tls_context_and_reset_targets",
    "refresh_tls_context_sync",
    "refresh_tls_context_sync_and_reset_targets",
]
