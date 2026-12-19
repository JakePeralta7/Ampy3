"""Dispatcher port: the service layer's outbound task-queue boundary.

Services enqueue background work through this narrow port instead of
importing the Celery worker task graph. The worker provides the concrete
implementation (:class:`src.app.worker.dispatcher.CeleryTaskDispatcher`);
tests inject fakes with :func:`set_task_dispatcher`.

Keeping the port in the service layer and the implementation in the worker
layer means `services/` stays importable without Celery installed, and no
service module imports `src.app.worker` at module scope (enforced by
`tests/test_architecture_layers.py`).
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TaskDispatcher(Protocol):
    """Outbound task-queue operations the service layer may request."""

    def enqueue_sync(self, **kwargs: Any) -> Any:
        """Enqueue a playlist sync run; returns the task handle."""
        ...

    def enqueue_prune(self) -> Any:
        """Enqueue the history-retention prune sweep; returns the task handle."""
        ...

    def enqueue_match(self, **kwargs: Any) -> Any:
        """Enqueue a single-track match; returns the task handle."""
        ...


_dispatcher: TaskDispatcher | None = None


def get_task_dispatcher() -> TaskDispatcher:
    """Return the process dispatcher, defaulting to the worker implementation.

    The worker import is deliberately function-local: resolving the default
    must not pull Celery into every service import.
    """
    global _dispatcher
    if _dispatcher is None:
        from src.app.worker.dispatcher import CeleryTaskDispatcher

        _dispatcher = CeleryTaskDispatcher()
    return _dispatcher


def set_task_dispatcher(dispatcher: TaskDispatcher | None) -> None:
    """Install *dispatcher* (a fake in tests, or None to restore the default)."""
    global _dispatcher
    _dispatcher = dispatcher


def reset_task_dispatcher() -> None:
    """Drop any injected dispatcher so the worker default is resolved again."""
    set_task_dispatcher(None)
