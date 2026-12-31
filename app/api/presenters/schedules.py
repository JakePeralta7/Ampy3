"""API presentation for schedule responses.

The service layer returns ORM rows; the HTTP shape is built only here.
"""

from __future__ import annotations

from app.models import ScheduledPlaylistSync
from app.schemas.schedules import ScheduledSyncOut
from app.services.dashboard_protocol import schedule_to_dict


def schedule_to_out(model: ScheduledPlaylistSync) -> ScheduledSyncOut:
    """Convert a schedule row to its API representation.

    The canonical wire dict is shared with the dashboard WebSocket protocol
    (``app.services.dashboard_protocol.schedule_to_dict``) so REST and
    realtime payloads cannot drift.
    """
    return ScheduledSyncOut(**schedule_to_dict(model))
