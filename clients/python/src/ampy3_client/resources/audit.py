"""Audit log resource."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["AuditResource"]


class AuditResource[T](Resource[T]):
    """Audit log reads (limit/offset paginated)."""

    @operation("audit.logs")
    def logs(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        event_type: str | None = None,
    ) -> T:
        """List audit entries, optionally filtered by ``event_type``."""
        return self._execute(
            "audit.logs",
            query={"limit": limit, "offset": offset, "event_type": event_type},
        )
