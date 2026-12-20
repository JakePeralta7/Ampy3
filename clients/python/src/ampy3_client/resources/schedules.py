"""Schedule resource: CRUD, bulk actions, reload and sync-now."""

from __future__ import annotations

from ..models import (
    BulkDeleteInput,
    BulkSyncNowInput,
    BulkToggleActiveInput,
    CreateScheduledSyncInput,
    UpdateScheduledSyncInput,
)
from .base import Resource, operation

__all__ = ["SchedulesResource"]


class SchedulesResource[T](Resource[T]):
    """Scheduled-sync reads and writes."""

    @operation("schedules.list")
    def list(self, *, active_only: bool | None = None) -> T:
        """List scheduled syncs."""
        return self._execute("schedules.list", query={"active_only": active_only})

    @operation("schedules.create")
    def create(self, body: CreateScheduledSyncInput) -> T:
        """Create a scheduled sync."""
        return self._execute("schedules.create", body=body)

    @operation("schedules.bulk_delete")
    def bulk_delete(self, body: BulkDeleteInput) -> T:
        """Bulk-delete scheduled syncs (destructive; not retried)."""
        return self._execute("schedules.bulk_delete", body=body)

    @operation("schedules.bulk_sync_now")
    def bulk_sync_now(self, body: BulkSyncNowInput) -> T:
        """Trigger several scheduled syncs now."""
        return self._execute("schedules.bulk_sync_now", body=body)

    @operation("schedules.bulk_toggle_active")
    def bulk_toggle_active(self, body: BulkToggleActiveInput) -> T:
        """Bulk-enable or disable scheduled syncs."""
        return self._execute("schedules.bulk_toggle_active", body=body)

    @operation("schedules.reload_scheduler")
    def reload_scheduler(self) -> T:
        """Reload the scheduler from persisted schedules."""
        return self._execute("schedules.reload_scheduler")

    @operation("schedules.delete")
    def delete(self, sync_id: int) -> T:
        """Delete a scheduled sync."""
        return self._execute("schedules.delete", path_params={"sync_id": sync_id})

    @operation("schedules.get")
    def get(self, sync_id: int) -> T:
        """Get one scheduled sync."""
        return self._execute("schedules.get", path_params={"sync_id": sync_id})

    @operation("schedules.update")
    def update(self, sync_id: int, body: UpdateScheduledSyncInput) -> T:
        """Update a scheduled sync."""
        return self._execute("schedules.update", path_params={"sync_id": sync_id}, body=body)

    @operation("schedules.sync_now")
    def sync_now(self, sync_id: int) -> T:
        """Trigger one scheduled sync now."""
        return self._execute("schedules.sync_now", path_params={"sync_id": sync_id})
