"""API presentation for schedule responses.

The service layer returns ORM rows; the HTTP shape is built only here.
"""

from __future__ import annotations

from src.app.models import ScheduledPlaylistSync
from src.app.schemas.schedules import ScheduledSyncOut


def schedule_to_out(model: ScheduledPlaylistSync) -> ScheduledSyncOut:
    """Convert a schedule row to its API representation.

    The running flag comes from the ``_running_exists`` transient set by
    ``schedule_service.list_schedules`` (SQL EXISTS) when present; otherwise
    it is derived from the already-loaded ``runs`` collection.
    """
    running_flag = getattr(model, "_running_exists", None)
    if running_flag is None:
        running_run = next((r for r in model.runs if r.status == "running"), None)
        running_flag = running_run is not None
    return ScheduledSyncOut(
        id=model.id,
        source=model.source,
        target_ids=model.target_ids,
        source_url=model.source_url,
        target_playlist_name=model.target_playlist_name,
        schedule_interval=model.schedule_interval,
        is_active=model.is_active,
        last_synced_at=model.last_synced_at.isoformat() if model.last_synced_at else None,
        next_sync_at=model.next_sync_at.isoformat() if model.next_sync_at else None,
        created_at=model.created_at.isoformat() if model.created_at else None,
        updated_at=model.updated_at.isoformat() if model.updated_at else None,
        error_message=model.error_message,
        status="running" if running_flag else None,
    )
