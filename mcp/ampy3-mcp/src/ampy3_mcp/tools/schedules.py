"""Schedule tools: CRUD, bulk actions, scheduler reload and sync-now."""

from __future__ import annotations

from typing import Any

from ampy3_client.models import (
    BulkDeleteInput,
    BulkSyncNowInput,
    BulkToggleActiveInput,
    CreateScheduledSyncInput,
    UpdateScheduledSyncInput,
)

from ampy3_mcp import runtime
from ampy3_mcp.results import DeletedResult
from ampy3_mcp.schema import Confirm, PlaylistUrl, ScheduleInterval, SyncId, TargetPlaylistName
from ampy3_mcp.tools._shared import Client, deleted, one, payload, write

__all__ = [
    "do_bulk_delete_schedules",
    "do_bulk_sync_now",
    "do_bulk_toggle_schedules",
    "do_create_schedule",
    "do_delete_schedule",
    "do_get_schedule",
    "do_list_schedules",
    "do_reload_scheduler",
    "do_sync_schedule_now",
    "do_update_schedule",
    "get_schedule",
    "list_schedules",
    "register_writes",
]


def _compact(**values: Any) -> dict[str, Any]:
    """Drop unset (None) body members so the API sees omitted, not null."""
    return {name: value for name, value in values.items() if value is not None}


@runtime.ampy3_errors
def do_list_schedules(client: Client, active_only: bool | None = None) -> Any:
    return payload(client, "schedules.list", query={"active_only": active_only})


@runtime.ampy3_errors
def do_get_schedule(client: Client, sync_id: int) -> dict[str, Any]:
    return one(client, "schedules.get", path_params={"sync_id": sync_id})


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_schedules(active_only: bool | None = None) -> Any:
    """List scheduled syncs (optional active_only filter)."""
    return do_list_schedules(runtime.get_client(), active_only)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_schedule(sync_id: SyncId) -> dict[str, Any]:
    """Get one scheduled sync by id."""
    return do_get_schedule(runtime.get_client(), sync_id)


@runtime.ampy3_errors
def do_create_schedule(
    client: Client,
    schedule_interval: str,
    source: str,
    source_url: str,
    target_playlist_name: str,
    target_ids: list[str] | None = None,
) -> dict[str, Any]:
    body = CreateScheduledSyncInput(
        **_compact(
            schedule_interval=schedule_interval,
            source=source,
            source_url=source_url,
            target_playlist_name=target_playlist_name,
            target_ids=target_ids,
        )
    )
    return write(client, "schedules.create", body=body)


@runtime.ampy3_errors
def do_update_schedule(
    client: Client,
    sync_id: int,
    is_active: bool | None = None,
    schedule_interval: str | None = None,
    target_ids: list[str] | None = None,
    target_playlist_name: str | None = None,
) -> dict[str, Any]:
    body = UpdateScheduledSyncInput(
        **_compact(
            is_active=is_active,
            schedule_interval=schedule_interval,
            target_ids=target_ids,
            target_playlist_name=target_playlist_name,
        )
    )
    return write(client, "schedules.update", path_params={"sync_id": sync_id}, body=body)


@runtime.ampy3_errors
def do_delete_schedule(client: Client, sync_id: int, confirm: bool = False) -> DeletedResult:
    runtime.require_confirm(confirm, "delete_schedule")
    return deleted(client, "schedules.delete", path_params={"sync_id": sync_id})


@runtime.ampy3_errors
def do_bulk_delete_schedules(
    client: Client, ids: list[int], confirm: bool = False
) -> dict[str, Any]:
    runtime.require_confirm(confirm, "bulk_delete_schedules")
    return write(client, "schedules.bulk_delete", body=BulkDeleteInput(ids=ids))


@runtime.ampy3_errors
def do_bulk_sync_now(client: Client, ids: list[int]) -> dict[str, Any]:
    return write(client, "schedules.bulk_sync_now", body=BulkSyncNowInput(ids=ids))


@runtime.ampy3_errors
def do_bulk_toggle_schedules(client: Client, ids: list[int], is_active: bool) -> dict[str, Any]:
    body = BulkToggleActiveInput(ids=ids, is_active=is_active)
    return write(client, "schedules.bulk_toggle_active", body=body)


@runtime.ampy3_errors
def do_reload_scheduler(client: Client) -> dict[str, Any]:
    return write(client, "schedules.reload_scheduler")


@runtime.ampy3_errors
def do_sync_schedule_now(client: Client, sync_id: int) -> dict[str, Any]:
    return write(client, "schedules.sync_now", path_params={"sync_id": sync_id})


def _register_create_schedule() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def create_schedule(
        schedule_interval: ScheduleInterval,
        source: str,
        source_url: PlaylistUrl,
        target_playlist_name: str,
        target_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a scheduled sync from a source URL to a target playlist."""
        return do_create_schedule(
            runtime.get_client(),
            schedule_interval,
            source,
            source_url,
            target_playlist_name,
            target_ids,
        )


def _register_update_schedule() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def update_schedule(
        sync_id: SyncId,
        is_active: bool | None = None,
        schedule_interval: ScheduleInterval | None = None,
        target_ids: list[str] | None = None,
        target_playlist_name: TargetPlaylistName = None,
    ) -> dict[str, Any]:
        """Update a scheduled sync (omitted fields are left unchanged)."""
        return do_update_schedule(
            runtime.get_client(),
            sync_id,
            is_active,
            schedule_interval,
            target_ids,
            target_playlist_name,
        )


def _register_delete_schedule() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_DESTRUCTIVE)
    def delete_schedule(sync_id: SyncId, confirm: Confirm = False) -> DeletedResult:
        """Delete a scheduled sync (requires confirm=true)."""
        return do_delete_schedule(runtime.get_client(), sync_id, confirm)


def _register_bulk_delete_schedules() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_DESTRUCTIVE)
    def bulk_delete_schedules(ids: list[int], confirm: Confirm = False) -> dict[str, Any]:
        """Bulk-delete scheduled syncs by id (requires confirm=true)."""
        return do_bulk_delete_schedules(runtime.get_client(), ids, confirm)


def _register_bulk_sync_now() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def bulk_sync_now(ids: list[int]) -> dict[str, Any]:
        """Trigger several scheduled syncs now by id."""
        return do_bulk_sync_now(runtime.get_client(), ids)


def _register_bulk_toggle_schedules() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def bulk_toggle_schedules(ids: list[int], is_active: bool) -> dict[str, Any]:
        """Bulk-enable (true) or disable (false) scheduled syncs by id."""
        return do_bulk_toggle_schedules(runtime.get_client(), ids, is_active)


def _register_reload_scheduler() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def reload_scheduler() -> dict[str, Any]:
        """Reload the scheduler from persisted schedules."""
        return do_reload_scheduler(runtime.get_client())


def _register_sync_schedule_now() -> None:
    @runtime.mcp.tool(annotations=runtime.WRITE_SAFE)
    def sync_schedule_now(sync_id: SyncId) -> dict[str, Any]:
        """Trigger one scheduled sync now."""
        return do_sync_schedule_now(runtime.get_client(), sync_id)


_WRITE_REGISTRARS = (
    _register_create_schedule,
    _register_update_schedule,
    _register_delete_schedule,
    _register_bulk_delete_schedules,
    _register_bulk_sync_now,
    _register_bulk_toggle_schedules,
    _register_reload_scheduler,
    _register_sync_schedule_now,
)


def register_writes() -> None:
    """Register this domain's write tools (idempotency is handled centrally)."""
    for register in _WRITE_REGISTRARS:
        register()
