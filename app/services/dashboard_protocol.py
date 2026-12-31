"""Protocol v1 envelopes and schedule presentation for the dashboard WebSocket.

Kept free of HTTP schemas so the API presenter and the background worker bridge
share one canonical schedule shape without coupling the service layer to
``app.schemas``. The wire envelope is intentionally versioned independently of
the REST API version.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.models import ScheduledPlaylistSync

DASHBOARD_TOPIC = "dashboard"
PROTOCOL_VERSION = 1

DASHBOARD_SNAPSHOT_TYPE = "dashboard.snapshot"
DASHBOARD_DELTA_TYPE = "dashboard.delta"
DASHBOARD_HEARTBEAT_TYPE = "dashboard.heartbeat"

DASHBOARD_EVENTS_CHANNEL = "ampy3:dashboard:events"


def utc_now_iso() -> str:
    """Current UTC time as an ISO-8601 string (server-side clock)."""
    return datetime.now(UTC).isoformat()


def schedule_to_dict(model: ScheduledPlaylistSync) -> dict[str, Any]:
    """Serialize a schedule row to the ``ScheduledSyncOut`` wire shape.

    Mirrors :func:`app.api.presenters.schedules.schedule_to_out`; the presenter
    delegates here so REST and WebSocket shapes cannot drift. The running flag
    comes from ``_running_exists`` (set by the list query's SQL EXISTS) when
    present; otherwise it is derived from the already-loaded ``runs``
    collection.
    """
    running_flag = getattr(model, "_running_exists", None)
    if running_flag is None:
        runs = getattr(model, "runs", ())
        running_flag = any(getattr(run, "status", None) == "running" for run in runs)
    return {
        "id": model.id,
        "source": model.source,
        "target_ids": list(model.target_ids),
        "source_url": model.source_url,
        "target_playlist_name": model.target_playlist_name,
        "schedule_interval": model.schedule_interval,
        "is_active": model.is_active,
        "last_synced_at": model.last_synced_at.isoformat() if model.last_synced_at else None,
        "next_sync_at": model.next_sync_at.isoformat() if model.next_sync_at else None,
        "created_at": model.created_at.isoformat() if model.created_at else None,
        "updated_at": model.updated_at.isoformat() if model.updated_at else None,
        "error_message": model.error_message,
        "status": "running" if running_flag else None,
    }


def source_catalog() -> list[dict[str, str]]:
    """Sanitized source labels for the dashboard (id + name only, no secrets)."""
    from app.core.sources.registry import SourceRegistry

    return [
        {"id": str(source.get("id", "")), "name": str(source.get("name", ""))}
        for source in SourceRegistry.list_sources()
    ]


def dashboard_envelope(
    message_type: str,
    data: dict[str, Any],
    *,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Build a protocol v1 dashboard envelope."""
    return {
        "v": PROTOCOL_VERSION,
        "type": message_type,
        "topic": DASHBOARD_TOPIC,
        "ts": timestamp or utc_now_iso(),
        "data": data,
    }
