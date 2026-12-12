"""Search strategy abstractions for sync targets."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.core.matching.candidate import TrackCandidate
    from src.app.core.targets.base import BaseTarget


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


def _to_candidate(result: dict) -> TrackCandidate:  # noqa: ANN001
    """Build a TrackCandidate from a raw target search result dict.

    Exact-recording identifiers (``provider_ids`` / ``isrc`` / ``guids``)
    are promoted to typed fields so the matcher's exact-ID fast path can
    see them without digging through ``raw_data``.
    """
    from src.app.core.matching.candidate import TrackCandidate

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
    async def search(self, target: BaseTarget, criteria: SearchCriteria) -> list[TrackCandidate]:
        """Execute the search strategy against the target.

        Args:
            target: The sync target to search against.
            criteria: Normalized search criteria.

        Returns:
            List of track candidates matching the criteria.
        """
        ...


class UnifiedSearchStrategy(SearchStrategy):
    """Single-request search strategy (Jellyfin-style).

    Delegates to target._do_search with all criteria at once.
    Suitable for targets with unified search endpoints.
    """

    async def search(self, target: BaseTarget, criteria: SearchCriteria) -> list[TrackCandidate]:
        results = await target._do_search(criteria)
        return [_to_candidate(r) for r in results]


async def _search_title_artist_album(target, criteria: SearchCriteria) -> list[dict]:  # noqa: ANN001
    """Call ``_search_by_title_artist_album`` with duration/ids when supported.

    Targets that grew a ``duration_ms`` (or ``provider_ids``/``isrc``)
    parameter receive it; third-party targets implementing the older
    signature keep working unchanged (signature guard, the established
    pattern for ``duration_ms``).
    """
    import inspect

    kwargs: dict = {
        "title": criteria.title,
        "artist": criteria.artist,
        "album": criteria.album,
        "genre": criteria.genre,
    }
    params = inspect.signature(target._search_by_title_artist_album).parameters
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    for name, value in (
        ("duration_ms", criteria.duration_ms),
        ("provider_ids", criteria.provider_ids),
        ("isrc", criteria.isrc),
    ):
        if name in params or has_var_kw:
            kwargs[name] = value
    return await target._search_by_title_artist_album(**kwargs)


class TitleArtistAlbumSearch(SearchStrategy):
    """Plex-style multi-strategy search with artist expansion.

    Tries title+artist+album first, then falls back to artist track expansion
    for better coverage. This mirrors PlexTarget's original search_library logic.
    """

    async def search(self, target: BaseTarget, criteria: SearchCriteria) -> list[TrackCandidate]:
        if criteria.title and criteria.artist:
            results = await _search_title_artist_album(target, criteria)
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
            results = await target._search_by_genre(criteria.genre)
            if results:
                return [_to_candidate(r) for r in results]

        return []


class ArtistTracksSearch(SearchStrategy):
    """Artist track expansion strategy.

    Searches for an artist directory and expands all their tracks.
    Used as a fallback when primary search fails to find the artist.
    """

    async def search(self, target: BaseTarget, criteria: SearchCriteria) -> list[TrackCandidate]:
        if not criteria.artist:
            return []

        results = await target.search_artist_tracks(criteria.artist, criteria.genre)
        return [_to_candidate(r) for r in results]


class TitleOnlySearch(SearchStrategy):
    """Title-only fallback search strategy."""

    async def search(self, target: BaseTarget, criteria: SearchCriteria) -> list[TrackCandidate]:
        if not criteria.title:
            return []

        results = await target.search_title_only(criteria.title)
        return [_to_candidate(r) for r in results]
