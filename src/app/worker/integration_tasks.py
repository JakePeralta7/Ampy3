"""Celery tasks for the optional Dispatch integration delivery outbox."""

from __future__ import annotations

import logging

from src.app.worker.app import celery_app

logger = logging.getLogger(__name__)


def _refresh_integration_config() -> None:
    """Best-effort per-process config/crypto refresh before integration work."""
    try:
        from src.app.worker.tasks import _refresh_config_if_changed

        _refresh_config_if_changed()
    except Exception:
        logger.warning("Dispatch integration config refresh failed", exc_info=True)


@celery_app.task(bind=True, name="dispatch_reconcile_task", max_retries=0)
def dispatch_reconcile_task(self, delivery_id: int):
    """Process one durable Dispatch delivery.

    Delivery retries are owned by the durable outbox (next_attempt_at/backoff
    and the daily sweep), never by Celery retries.
    """
    _refresh_integration_config()
    from src.app.services import integration_service

    outcome = integration_service.process_delivery(delivery_id)
    return {"status": "SUCCESS", "delivery_id": delivery_id, "outcome": outcome}


@celery_app.task(bind=True, name="dispatch_integration_sweep_task", max_retries=0)
def dispatch_integration_sweep_task(self):
    """Daily sweep: recover stale leases, process due rows and prune history."""
    _refresh_integration_config()
    from src.app.services import integration_service

    sweep = integration_service.sweep_dispatch_deliveries()
    retention = integration_service.run_dispatch_retention_sweep()
    return {"status": "SUCCESS", "sweep": sweep, "retention": retention}
