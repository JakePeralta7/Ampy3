"""Jellyfin library search operations."""

import logging
import re
from typing import Any

import httpx

from src.app.core.matching import normalize
from src.app.core.targets.jellyfin.client import JellyfinClient
from src.app.core.targets.retry import is_not_found, to_upstream_error
from src.app.core.targets.search import SearchStrategy, UnifiedSearchStrategy

logger = logging.getLogger(__name__)


def _normalize_search_query(query: str) -> str:
    """Strip characters that cause Jellyfin Lucene search issues."""
    query = re.sub(r"\(.*?\)", "", query)
    query = re.sub(r"\[.*?\]", "", query)
    query = re.sub(r"\{.*?\}", "", query)
    query = re.sub(r"[(){}\[\]]", "", query)
    query = re.sub(r"\.{2,}", " ", query)
    query = re.sub(r"^[.\u2026]+", "", query)
    query = query.replace(",", " ")
    return normalize(query, strip_quotes=True, collapse_whitespace=True)


class JellyfinSearchManager:
    """Handles all library search operations for Jellyfin."""

    search_strategy: SearchStrategy = UnifiedSearchStrategy()

    def __init__(self, client: JellyfinClient) -> None:
        self._client = client

    async def _do_search(self, criteria) -> list[dict[str, Any]]:
        """Execute the actual Jellyfin search against the API.

        This is called by UnifiedSearchStrategy to avoid infinite recursion.
        """
        search_term = criteria.title or criteria.artist or criteria.album or criteria.genre
        search_term = _normalize_search_query(search_term) if search_term else ""
        params: dict[str, Any] = {
            "IncludeItemTypes": "Audio",
            "Recursive": "true",
            "Fields": "RunTimeTicks,ArtistItems,Album,ProviderIds",
        }
        if search_term:
            params["SearchTerm"] = search_term

        # Paginate through every page via the shared paging helper: the old
        # single ``Limit=200`` request silently truncated large libraries,
        # so tracks beyond the first 200 could never match.  Transport/5xx
        # failures raise upstream-unavailable (after the client's bounded
        # retry) instead of masquerading as "no candidates".
        try:
            raw_items = await self._client._get_all_items(
                f"/Users/{self._client.user_id}/Items", params
            )
            items = [self._client._track_out(item) for item in raw_items]
        except httpx.HTTPStatusError as exc:
            if is_not_found(exc):
                return []
            logger.error("Failed searching Jellyfin library: %s", exc)
            raise to_upstream_error("Jellyfin library search", exc) from exc
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Failed searching Jellyfin library: %s", exc)
            raise to_upstream_error("Jellyfin library search", exc) from exc

        n_title = normalize(criteria.title)
        n_artist = normalize(criteria.artist)
        n_album = normalize(criteria.album)

        def _matches(item: dict[str, Any]) -> bool:
            if n_title and n_title not in normalize(str(item.get("title", ""))):
                return False
            if n_artist and n_artist not in normalize(str(item.get("artist_name", ""))):
                return False
            return not (n_album and n_album not in normalize(str(item.get("album_name", ""))))

        return [i for i in items if _matches(i)]

    async def search_library(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the Jellyfin music library using the configured search strategy."""
        return await self._search_via_strategy(
            title=title,
            artist=artist,
            genre=genre,
            album=album,
            duration_ms=duration_ms,
            provider_ids=provider_ids,
            isrc=isrc,
        )

    async def _search_via_strategy(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Dispatch to the configured search strategy.

        The strategy calls back into this manager (``_do_search``), which is
        why the manager is passed as the strategy's ``target``. Jellyfin
        returns full candidate lists (candidates carry ProviderIds to the
        match strategy's exact-ID fast path), so the source ids ride along
        in the criteria for uniformity but are not needed for selection.
        """
        from src.app.core.targets.search import SearchCriteria

        criteria = SearchCriteria(
            title=title,
            artist=artist,
            genre=genre,
            album=album,
            duration_ms=duration_ms,
            provider_ids=provider_ids,
            isrc=isrc,
        )
        candidates = await self.search_strategy.search(self, criteria)
        return [candidate.to_dict() for candidate in candidates]

    # Abstract methods required by BaseTarget (delegated to _do_search)
    async def _search_by_title_artist_album(
        self,
        title: str,
        artist: str,
        album: str = "",
        genre: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Jellyfin uses unified search - delegate to _do_search."""
        from src.app.core.targets.search import SearchCriteria

        criteria = SearchCriteria(
            title=title,
            artist=artist,
            album=album,
            genre=genre,
            duration_ms=duration_ms,
            provider_ids=provider_ids,
            isrc=isrc,
        )
        return await self._do_search(criteria)

    async def _search_by_genre(self, genre: str) -> list[dict[str, Any]]:
        """Jellyfin uses unified search - delegate to _do_search."""
        from src.app.core.targets.search import SearchCriteria

        criteria = SearchCriteria(genre=genre)
        return await self._do_search(criteria)

    async def search_artist_tracks(self, artist: str, genre: str = "") -> list[dict[str, Any]]:
        from src.app.core.targets.search import SearchCriteria

        criteria = SearchCriteria(artist=artist, genre=genre)
        return await self._do_search(criteria)

    async def search_title_only(self, title: str) -> list[dict[str, Any]]:
        from src.app.core.targets.search import SearchCriteria

        criteria = SearchCriteria(title=title)
        return await self._do_search(criteria)
