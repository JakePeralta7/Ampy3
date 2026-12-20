"""Sync resource: trigger, status, history, diff, pipeline, tracks and matching."""

from __future__ import annotations

from ..models import MatchTrackInput, SyncTriggerRequest
from .base import Resource, operation

__all__ = ["SyncsResource"]


class SyncsResource[T](Resource[T]):
    """Sync reads and writes."""

    @operation("syncs.trigger")
    def trigger(self, body: SyncTriggerRequest) -> T:
        """Trigger a sync.

        Set ``execution_id`` on the body to make the call idempotent: the same
        key for the same request target returns the existing sync instead of
        starting another one.
        """
        return self._execute("syncs.trigger", body=body)

    @operation("syncs.status")
    def status(self, task_id: str) -> T:
        """Celery status payload for a sync task."""
        return self._execute("syncs.status", path_params={"task_id": task_id})

    @operation("syncs.unmatched_tracks")
    def unmatched_tracks(self, *, limit: int | None = None) -> T:
        """Unmatched tracks from recent syncs."""
        return self._execute("syncs.unmatched_tracks", query={"limit": limit})

    @operation("syncs.diff")
    def diff(self, sync_id: int, *, from_run: int, to_run: int) -> T:
        """Diff two runs of one sync."""
        return self._execute(
            "syncs.diff",
            path_params={"sync_id": sync_id},
            query={"from_run": from_run, "to_run": to_run},
        )

    @operation("syncs.history")
    def history(
        self,
        sync_id: int,
        *,
        limit: int | None = None,
        offset: int | None = None,
    ) -> T:
        """Run history for one sync (limit/offset paginated)."""
        return self._execute(
            "syncs.history",
            path_params={"sync_id": sync_id},
            query={"limit": limit, "offset": offset},
        )

    @operation("syncs.match_track")
    def match_track(
        self,
        sync_id: int,
        body: MatchTrackInput,
        *,
        target_id: str | None = None,
        item_id: str | None = None,
    ) -> T:
        """Match one track to a target library."""
        return self._execute(
            "syncs.match_track",
            path_params={"sync_id": sync_id},
            query={"target_id": target_id, "item_id": item_id},
            body=body,
        )

    @operation("syncs.open_url")
    def open_url(self, sync_id: int, *, target_id: str | None = None) -> T:
        """URL to open a synced playlist in the target's web app."""
        return self._execute(
            "syncs.open_url",
            path_params={"sync_id": sync_id},
            query={"target_id": target_id},
        )

    @operation("syncs.pipeline")
    def pipeline(self, sync_id: int, *, run_id: int | None = None) -> T:
        """Pipeline view for one sync execution."""
        return self._execute(
            "syncs.pipeline",
            path_params={"sync_id": sync_id},
            query={"run_id": run_id},
        )

    @operation("syncs.tracks")
    def tracks(
        self,
        sync_id: int,
        *,
        limit: int | None = None,
        offset: int | None = None,
    ) -> T:
        """Track listing for a sync record (limit/offset paginated)."""
        return self._execute(
            "syncs.tracks",
            path_params={"sync_id": sync_id},
            query={"limit": limit, "offset": offset},
        )
