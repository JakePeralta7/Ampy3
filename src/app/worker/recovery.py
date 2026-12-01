"""Recovery for state left behind by workers that died mid-run.

A worker killed by the hard time limit is acked (``task_acks_on_failure_or_timeout``),
so its ``SyncRun`` row stays ``running`` forever: the UI polls a pipeline that
will never advance and the schedule never reports the failure. The sweep below
runs once per worker start and closes those rows.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from src.app.db import SessionLocal
from src.app.models import SyncRun

logger = logging.getLogger(__name__)

STALE_RUN_MESSAGE = "Recovered stale run: worker exited before the run completed"


def _stale_cutoff(now: datetime | None = None, *, grace_seconds: int = 300) -> datetime:
    """Runs older than the hard time limit plus a grace window are orphans."""
    from src.app.worker.app import celery_app

    limit = celery_app.conf.task_time_limit or 3600
    return (now or datetime.now(UTC)) - timedelta(seconds=int(limit) + grace_seconds)


def reap_orphaned_runs(
    *,
    now: datetime | None = None,
    session_factory=None,  # noqa: ANN001
) -> int:
    """Mark ``running`` runs older than the hard time limit as failed.

    Returns the number of rows recovered. The cutoff deliberately exceeds the
    task time limit so a run that is merely slow on another worker is never
    failed out from under itself.
    """
    cutoff = _stale_cutoff(now)
    factory = session_factory or SessionLocal
    with factory() as session:
        result = session.execute(
            update(SyncRun)
            .where(SyncRun.status == "running", SyncRun.created_at < cutoff)
            .values(status="failed", error_message=STALE_RUN_MESSAGE)
        )
        session.commit()
        recovered = result.rowcount or 0

    if recovered:
        logger.warning("Recovered %d stale running sync run(s) on worker start", recovered)
    return recovered


def reap_orphaned_runs_safely() -> None:
    """Best-effort sweep used at worker startup.

    Never blocks startup: an unmigrated or unreachable database is logged and
    ignored, because the entrypoint still needs to bring the worker up.
    """
    try:
        reap_orphaned_runs()
    except Exception as e:
        logger.warning("Could not reap stale sync runs at startup: %s", e)
