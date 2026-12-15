"""SyncContext — shared state and dependency container for sync operations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.app.worker.session import pipeline_session, run_async

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from src.app.core.targets.base import BaseTarget


@dataclass
class MatchResult:
    """Result of matching a single source track against a target library."""

    matched: bool
    message: str = ""
    item_id: str | None = None
    title: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration: int | None = None
    rule_id: int | None = None
    score: float | None = None


@dataclass
class SyncContext:
    """Shared state and dependencies for a sync operation.

    Constructed once per sync invocation and passed to all pipeline phases
    and worker objects. Owns session lifecycle and lazy target resolution.
    """

    target_id: str
    playlist_title: str = ""
    source_url: str = ""
    source: str = ""
    execution_id: str | None = None
    user_id: str | None = None
    sync_id: int | None = None
    # Concrete SyncRun row claimed for this target/execution (set by
    # SyncPipeline._ensure_sync_run). Finalize and the generic failure
    # handler scope by this id instead of rediscovering the newest run.
    sync_run_id: int | None = None

    _target: BaseTarget | None = field(default=None, repr=False)

    @property
    def target(self) -> BaseTarget:
        """Lazy-load the target adapter (async → sync bridge)."""
        if self._target is None:
            from src.app.services import get_sync_target

            self._target = run_async(get_sync_target(self.target_id))
        assert self._target is not None
        return self._target

    def session(self):  # noqa: ANN201
        """Join the active pipeline unit of work and yield its session.

        Raises PipelineUOWError when no pipeline_uow() is active in this
        context (forgotten-boundary tripwire): pipeline phases only run
        inside SyncPipeline.run_target / the single-track match task, which
        enter the boundary. Deliberately standalone boundaries (fetch,
        post-failure run recording) call session_scope() directly instead.
        """
        return pipeline_session()
