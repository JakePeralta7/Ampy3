"""Search node handlers (plex_search legacy + search)."""

from __future__ import annotations

import logging

from src.app.core.models import TrackMetadata
from src.app.core.nodes.base import NodeHandlerBase, NodeInputs, NodeOutputs
from src.app.core.nodes.registry import get_current_target, register_node

logger = logging.getLogger(__name__)


async def _call_search_library(target, duration_ms, **kwargs):  # noqa: ANN001, ANN202
    """``search_library`` with the source duration when the target accepts it."""
    import inspect

    params = inspect.signature(target.search_library).parameters
    if "duration_ms" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        kwargs["duration_ms"] = duration_ms
    return await target.search_library(**kwargs)


@register_node("plex_search")
class PlexSearchNode(NodeHandlerBase):
    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        target = get_current_target()
        data = inputs.get("in", {}) if isinstance(inputs.get("in", {}), dict) else {}
        duration_ms = data.get("duration_ms") or track.duration_ms
        search_type = self._config.get("search_type", "title_artist_album")
        max_results = self._config.get("max_results", 50)

        if search_type in ("artist_tracks", "artist_only"):
            artist = data.get("artist_name", "")
            if not artist:
                return {"out": []}
            results = await target.search_artist_tracks(artist)
            return {"out": results[:max_results]}

        if search_type == "title_only":
            title = data.get("title", "")
            if not title:
                return {"out": []}
            results = await target.search_title_only(title)
            return {"out": results[:max_results]}

        if search_type == "album_only":
            album = data.get("album_name", "")
            if not album:
                return {"out": []}
            results = await _call_search_library(target, duration_ms, album=album)
            return {"out": results[:max_results]}

        if search_type == "title_artist":
            results = await _call_search_library(
                target,
                duration_ms,
                title=data.get("title", ""),
                artist=data.get("artist_name", ""),
            )
            return {"out": results[:max_results]}

        if search_type == "artist_album":
            results = await _call_search_library(
                target,
                duration_ms,
                artist=data.get("artist_name", ""),
                album=data.get("album_name", ""),
            )
            return {"out": results[:max_results]}

        results = await _call_search_library(
            target,
            duration_ms,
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
            results = await target.search_title_only(title)
            logger.debug(f"[SEARCH] Title-only search returned {len(results)} results")
            return {"out": results[:max_results]}

        if search_artist and not search_title and not search_album:
            if not artist:
                return {"out": []}
            results = await target.search_artist_tracks(artist)
            logger.debug(f"[SEARCH] Artist-only search returned {len(results)} results")
            return {"out": results[:max_results]}

        if search_album and not search_title and not search_artist:
            if not album:
                return {"out": []}
            results = await _call_search_library(target, track.duration_ms, album=album)
            logger.debug(f"[SEARCH] Album-only search returned {len(results)} results")
            return {"out": results[:max_results]}

        results = await _call_search_library(
            target, track.duration_ms, title=title, artist=artist, album=album
        )
        count = len(results) if results else 0
        logger.debug("[SEARCH] Multi-field search returned %d results", count)
        return {"out": results[:max_results] if results else []}
