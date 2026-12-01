"""YouTube Music catalogue search used by the match pipeline.

Matching against the catalogue (rather than the user's saved library) is what
makes the target useful: a YouTube Music "library" is a set of saved items, not
a local collection like a Plex/Jellyfin library, so a playlist can draw on any
song YouTube Music can serve.
"""

from __future__ import annotations

import logging
from typing import Any

from src.app.core.matching import normalize
from src.app.core.targets.search import SearchCriteria, UnifiedSearchStrategy
from src.app.core.targets.youtube_music.playlist import track_out

logger = logging.getLogger(__name__)


class YouTubeMusicSearchManager:
    """Search the YouTube Music catalogue for songs."""

    search_strategy: UnifiedSearchStrategy = UnifiedSearchStrategy()

    def __init__(self, client: Any) -> None:
        self._client = client

    async def _do_search(self, criteria: SearchCriteria) -> list[dict[str, Any]]:
        """Run one catalogue search and keep the entries matching the criteria."""
        query = " ".join(part for part in (criteria.title, criteria.artist) if part).strip()
        if not query:
            query = (criteria.album or criteria.genre).strip()
        if not query:
            return []

        try:
            results = await self._client.search_songs(query, limit=20)
        except Exception as exc:
            logger.error("YouTube Music search failed for '%s': %s", query, exc)
            return []

        n_title = normalize(criteria.title)
        n_artist = normalize(criteria.artist)
        n_album = normalize(criteria.album)

        matches: list[dict[str, Any]] = []
        for entry in results:
            if not isinstance(entry, dict) or not entry.get("videoId"):
                continue
            item = track_out(entry)
            if n_title and n_title not in normalize(item["title"]):
                continue
            if n_artist and n_artist not in normalize(item["artist_name"]):
                continue
            if n_album and n_album not in normalize(item["album_name"]):
                continue
            matches.append(item)
        return matches

    async def search_library(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
    ) -> list[dict[str, Any]]:
        criteria = SearchCriteria(title=title, artist=artist, genre=genre, album=album)
        candidates = await self.search_strategy.search(self, criteria)
        return [candidate.to_dict() for candidate in candidates]

    async def _search_by_title_artist_album(
        self,
        title: str,
        artist: str,
        album: str = "",
        genre: str = "",
    ) -> list[dict[str, Any]]:
        return await self._do_search(
            SearchCriteria(title=title, artist=artist, album=album, genre=genre)
        )

    async def _search_by_genre(self, genre: str) -> list[dict[str, Any]]:
        """YouTube Music has no genre filter for songs; return no candidates."""
        logger.debug("Ignoring genre-only search for YouTube Music: %s", genre)
        return []

    async def search_artist_tracks(self, artist: str, genre: str = "") -> list[dict[str, Any]]:
        return await self._do_search(SearchCriteria(artist=artist, genre=genre))

    async def search_title_only(self, title: str) -> list[dict[str, Any]]:
        return await self._do_search(SearchCriteria(title=title))
