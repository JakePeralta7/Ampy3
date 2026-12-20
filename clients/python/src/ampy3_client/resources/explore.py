"""Explore resource: provider browse/search surfaces."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["ExploreResource"]


class ExploreResource[T](Resource[T]):
    """Read-only Explore endpoints."""

    @operation("explore.charts")
    def charts(self, *, provider: str | None = None, refresh: bool | None = None) -> T:
        """Fetch the provider charts bundle."""
        return self._execute("explore.charts", query={"provider": provider, "refresh": refresh})

    @operation("explore.home")
    def home(self, *, provider: str | None = None, refresh: bool | None = None) -> T:
        """Fetch the Explore home sections."""
        return self._execute("explore.home", query={"provider": provider, "refresh": refresh})

    @operation("explore.moods")
    def moods(self, *, provider: str | None = None, refresh: bool | None = None) -> T:
        """List mood categories."""
        return self._execute("explore.moods", query={"provider": provider, "refresh": refresh})

    @operation("explore.mood_playlists")
    def mood_playlists(
        self,
        mood_id: str,
        *,
        provider: str | None = None,
        refresh: bool | None = None,
    ) -> T:
        """List the playlists of one mood."""
        return self._execute(
            "explore.mood_playlists",
            path_params={"mood_id": mood_id},
            query={"provider": provider, "refresh": refresh},
        )

    @operation("explore.providers")
    def providers(self) -> T:
        """List the registered Explore providers."""
        return self._execute("explore.providers")

    @operation("explore.search")
    def search(self, q: str, *, provider: str | None = None, refresh: bool | None = None) -> T:
        """Search provider playlists."""
        return self._execute(
            "explore.search", query={"q": q, "provider": provider, "refresh": refresh}
        )
