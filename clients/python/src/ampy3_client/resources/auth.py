"""Authentication/whoami resource."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["AuthResource"]


class AuthResource[T](Resource[T]):
    """The one auth-lifecycle route a bearer token may read."""

    @operation("auth.me")
    def me(self) -> T:
        """Return the authenticated caller (``GET /api/auth/me``, read scope)."""
        return self._execute("auth.me")
