"""In-run target search cache.

One cache instance lives on the :class:`MatchEngine` for a sync run (the
engine is created once per MatchPhase / manual match). While the engine
executes a track it publishes the cache through :data:`current_search_cache`;
search nodes and the Plex artist-expansion path consult it before issuing
another target request for identical criteria.

Keys include *every* criteria field that can change the result — target
identity, search type, normalized title/artist/album/genre, source
duration, and the exact-recording identifiers (``provider_ids`` /
``isrc``) — because pre-selecting targets (Plex) run their exact-ID fast
path during selection: two searches differing only in ISRC must never
share an entry. Values are stored and returned as deep copies so a caller
mutating a result list/dict can never poison another track's candidates.
"""

from __future__ import annotations

import contextvars
import copy
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

_MISS = object()

CACHE_MAX_ENTRIES = 512


def normalize_criteria_text(value: Any) -> str:  # noqa: ANN401 - query fragment from any mapping
    """Normalize a search-criteria fragment for cache-key purposes."""
    return " ".join(str(value or "").casefold().split())


def _normalize_provider_ids(provider_ids: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    if not provider_ids:
        return ()
    return tuple(
        sorted(
            (normalize_criteria_text(key), normalize_criteria_text(value))
            for key, value in provider_ids.items()
        )
    )


def search_cache_key(
    target_label: str,
    search_type: str,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    genre: str = "",
    duration_ms: int | None = None,
    provider_ids: Mapping[str, Any] | None = None,
    isrc: str | None = None,
) -> tuple:
    """Build the cache key for one target search.

    ``target_label`` distinguishes targets/backends sharing a run cache;
    ``search_type`` distinguishes the search branch (title+artist+album,
    artist-tracks expansion, title-only, ...).
    """
    return (
        str(target_label),
        str(search_type),
        normalize_criteria_text(title),
        normalize_criteria_text(artist),
        normalize_criteria_text(album),
        normalize_criteria_text(genre),
        duration_ms,
        _normalize_provider_ids(provider_ids),
        normalize_criteria_text(isrc) if isrc else "",
    )


class TargetSearchCache:
    """Bounded per-run cache of target search results (deep-copied)."""

    def __init__(self, max_entries: int = CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max(1, max_entries)
        self._entries: dict[tuple, Any] = {}

    def get(self, key: tuple) -> Any:
        """Return a deep copy of the cached value, or the miss sentinel."""
        if key not in self._entries:
            return _MISS
        return copy.deepcopy(self._entries[key])

    def set(self, key: tuple, value: Any) -> None:
        if key not in self._entries and len(self._entries) >= self._max_entries:
            # Dicts preserve insertion order: evict the oldest entry.
            self._entries.pop(next(iter(self._entries)))
        self._entries[key] = copy.deepcopy(value)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


current_search_cache: contextvars.ContextVar[TargetSearchCache | None] = contextvars.ContextVar(
    "ampy3_current_search_cache",
    default=None,
)


async def cached_search(key: tuple, produce: Callable[[], Awaitable[Any]]) -> Any:
    """Return ``produce()``'s result, deduplicated per key within the run.

    With no active run cache (direct target calls, unit tests) the call
    goes straight through. Concurrent identical searches are not coalesced
    mid-flight — tracks are matched sequentially in a run — but repeat
    searches for the same criteria never re-hit the target.
    """
    cache = current_search_cache.get()
    if cache is None:
        return await produce()
    hit = cache.get(key)
    if hit is not _MISS:
        return hit
    value = await produce()
    cache.set(key, value)
    return value
