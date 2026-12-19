"""Worker-owned implementation of the service dispatcher port.

The Celery task graph lives in :mod:`src.app.worker.tasks`; this adapter is
the only place the service layer's :class:`~src.app.services.dispatcher.TaskDispatcher`
port is bound to it. Services resolve it lazily via
`get_task_dispatcher()`, so importing a service never imports Celery.
"""

from __future__ import annotations

from typing import Any


class CeleryTaskDispatcher:
    """Dispatch port backed by the Celery task graph."""

    def enqueue_sync(self, **kwargs: Any) -> Any:
        from src.app.worker.tasks import sync_playlists_task

        return sync_playlists_task.delay(**kwargs)

    def enqueue_prune(self) -> Any:
        from src.app.worker.tasks import prune_history_task

        return prune_history_task.delay()

    def enqueue_match(self, **kwargs: Any) -> Any:
        from src.app.worker.tasks import match_track_task

        return match_track_task.delay(**kwargs)
