"""Search strategy abstractions for sync targets."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from app.core.matching import normalize

if TYPE_CHECKING:
    from app.core.matching.candidate import TrackCandidate


def normalize_search_query(query: str, *, strip_leading_dots: bool = False) -> str:
    """Strip characters that cause target search API issues."""
    query = re.sub(r"\(.*?\)", "", query)
    query = re.sub(r"\[.*?\]", "", query)
    query = re.sub(r"\{.*?\}", "", query)
    query = re.sub(r"[(){}\[\]]", "", query)
    query = re.sub(r"\.{2,}", " ", query)
    if strip_leading_dots:
        query = re.sub(r"^[.\u2026]+", "", query)
    query = query.replace(",", " ")
    return normalize(query, strip_quotes=True, collapse_whitespace=True)


@dataclass(frozen=True, slots=True)
class SearchCriteria:
    """Normalized search criteria for target library queries."""

    title: str = ""
    artist: str = ""
    album: str = ""
    genre: str = ""
    # Source duration, when known: lets duration-aware targets (Plex)
    # avoid duration-blind pre-selection among same-title candidates.
    duration_ms: int | None = None
    # Source recording identifiers, when known (same precedent as
    # duration_ms): lets pre-selecting targets (Plex) run the matcher's
    # exact-ID fast path during pre-selection instead of discarding a
    # Guid/ISRC-identical candidate that loses fuzzy scoring. Targets
    # that return full candidate lists (Jellyfin) may ignore these —
    # their candidates carry the identifiers to the match strategy.
    provider_ids: dict[str, str] | None = None
    isrc: str | None = None


@runtime_checkable
class SearchBackend(Protocol):
    """Narrow library-search surface a strategy may call back into.

    Implemented by the Plex/Jellyfin search managers and by the target
    classes that compose them. Keeping the protocol narrow means a strategy
    cannot reach into unrelated target state: these four methods are the
    whole contract the dispatch path relies on.
    """

    @abstractmethod
    async def search_artist_tracks(self, artist: str, genre: str = "") -> list[dict[str, Any]]:
        """Search the library for all tracks by *artist*."""
        ...

    @abstractmethod
    async def search_title_only(self, title: str) -> list[dict[str, Any]]:
        """Search the library by title only."""
        ...

    @abstractmethod
    async def search_title_artist_album(
        self,
        title: str,
        artist: str,
        album: str = "",
        genre: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search by title/artist plus optional album, genre and source ids."""
        ...

    @abstractmethod
    async def search_by_genre(self, genre: str) -> list[dict[str, Any]]:
        """Search for artists/items by genre only."""
        ...


def _to_candidate(result: dict) -> TrackCandidate:  # noqa: ANN001
    """Build a TrackCandidate from a raw target search result dict.

    Exact-recording identifiers (``provider_ids`` / ``isrc`` / ``guids``)
    are promoted to typed fields so the matcher's exact-ID fast path can
    see them without digging through ``raw_data``.
    """
    from app.core.matching.candidate import TrackCandidate

    return TrackCandidate(
        item_id=result.get("item_id") or result.get("id", ""),
        title=result.get("title", ""),
        artist_name=result.get("artist_name", ""),
        album_name=result.get("album_name", ""),
        duration_ms=result.get("duration_ms"),
        provider_ids=result.get("provider_ids") or {},
        isrc=result.get("isrc"),
        guids=result.get("guids") or {},
        raw_data=result,
    )


class SearchStrategy(ABC):
    """Abstract base class for target library search strategies.

    Each strategy encapsulates a specific search approach (title+artist+album,
    artist-only expansion, title-only fallback, etc.) and can be composed
    or selected per-target.
    """

    @abstractmethod
    async def search(self, target: SearchBackend, criteria: SearchCriteria) -> list[TrackCandidate]:
        """Execute the search strategy against the target.

        Args:
            target: The search backend to search against.
            criteria: Normalized search criteria.

        Returns:
            List of track candidates matching the criteria.
        """
        ...


async def dispatch_search(
    backend: SearchBackend,
    strategy: SearchStrategy,
    criteria: SearchCriteria,
) -> list[dict[str, Any]]:
    """Run *strategy* against *backend* and return plain result dicts.

    The single dispatch implementation shared by every target search
    manager; it replaces the three per-class ``_search_via_strategy`` copies
    (one of which was unreachable).
    """
    candidates = await strategy.search(backend, criteria)
    return [candidate.to_dict() for candidate in candidates]


class SearchDispatchMixin:
    """``search_library`` implemented once over :func:`dispatch_search`."""

    search_strategy: SearchStrategy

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
        """Search the library through the configured search strategy."""
        criteria = SearchCriteria(
            title=title,
            artist=artist,
            genre=genre,
            album=album,
            duration_ms=duration_ms,
            provider_ids=provider_ids,
            isrc=isrc,
        )
        return await dispatch_search(self, self.search_strategy, criteria)  # type: ignore[arg-type]


class UnifiedSearchStrategy(SearchStrategy):
    """Single-request search strategy (Jellyfin-style).

    Delegates to the backend's title/artist/album search with all criteria at
    once. Suitable for targets with unified search endpoints.
    """

    async def search(self, target: SearchBackend, criteria: SearchCriteria) -> list[TrackCandidate]:
        results = await target.search_title_artist_album(
            title=criteria.title,
            artist=criteria.artist,
            album=criteria.album,
            genre=criteria.genre,
            duration_ms=criteria.duration_ms,
            provider_ids=criteria.provider_ids,
            isrc=criteria.isrc,
        )
        return [_to_candidate(r) for r in results]


class TitleArtistAlbumSearch(SearchStrategy):
    """Plex-style multi-strategy search with artist expansion.

    Tries title+artist+album first, then falls back to artist track expansion
    for better coverage. This mirrors PlexTarget's original search_library logic.
    """

    async def search(self, target: SearchBackend, criteria: SearchCriteria) -> list[TrackCandidate]:
        if criteria.title and criteria.artist:
            results = await target.search_title_artist_album(
                title=criteria.title,
                artist=criteria.artist,
                album=criteria.album,
                genre=criteria.genre,
                duration_ms=criteria.duration_ms,
                provider_ids=criteria.provider_ids,
                isrc=criteria.isrc,
            )
            if results:
                return [_to_candidate(r) for r in results]

        if criteria.artist and not criteria.title:
            results = await target.search_artist_tracks(criteria.artist, criteria.genre)
            if results:
                return [_to_candidate(r) for r in results]

        if criteria.title and not criteria.artist:
            results = await target.search_title_only(criteria.title)
            if results:
                return [_to_candidate(r) for r in results]

        if criteria.genre and not criteria.title and not criteria.artist:
            results = await target.search_by_genre(criteria.genre)
            if results:
                return [_to_candidate(r) for r in results]

        return []


class ArtistTracksSearch(SearchStrategy):
    """Artist track expansion strategy.

    Searches for an artist directory and expands all their tracks.
    Used as a fallback when primary search fails to find the artist.
    """

    async def search(self, target: SearchBackend, criteria: SearchCriteria) -> list[TrackCandidate]:
        if not criteria.artist:
            return []

        results = await target.search_artist_tracks(criteria.artist, criteria.genre)
        return [_to_candidate(r) for r in results]


class TitleOnlySearch(SearchStrategy):
    """Title-only fallback search strategy."""

    async def search(self, target: SearchBackend, criteria: SearchCriteria) -> list[TrackCandidate]:
        if not criteria.title:
            return []

        results = await target.search_title_only(criteria.title)
        return [_to_candidate(r) for r in results]
