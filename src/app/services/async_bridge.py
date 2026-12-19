"""Event-loop bridge for sync service code.

Services that must run a coroutine from either context (an async request or a
sync worker task) use this helper instead of reaching into the worker's loop
directly. The worker's persistent loop stays an implementation detail of the
worker layer, imported only when no loop is running.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


def run_coroutine(coro: Any, *, timeout: float = 30) -> Any:
    """Run *coro* without owning an event loop.

    On a running loop (FastAPI request context) the coroutine is scheduled as
    a task and its exception is consumed by a done callback. In a sync context
    (Celery task) it is submitted to the worker's persistent loop and awaited
    with *timeout*.

    Returns the task/future, or None when the coroutine could not be
    scheduled (the caller logs and continues).
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        from src.app.worker.session import _worker_loop

        future = asyncio.run_coroutine_threadsafe(coro, _worker_loop())
        return future.result(timeout=timeout)
    task = asyncio.create_task(coro)
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
    return task
