"""Celery worker tasks and configuration."""

from app.worker.app import celery_app
from app.worker.integration_tasks import (
    dispatch_integration_sweep_task,
    dispatch_reconcile_task,
    lidarr_add_task,
)
from app.worker.tasks import (
    match_track_task,
    sync_playlists_task,
    sync_target_task,
)

__all__ = [
    "celery_app",
    "sync_playlists_task",
    "sync_target_task",
    "match_track_task",
    "dispatch_reconcile_task",
    "dispatch_integration_sweep_task",
    "lidarr_add_task",
]
