"""Search node handlers (plex_search legacy + search)."""

from __future__ import annotations

import logging

from src.app.core.models import TrackMetadata
from src.app.core.nodes.base import NodeHandlerBase, NodeInputs, NodeOutputs
from src.app.core.nodes.registry import get_current_target, register_node
from src.app.core.search_cache import cached_search, search_cache_key
from src.app.match_rules.schema import PlexSearchConfig, SearchFieldsConfig

logger = logging.getLogger(__name__)


async def _call_search_library(  # noqa: ANN001, ANN202
    target,
    duration_ms,
    provider_ids=None,
    isrc=None,
    **kwargs,
):
    """``search_library`` with the source duration and recording ids.

    Every target implements the full ``LibrarySearcher.search_library``
    contract now, so the arguments are passed directly instead of being
    probed with ``inspect.signature`` (which turned interface mismatches
    into silent drops).
    """
    return await target.search_library(
        duration_ms=duration_ms,
        provider_ids=provider_ids,
        isrc=isrc,
        **kwargs,
    )


def _target_label(target) -> str:  # noqa: ANN001
    return str(getattr(target, "target_id", None) or type(target).__name__)


async def _cached_search_library(  # noqa: ANN001, ANN202
    target,
    search_type: str,
    duration_ms,
    provider_ids=None,
    isrc=None,
    **kwargs,
):
    """``search_library`` deduplicated within the current engine run.

    The key carries the search branch plus every criteria field that can
    change the result (title/artist/album/genre from *kwargs*, source
    duration, and the exact-recording identifiers).
    """
    key = search_cache_key(
        _target_label(target),
        f"search_library:{search_type}",
        title=kwargs.get("title", ""),
        artist=kwargs.get("artist", ""),
        album=kwargs.get("album", ""),
        genre=kwargs.get("genre", ""),
        duration_ms=duration_ms,
        provider_ids=provider_ids,
        isrc=isrc,
    )

    async def _produce():
        return await _call_search_library(target, duration_ms, provider_ids, isrc, **kwargs)

    return await cached_search(key, _produce)


async def _cached_artist_tracks(target, artist: str):  # noqa: ANN001
    key = search_cache_key(_target_label(target), "artist_tracks", artist=artist)
    return await cached_search(key, lambda: target.search_artist_tracks(artist))


async def _cached_title_only(target, title: str):  # noqa: ANN001
    key = search_cache_key(_target_label(target), "title_only", title=title)
    return await cached_search(key, lambda: target.search_title_only(title))


def _source_ids(track: TrackMetadata, data: dict):  # noqa: ANN001, ANN202
    """Source recording identifiers: explicit data wins, then the track's.

    Mirrors the ``duration_ms`` resolution (``data.get(...) or
    track.…``): a reference/transform dict upstream may carry ids, else
    the track the rule is matching carries them (Deezer ISRC, …).
    """
    provider_ids = data.get("provider_ids") if isinstance(data, dict) else None
    if not isinstance(provider_ids, dict) or not provider_ids:
        provider_ids = getattr(track, "provider_ids", None) or {}
    isrc = (data.get("isrc") if isinstance(data, dict) else None) or getattr(track, "isrc", None)
    return provider_ids, (str(isrc) if isrc else None)


_deprecated_plex_search_warned = False


@register_node("plex_search")
class PlexSearchNode(NodeHandlerBase):
    """Deprecated legacy search node - new rules use :class:`SearchNode`.

    Kept registered so existing rules keep validating and running with
    their ``search_type`` config; the modern ``search`` node covers the
    same target search with explicit ``fields``.
    """

    config_model = PlexSearchConfig
    in_handles = frozenset({"in"})
    out_handles = frozenset({"out"})
    produces_candidates = True

    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        global _deprecated_plex_search_warned
        if not _deprecated_plex_search_warned:
            logger.warning("The 'plex_search' node is deprecated; use 'search' instead.")
            _deprecated_plex_search_warned = True
        target = get_current_target()
        data = inputs.get("in", {}) if isinstance(inputs.get("in", {}), dict) else {}
        duration_ms = data.get("duration_ms") or track.duration_ms
        provider_ids, isrc = _source_ids(track, data)
        search_type = self._config.get("search_type", "title_artist_album")
        max_results = self._config.get("max_results", 50)

        if search_type in ("artist_tracks", "artist_only"):
            artist = data.get("artist_name", "")
            if not artist:
                return {"out": []}
            results = await _cached_artist_tracks(target, artist)
            return {"out": results[:max_results]}

        if search_type == "title_only":
            title = data.get("title", "")
            if not title:
                return {"out": []}
            results = await _cached_title_only(target, title)
            return {"out": results[:max_results]}

        if search_type == "album_only":
            album = data.get("album_name", "")
            if not album:
                return {"out": []}
            results = await _cached_search_library(
                target, "album_only", duration_ms, provider_ids, isrc, album=album
            )
            return {"out": results[:max_results]}

        if search_type == "title_artist":
            results = await _cached_search_library(
                target,
                "title_artist",
                duration_ms,
                provider_ids,
                isrc,
                title=data.get("title", ""),
                artist=data.get("artist_name", ""),
            )
            return {"out": results[:max_results]}

        if search_type == "artist_album":
            results = await _cached_search_library(
                target,
                "artist_album",
                duration_ms,
                provider_ids,
                isrc,
                artist=data.get("artist_name", ""),
                album=data.get("album_name", ""),
            )
            return {"out": results[:max_results]}

        results = await _cached_search_library(
            target,
            "title_artist_album",
            duration_ms,
            provider_ids,
            isrc,
            title=data.get("title", ""),
            artist=data.get("artist_name", ""),
            album=data.get("album_name", ""),
        )
        return {"out": results[:max_results] if results else []}


@register_node("search")
class SearchNode(NodeHandlerBase):
    """Search the target library for candidates matching the input track.

    Config:
    - fields: list of fields to include (search_title, search_artist, search_album)
    - max_results: maximum number of results to return. Default: 50
    """

    config_model = SearchFieldsConfig
    in_handles = frozenset({"in"})
    out_handles = frozenset({"out"})
    produces_candidates = True

    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        target = get_current_target()

        data = inputs.get("in", {})
        if not data or not isinstance(data, dict):
            data = {
                "title": track.title or "",
                "artist_name": track.artist_name or "",
                "album_name": track.album_name or "",
            }

        fields = self._config.get("fields", [])
        search_title = "search_title" in fields
        search_artist = "search_artist" in fields
        search_album = "search_album" in fields

        max_results = self._config.get("max_results", 50)

        title = data.get("title", "") if search_title else ""
        artist = data.get("artist_name", "") if search_artist else ""
        album = data.get("album_name", "") if search_album else ""

        logger.debug(
            "[SEARCH] Input track: title=%s, artist=%s, album=%s",
            track.title,
            track.artist_name,
            track.album_name,
        )
        logger.debug(
            "[SEARCH] Search config: title=%s, artist=%s, album=%s",
            search_title,
            search_artist,
            search_album,
        )
        logger.debug(
            "[SEARCH] Search params: title=%s, artist=%s, album=%s",
            title,
            artist,
            album,
        )

        if not search_title and not search_artist and not search_album:
            return {"out": []}

        if search_title and not search_artist and not search_album:
            if not title:
                return {"out": []}
            results = await _cached_title_only(target, title)
            logger.debug(f"[SEARCH] Title-only search returned {len(results)} results")
            return {"out": results[:max_results]}

        if search_artist and not search_title and not search_album:
            if not artist:
                return {"out": []}
            results = await _cached_artist_tracks(target, artist)
            logger.debug(f"[SEARCH] Artist-only search returned {len(results)} results")
            return {"out": results[:max_results]}

        provider_ids, isrc = _source_ids(track, data if isinstance(data, dict) else {})

        if search_album and not search_title and not search_artist:
            if not album:
                return {"out": []}
            results = await _cached_search_library(
                target, "album_only", track.duration_ms, provider_ids, isrc, album=album
            )
            logger.debug(f"[SEARCH] Album-only search returned {len(results)} results")
            return {"out": results[:max_results]}

        results = await _cached_search_library(
            target,
            "title_artist_album",
            track.duration_ms,
            provider_ids,
            isrc,
            title=title,
            artist=artist,
            album=album,
        )
        count = len(results) if results else 0
        logger.debug("[SEARCH] Multi-field search returned %d results", count)
        return {"out": results[:max_results] if results else []}
