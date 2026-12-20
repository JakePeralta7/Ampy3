"""System resource."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["SystemResource"]


class SystemResource[T](Resource[T]):
    """System information."""

    @operation("system.version")
    def version(self) -> T:
        """Running application version and its public repository URL."""
        return self._execute("system.version")
