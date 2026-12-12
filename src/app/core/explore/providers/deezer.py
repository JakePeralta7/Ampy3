"""Deezer Explore provider.

Uses the shared :class:`DeezerClient` against Deezer's public REST API
(``api.deezer.com``), which serves public content — editorial playlists and
playlist search — with **no authentication** required. Client responses are
cached in Valkey, shared with the sync source.

Explore is playlist-only: sync targets accept playlist URLs, so charts of
songs and artists would be dead ends. The home page therefore builds its rails
from trending and genre playlists instead of ``chart/0/tracks|artists``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from src.app.core.clients import get_deezer_client
from src.app.core.clients.deezer import DeezerAPIError
from src.app.core.explore.base import ExploreProvider
from src.app.core.explore.models import (
    ChartsBundle,
    ExploreHome,
    ExploreItem,
    ExploreItemType,
    ExploreSection,
    MoodCategory,
)
from src.app.core.explore.registry import register_explore_provider

logger = logging.getLogger(__name__)

SOURCE_ID = "deezer"

SECTION_SIZE = 12
"""Maximum cards per home rail."""

GENRE_RAIL_COUNT = 3
"""How many genre rails the home page adds after trending."""

ALL_GENRES_ID = "0"
"""Deezer's pseudo category "All"; not a genre, and its bundle is huge."""


def _first_url(raw: dict) -> str | None:
    if not isinstance(raw, dict):
        return None
    for key in ("picture_xl", "picture_big", "picture_medium", "cover_xl", "cover_big"):
        value = raw.get(key)
        if value:
            return value
    return None


def _playlist_item(raw: dict) -> ExploreItem:
    playlist_id = str(raw.get("id", ""))
    creator = raw.get("creator", {})
    creator_name = creator.get("name", "") if isinstance(creator, dict) else ""
    subtitle_parts = [creator_name] if creator_name else []
    nb_tracks = raw.get("nb_tracks")
    if nb_tracks:
        subtitle_parts.append(f"{nb_tracks} tracks")
    return ExploreItem(
        id=playlist_id,
        title=raw.get("title", ""),
        subtitle=" · ".join(subtitle_parts),
        item_type=ExploreItemType.PLAYLIST,
        thumbnail_url=_first_url(raw),
        url=f"https://www.deezer.com/playlist/{playlist_id}",
        source_id=SOURCE_ID,
    )


@register_explore_provider("deezer")
class DeezerExploreProvider(ExploreProvider):
    provider_id = "deezer"
    display_name = "Deezer"
    anonymous = True

    async def _list(self, method: str, *args, force: bool = False) -> list[dict]:
        """Fetch a list-backed endpoint, returning [] on failure.

        ``DeezerAPIError`` (HTTP-200 error payloads) is caught explicitly:
        it is a ``RuntimeError``, not an ``httpx`` error, and previously
        escaped ``_list``/``get_mood_playlists`` as a raw 502 instead of
        degrading that rail to empty.
        """
        try:
            payload: Any = await getattr(get_deezer_client(), method)(*args, force=force)
        except (DeezerAPIError, httpx.HTTPError, ValueError) as exc:
            logger.warning("Deezer API request failed: %s", exc)
            return []
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        return data if isinstance(data, list) else []

    # ── interface ───────────────────────────────────────────────────

    async def get_home(self, force: bool = False) -> ExploreHome:
        sections: list[ExploreSection] = []
        seen: set[str] = set()

        def add_section(title: str, raw_playlists: list[dict]) -> None:
            items: list[ExploreItem] = []
            for raw in raw_playlists:
                item = _playlist_item(raw)
                if not item.id or item.id in seen:
                    continue
                seen.add(item.id)
                items.append(item)
                if len(items) == SECTION_SIZE:
                    break
            if items:
                sections.append(ExploreSection(title=title, items=items))

        add_section("Trending Playlists", await self._list("get_trending_playlists", force=force))

        genres = await self.get_moods(force=force)
        rail_genres = genres[:GENRE_RAIL_COUNT]
        genre_rails = await asyncio.gather(
            *(self._list("get_chart_playlists", genre.id, force=force) for genre in rail_genres),
            return_exceptions=True,
        )
        for genre, rail in zip(rail_genres, genre_rails, strict=True):
            # One failing genre must not blank the whole page.
            if isinstance(rail, BaseException):
                logger.warning("Deezer genre rail %s failed: %s", genre.id, rail)
                continue
            add_section(f"{genre.name} playlists", rail)

        return ExploreHome(sections=sections)

    async def get_charts(self, force: bool = False) -> ChartsBundle:
        """Explore only surfaces playlists, so there are no charts to return."""
        return ChartsBundle()

    async def get_moods(self, force: bool = False) -> list[MoodCategory]:
        moods = []
        for raw_mood in await self._list("get_moods", force=force):
            if not isinstance(raw_mood, dict):
                continue
            mood_id = str(raw_mood.get("id", ""))
            if not mood_id or mood_id == ALL_GENRES_ID:
                continue
            moods.append(
                MoodCategory(
                    id=mood_id,
                    name=raw_mood.get("name", ""),
                    icon=_first_url(raw_mood),
                    playlist_count=raw_mood.get("nb_playlists"),
                )
            )
        return moods

    async def get_mood_playlists(self, mood_id: str, force: bool = False) -> list[ExploreItem]:
        try:
            playlists = await get_deezer_client().get_editorial_playlists(mood_id, force=force)
        except (DeezerAPIError, httpx.HTTPError, ValueError) as exc:
            logger.warning("Deezer editorial request failed: %s", exc)
            return []
        return [_playlist_item(p) for p in playlists if isinstance(p, dict)]

    async def search_playlists(self, query: str, force: bool = False) -> list[ExploreItem]:
        playlists = await self._list("search_playlists", query, force=force)
        return [_playlist_item(p) for p in playlists]
