"""Shared resource plumbing.

Resources are thin typed facades: every method calls
``self._execute(operation_id, ...)`` and never builds HTTP itself. They are
generic over the executor's return type, so one implementation serves the
synchronous client (``OperationResult``) and the asynchronous client
(``Awaitable[OperationResult]``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

__all__ = ["F", "Resource", "operation"]

F = TypeVar("F", bound=Callable[..., Any])


def operation(operation_id: str) -> Callable[[F], F]:
    """Tag a resource method with the registry operation id it invokes."""

    def decorate(func: F) -> F:
        setattr(func, "__ampy3_operation__", operation_id)  # noqa: B010 - marker on a callable
        return func

    return decorate


class Resource[T]:
    """Base for resource facades bound to one executor callable."""

    def __init__(self, execute: Callable[..., T]) -> None:
        self._execute = execute
