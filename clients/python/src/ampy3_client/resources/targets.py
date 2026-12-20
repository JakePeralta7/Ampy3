"""Sync-target resource."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["TargetsResource"]


class TargetsResource[T](Resource[T]):
    """Target reads."""

    @operation("targets.list")
    def list(self) -> T:
        """List registered sync targets and their metadata."""
        return self._execute("targets.list")

    @operation("targets.configured")
    def configured(self) -> T:
        """Ids of the configured sync targets."""
        return self._execute("targets.configured")
