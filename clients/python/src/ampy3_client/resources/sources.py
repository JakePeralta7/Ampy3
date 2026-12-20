"""Music-source resource."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["SourcesResource"]


class SourcesResource[T](Resource[T]):
    """Source reads."""

    @operation("sources.list")
    def list(self) -> T:
        """List the registered music sources and their metadata."""
        return self._execute("sources.list")
