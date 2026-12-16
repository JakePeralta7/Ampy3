"""Celery application configuration."""

import asyncio
import logging
from typing import Any

from celery import Celery
from celery.signals import worker_init

from src.app.core.startup import load_settings_overrides_sync, validate_worker_startup
from src.app.log_config import setup_logging
from src.app.settings import settings

logger = logging.getLogger(__name__)

# Bootstrap value captured at import (the env is not a live source for the
# UI-owned celery_worker_concurrency). worker_init compares against it so an
# explicit CLI --concurrency override still wins over the stored setting.
_BOOTSTRAP_WORKER_CONCURRENCY = settings.celery_worker_concurrency


def _load_db_settings_overrides() -> bool | None:
    """Load DB-backed settings through the shared startup path.

    Returns whether the ``secret_key`` row exists, or ``None`` when the config
    table could not be read (e.g. before migrations). The entrypoint waits for
    a configured database, so ``None`` is only a safety valve for local use.
    """
    overrides = load_settings_overrides_sync()
    if overrides is None:
        return None
    # Rebuild the worker engines with stored DB pool/statement timeouts before
    # any task runs (best-effort; a rebuild failure keeps the bootstrap pool).
    try:
        from src.app.db import reconfigure_engines_sync

        reconfigure_engines_sync()
    except Exception as exc:  # pragma: no cover - best effort
        logger.warning("Could not apply stored database pool settings: %s", exc)
    return "secret_key" in overrides


def _validate_startup(configured: bool | None) -> None:
    """Delegate to the same validator the API lifespan uses."""
    validate_worker_startup(configured)


# Celery signal handlers
@worker_init.connect
def _on_worker_init(sender: Any = None, **kwargs: Any) -> None:
    """Load DB settings when worker process starts (after fork)."""
    # Load settings from DB (worker only starts after app:configured signal)
    configured = _load_db_settings_overrides()
    _validate_startup(configured)

    # A configured instance's schema is Alembic-managed, so bring it to head
    # under the same session advisory lock web startup uses (init_db);
    # concurrent web/worker/migrate.py starters serialise instead of racing.
    # Fresh (False) and unreadable-DB (None) states keep the existing
    # safety valve: web owns fresh bootstrap, and the entrypoint gates
    # Celery on a configured database in compose.
    if configured:
        from src.app.db import upgrade_to_head

        asyncio.run(upgrade_to_head())

    # Apply the UI-owned startup-bound worker settings loaded from the config
    # table: logging level/format and worker concurrency (saved changes take
    # effect on the next worker restart). A concurrency value differing from
    # the bootstrap default (e.g. an explicit CLI override) is preserved.
    setup_logging(level=settings.celery_log_level, log_format=settings.log_format)
    celery_app.conf.worker_concurrency = settings.celery_worker_concurrency
    if sender is not None and getattr(sender, "concurrency", None) == _BOOTSTRAP_WORKER_CONCURRENCY:
        sender.concurrency = settings.celery_worker_concurrency

    # Close runs whose worker died mid-execution; without this they stay
    # "running" forever because timed-out tasks are acked, not redelivered.
    from src.app.worker.recovery import reap_orphaned_runs_safely

    reap_orphaned_runs_safely()


# Initialize Celery app (no module-level side effects)
celery_app = Celery(
    "ampy3",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    result_expires=604800,  # 7 days — finished tasks must stay queryable, not flip back to PENDING
    task_acks_late=True,
    task_acks_on_failure=True,
    task_acks_on_timeout=True,
    task_reject_on_worker_lost=True,
    task_time_limit=3600,
    task_soft_time_limit=3480,
    worker_prefetch_multiplier=1,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_hijack_root_logger=False,
    worker_log_color=False,
    worker_concurrency=settings.celery_worker_concurrency,
)

celery_app.conf.broker_transport_options = {
    "visibility_timeout": 14400,  # 4h — messages become visible to other workers after worker death
}
