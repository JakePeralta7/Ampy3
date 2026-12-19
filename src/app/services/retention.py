"""Bounded retention sweep for sync-run history and the audit log.

``sync_runs`` (with their ``sync_run_tracks`` snapshots) and ``audit_log``
grow without bound in a long-lived deployment. :func:`run_retention_sweep`
deletes terminal rows older than the configured ages in bounded batches
(one DELETE per batch, committed per batch) so a large backlog never
holds a long-running transaction or lock. The loop drains a backlog
batch by batch; if the Celery task time limit interrupts it, committed
batches stay deleted and the remainder is picked up on the next run.

T61b census disposition: those per-batch commits are the named
PER-BATCH DURABLE CHECKPOINT for this sweep — preserved by design, not
converted to a flush-only UoW join. A sweep that rolled back as one
transaction (or joined a caller's transaction and committed it per
batch) would either hold locks for the whole backlog or commit work
its caller did not own; the batch is the unit of durability here.

Safety rails:

* ``running``/``pending`` runs are never deleted — only terminal rows.
* The newest run per ``(sync_id, target_id)`` is always kept, even when
  older than the cutoff, so a dormant schedule's history never vanishes
  entirely and the pipeline view still shows its last state.
* Child rows (``sync_run_tracks`` / ``sync_run_track_targets``) go away
  through the database ``ON DELETE CASCADE`` foreign keys.

The sweep is gated by the UI-owned ``settings.history_retention_enabled``
(default on) and runs daily from the ``prune_history_task`` Celery task
(enqueued by the web-process SchedulerService); it can also be called
directly by an operator. Retention settings are read by each process at
startup, so worker changes apply after a worker restart. See docs/operations/monitoring.md.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.orm import Session, aliased

from src.app.models import AuditLog, SyncRun

logger = logging.getLogger(__name__)

_ACTIVE_RUN_STATUSES = ("running", "pending")


def prune_sync_runs(session: Session, *, older_than: datetime, batch_size: int) -> int:
    """Delete terminal, non-latest runs older than *older_than*, in batches.

    A run survives the sweep when any newer run exists for the same
    ``(sync_id, target_id)`` (``(created_at, id)`` ordering), so the
    newest run per target is kept regardless of age.
    """
    newer = aliased(SyncRun)
    has_newer = exists(
        select(1).where(
            newer.sync_id == SyncRun.sync_id,
            newer.target_id == SyncRun.target_id,
            or_(
                newer.created_at > SyncRun.created_at,
                and_(
                    newer.created_at == SyncRun.created_at,
                    newer.id > SyncRun.id,
                ),
            ),
        )
    )
    total = 0
    while True:
        ids = (
            session.execute(
                select(SyncRun.id)
                .where(
                    SyncRun.created_at < older_than,
                    SyncRun.status.notin_(_ACTIVE_RUN_STATUSES),
                    # Prunable only when a newer run exists for the same
                    # (sync, target): the newest run per target is kept.
                    has_newer,
                )
                .order_by(SyncRun.created_at, SyncRun.id)
                .limit(batch_size)
            )
            .scalars()
            .all()
        )
        if not ids:
            break
        session.execute(delete(SyncRun).where(SyncRun.id.in_(ids)))
        session.commit()
        total += len(ids)
        if len(ids) < batch_size:
            break
    return total


def prune_audit_log(session: Session, *, older_than: datetime, batch_size: int) -> int:
    """Delete audit rows older than *older_than*, in batches."""
    total = 0
    while True:
        ids = (
            session.execute(
                select(AuditLog.id)
                .where(AuditLog.created_at < older_than)
                .order_by(AuditLog.created_at, AuditLog.id)
                .limit(batch_size)
            )
            .scalars()
            .all()
        )
        if not ids:
            break
        session.execute(delete(AuditLog).where(AuditLog.id.in_(ids)))
        session.commit()
        total += len(ids)
        if len(ids) < batch_size:
            break
    return total


def run_retention_sweep(
    *,
    session_factory: Any = None,
    now: datetime | None = None,
    sync_run_days: int | None = None,
    audit_log_days: int | None = None,
    batch_size: int | None = None,
) -> dict[str, int]:
    """Run one bounded retention sweep; returns deleted-row counts.

    Defaults come from ``settings`` (UI-owned retention settings).
    ``session_factory`` is injectable for tests; the production default
    is the sync ``SessionLocal`` used by Celery workers.
    """
    from src.app.settings_context import current_settings

    if session_factory is None:
        from src.app.db import SessionLocal

        session_factory = SessionLocal
    current = current_settings()
    reference = now or datetime.now(UTC)
    effective_batch = max(1, batch_size or current.retention_batch_size)
    run_days = sync_run_days if sync_run_days is not None else current.sync_run_retention_days
    audit_days = audit_log_days if audit_log_days is not None else current.audit_log_retention_days

    with session_factory() as session:
        deleted_runs = prune_sync_runs(
            session,
            older_than=reference - timedelta(days=run_days),
            batch_size=effective_batch,
        )
        deleted_audit = prune_audit_log(
            session,
            older_than=reference - timedelta(days=audit_days),
            batch_size=effective_batch,
        )

    counts = {"sync_runs": deleted_runs, "audit_log": deleted_audit}
    logger.info("Retention sweep deleted %s", counts)
    return counts


__all__ = ["prune_audit_log", "prune_sync_runs", "run_retention_sweep"]
