"""Shared argument schemas for tool registrations.

Keeping descriptions and constraints in one place means the MCP input schema
and the helper signatures cannot drift apart.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

__all__ = [
    "AlbumName",
    "ArtistName",
    "Confirm",
    "EventType",
    "ExecutionId",
    "Limit",
    "MoodId",
    "Page",
    "PlaylistQuery",
    "PlaylistUrl",
    "ProviderFilter",
    "ProviderId",
    "Refresh",
    "RuleId",
    "RunId",
    "ScheduleInterval",
    "SourceId",
    "SyncId",
    "TargetId",
    "TargetPlaylistName",
    "TaskId",
    "TrackTitle",
]

SyncId = Annotated[
    int,
    Field(description="Scheduled-sync or sync-record id.", ge=1),
]

RuleId = Annotated[
    int,
    Field(description="Match-rule id.", ge=1),
]

TaskId = Annotated[
    str,
    Field(
        description="Celery task id returned by a sync trigger (use get_sync_status to poll it).",
        min_length=1,
    ),
]

RunId = Annotated[
    int,
    Field(description="Sync run id.", ge=1),
]

TargetId = Annotated[
    str,
    Field(
        description="Sync target id, for example 'plex' or 'jellyfin' (list_targets shows them).",
        min_length=1,
    ),
]

ProviderId = Annotated[
    str,
    Field(description="Explore provider id from list_explore_providers.", min_length=1),
]

MoodId = Annotated[
    str,
    Field(description="Mood id from list_explore_moods.", min_length=1),
]

PlaylistQuery = Annotated[
    str,
    Field(description="Playlist search text.", min_length=1),
]

EventType = Annotated[
    str,
    Field(description="Audit event-type filter, for example 'sync.started'.", min_length=1),
]

Page = Annotated[
    int,
    Field(description="1-based page number.", ge=1),
]

Limit = Annotated[
    int,
    Field(
        description=(
            "Maximum items to return (default 50). Values above AMPY3_MAX_ROWS "
            "are clamped to that cap."
        ),
        ge=1,
    ),
]

Confirm = Annotated[
    bool,
    Field(description="Must be true to perform this destructive or hard-to-reverse operation."),
]

PlaylistUrl = Annotated[
    str,
    Field(description="Source playlist URL.", min_length=1),
]

ExecutionId = Annotated[
    str | None,
    Field(
        description=(
            "Idempotency key for a sync trigger: reuse it to return the existing "
            "sync instead of starting another one."
        )
    ),
]

TargetPlaylistName = Annotated[
    str | None,
    Field(description="Destination playlist name; the server default applies when omitted."),
]

TrackTitle = Annotated[
    str,
    Field(description="Track title.", min_length=1),
]

ArtistName = Annotated[
    str | None,
    Field(description="Track artist, when known."),
]

AlbumName = Annotated[
    str | None,
    Field(description="Track album, when known."),
]

SourceId = Annotated[
    str | None,
    Field(
        description=(
            "Music source id from list_playlist_sources; the configured default "
            "applies when omitted."
        )
    ),
]

ScheduleInterval = Annotated[
    str,
    Field(
        description="Schedule interval string accepted by Ampy3 (for example 'daily').",
        min_length=1,
    ),
]

ProviderFilter = Annotated[
    str | None,
    Field(description="Explore provider id; all registered providers when omitted."),
]

Refresh = Annotated[
    bool | None,
    Field(description="Bypass cached Explore data when true."),
]
