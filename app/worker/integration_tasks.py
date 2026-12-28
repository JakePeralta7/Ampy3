"""Celery tasks for the optional Dispatch integration delivery outbox."""

from __future__ import annotations

import logging

from app.worker.app import celery_app

logger = logging.getLogger(__name__)


def _refresh_integration_config() -> None:
    """Best-effort per-process config/crypto refresh before integration work."""
    try:
        from app.worker.tasks import _refresh_config_if_changed

        _refresh_config_if_changed()
    except Exception:
        logger.warning("Dispatch integration config refresh failed", exc_info=True)


def _refresh_tls_context() -> None:
    """Best-effort per-process trusted-CA refresh before outbound integration work."""
    try:
        from app.services.trusted_cas import refresh_tls_context_sync_and_reset_targets

        refresh_tls_context_sync_and_reset_targets()
    except Exception:
        logger.warning("Trusted CA TLS context refresh failed", exc_info=True)


@celery_app.task(bind=True, name="dispatch_reconcile_task", max_retries=0)
def dispatch_reconcile_task(self, delivery_id: int):
    """Process one durable Dispatch delivery.

    Delivery retries are owned by the durable outbox (next_attempt_at/backoff
    and the daily sweep), never by Celery retries.
    """
    _refresh_integration_config()
    from app.services import integration_service

    outcome = integration_service.process_delivery(delivery_id)
    return {"status": "SUCCESS", "delivery_id": delivery_id, "outcome": outcome}


@celery_app.task(bind=True, name="lidarr_add_task", max_retries=0)
def lidarr_add_task(self, run_id: int):
    """Process one durable Lidarr artist-add run (bounded retries live in DB)."""
    _refresh_integration_config()
    _refresh_tls_context()
    from app.services import lidarr_service

    outcome = lidarr_service.process_lidarr_add_run(run_id)
    return {"status": "SUCCESS", "delivery_id": run_id, "outcome": outcome}


@celery_app.task(bind=True, name="dispatch_integration_sweep_task", max_retries=0)
def dispatch_integration_sweep_task(self):
    """Daily sweep: recover stale leases, process due rows and prune history."""
    _refresh_integration_config()
    _refresh_tls_context()
    from app.services import integration_service, lidarr_service

    sweep = integration_service.sweep_dispatch_deliveries()
    retention = integration_service.run_dispatch_retention_sweep()
    try:
        lidarr = lidarr_service.sweep_lidarr_add_runs()
    except Exception:
        logger.warning("Lidarr add-run sweep failed", exc_info=True)
        lidarr = {"recovered": 0, "due": 0, "outcomes": {}}
    return {"status": "SUCCESS", "sweep": sweep, "retention": retention, "lidarr": lidarr}
