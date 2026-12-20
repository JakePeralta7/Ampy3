"""Sync tools: status, history, diff, pipeline, tracks and matching."""

from __future__ import annotations

from typing import Any

from ampy3_client.models import MatchTrackInput, SyncTriggerRequest

from ampy3_mcp import runtime
from ampy3_mcp.results import ListResult
from ampy3_mcp.schema import (
    AlbumName,
    ArtistName,
    ExecutionId,
    Limit,
    Page,
    PlaylistUrl,
    RunId,
    SourceId,
    SyncId,
    TargetId,
    TargetPlaylistName,
    TaskId,
    TrackTitle,
)
from ampy3_mcp.tools._shared import Client, one, paged, payload, write

__all__ = [
    "do_get_sync_diff",
    "do_get_sync_open_url",
    "do_get_sync_pipeline",
    "do_get_sync_status",
    "do_list_sync_history",
    "do_list_sync_tracks",
    "do_list_unmatched_tracks",
    "do_match_track",
    "do_trigger_sync",
    "get_sync_diff",
    "get_sync_open_url",
    "get_sync_pipeline",
    "get_sync_status",
    "list_sync_history",
    "list_sync_tracks",
    "list_unmatched_tracks",
    "register_writes",
]


def _compact(**values: Any) -> dict[str, Any]:
    """Drop unset (None) body members so the API sees omitted, not null."""
    return {name: value for name, value in values.items() if value is not None}


@runtime.ampy3_errors
def do_get_sync_status(client: Client, task_id: str) -> dict[str, Any]:
    return one(client, "syncs.status", path_params={"task_id": task_id})


@runtime.ampy3_errors
def do_list_unmatched_tracks(client: Client, limit: int | None = None) -> Any:
    effective = None if limit is None else min(limit, runtime.get_max_rows())
    return payload(client, "syncs.unmatched_tracks", query={"limit": effective})


@runtime.ampy3_errors
def do_get_sync_diff(client: Client, sync_id: int, from_run: int, to_run: int) -> dict[str, Any]:
    return one(
        client,
        "syncs.diff",
        path_params={"sync_id": sync_id},
        query={"from_run": from_run, "to_run": to_run},
    )


@runtime.ampy3_errors
def do_list_sync_history(
    client: Client, sync_id: int, page: int = 1, limit: int = 50
) -> ListResult:
    return paged(client, "syncs.history", path_params={"sync_id": sync_id}, page=page, limit=limit)


@runtime.ampy3_errors
def do_get_sync_open_url(
    client: Client, sync_id: int, target_id: str | None = None
) -> dict[str, Any]:
    return one(
        client,
        "syncs.open_url",
        path_params={"sync_id": sync_id},
        query={"target_id": target_id},
    )


@runtime.ampy3_errors
def do_get_sync_pipeline(client: Client, sync_id: int, run_id: int | None = None) -> dict[str, Any]:
    return one(
        client,
        "syncs.pipeline",
        path_params={"sync_id": sync_id},
        query={"run_id": run_id},
    )


@runtime.ampy3_errors
def do_list_sync_tracks(client: Client, sync_id: int, page: int = 1, limit: int = 50) -> ListResult:
    return paged(client, "syncs.tracks", path_params={"sync_id": sync_id}, page=page, limit=limit)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_sync_status(task_id: TaskId) -> dict[str, Any]:
    """Celery status payload for a sync task id."""
    return do_get_sync_status(runtime.get_client(), task_id)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_unmatched_tracks(limit: Limit | None = None) -> Any:
    """Unmatched tracks from recent syncs (optional limit)."""
    return do_list_unmatched_tracks(runtime.get_client(), limit)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_sync_diff(sync_id: SyncId, from_run: RunId, to_run: RunId) -> dict[str, Any]:
    """Diff two runs of one sync (added, removed and unchanged tracks)."""
    return do_get_sync_diff(runtime.get_client(), sync_id, from_run, to_run)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_sync_history(sync_id: SyncId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """Run history for one sync (paginated ListResult)."""
    return do_list_sync_history(runtime.get_client(), sync_id, page, limit)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_sync_open_url(sync_id: SyncId, target_id: TargetId | None = None) -> dict[str, Any]:
    """URL to open a synced playlist in the target's web app."""
    return do_get_sync_open_url(runtime.get_client(), sync_id, target_id)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_sync_pipeline(sync_id: SyncId, run_id: RunId | None = None) -> dict[str, Any]:
    """Pipeline view for one sync execution (optional run id)."""
    return do_get_sync_pipeline(runtime.get_client(), sync_id, run_id)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_sync_tracks(sync_id: SyncId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """Track listing for a sync record (paginated ListResult)."""
    return do_list_sync_tracks(runtime.get_client(), sync_id, page, limit)


@runtime.ampy3_errors
def do_trigger_sync(
    client: Client,
    playlist_url: str,
    execution_id: str | None = None,
    schedule_id: int | None = None,
    source: str | None = None,
    target_id: str | None = None,
    target_playlist_name: str | None = None,
) -> dict[str, Any]:
    body = SyncTriggerRequest(
        **_compact(
            playlist_url=playlist_url,
            execution_id=execution_id,
            schedule_id=schedule_id,
            source=source,
            target_id=target_id,
            target_playlist_name=target_playlist_name,
        )
    )
    return write(client, "syncs.trigger", body=body)


@runtime.ampy3_errors
def do_match_track(
    client: Client,
    sync_id: int,
    title: str,
    artist_name: str | None = None,
    album_name: str | None = None,
    target_id: str | None = None,
    item_id: str | None = None,
) -> dict[str, Any]:
    body = MatchTrackInput(**_compact(title=title, artist_name=artist_name, album_name=album_name))
    return write(
        client,
        "syncs.match_track",
        path_params={"sync_id": sync_id},
        query={"target_id": target_id, "item_id": item_id},
        body=body,
    )


def _register_trigger_sync() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def trigger_sync(
        playlist_url: PlaylistUrl,
        execution_id: ExecutionId = None,
        schedule_id: int | None = None,
        source: SourceId = None,
        target_id: TargetId | None = None,
        target_playlist_name: TargetPlaylistName = None,
    ) -> dict[str, Any]:
        """Trigger a sync; reuse execution_id to make it idempotent."""
        return do_trigger_sync(
            runtime.get_client(),
            playlist_url,
            execution_id,
            schedule_id,
            source,
            target_id,
            target_playlist_name,
        )


def _register_match_track() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def match_track(
        sync_id: SyncId,
        title: TrackTitle,
        artist_name: ArtistName = None,
        album_name: AlbumName = None,
        target_id: TargetId | None = None,
        item_id: str | None = None,
    ) -> dict[str, Any]:
        """Match one track to a target library item (manual correction)."""
        return do_match_track(
            runtime.get_client(), sync_id, title, artist_name, album_name, target_id, item_id
        )


_WRITE_REGISTRARS = (_register_trigger_sync, _register_match_track)


def register_writes() -> None:
    """Register this domain's write tools (idempotency is handled centrally)."""
    for register in _WRITE_REGISTRARS:
        register()
