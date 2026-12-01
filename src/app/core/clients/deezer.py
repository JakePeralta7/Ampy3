"""Shared Deezer client with Valkey caching.

Wraps the public Deezer REST API (``api.deezer.com``) behind a cached async
interface shared by the sync source and the Explore provider. No
authentication is used, so no cache entries are session-annotated.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from src.app.core.clients.base import MusicSourceClient

BASE_URL = "https://api.deezer.com"
REQUEST_TIMEOUT = 15


class DeezerAPIError(RuntimeError):
    """Raised when the Deezer API returns an error payload.

    Deezer returns HTTP 200 with a body like ``{"error": {"message": ...}}``
    for many failures, so it must be checked explicitly or the error dict
    would be cached and served as a successful result.
    """

    def __init__(self, endpoint: str, message: str) -> None:
        super().__init__(f"Deezer API error for /{endpoint}: {message}")
        self.endpoint = endpoint
        self.message = message


class DeezerClient(MusicSourceClient):
    """Cached wrapper around the public Deezer API."""

    source_id = "deezer"

    async def _get(self, endpoint: str, params: dict | None = None) -> Any:
        resp = await asyncio.to_thread(
            httpx.get,
            f"{BASE_URL}/{endpoint}",
            params=params,
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict) and error.get("message"):
                raise DeezerAPIError(endpoint, error["message"])
        return data

    async def get_playlist(self, playlist_id: str) -> dict[str, Any]:
        return await self._cached(
            "get_playlist",
            (playlist_id,),
            lambda: self._get(f"playlist/{playlist_id}"),
            self.playlist_cache_ttl,
        )

    async def get_trending_playlists(self, force: bool = False) -> dict[str, Any]:
        return await self._cached(
            "get_trending_playlists",
            (),
            lambda: self._get("chart/0/playlists"),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_moods(self, force: bool = False) -> list[dict[str, Any]]:
        return await self._cached(
            "get_moods",
            (),
            lambda: self._get("editorial"),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_chart_playlists(self, genre_id: str, force: bool = False) -> dict[str, Any]:
        """Top playlists for one editorial genre (``chart/{genre}/playlists``)."""
        return await self._cached(
            "get_chart_playlists",
            (genre_id,),
            lambda: self._get(f"chart/{genre_id}/playlists"),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_editorial_playlists(
        self, genre_id: str, force: bool = False
    ) -> list[dict[str, Any]]:
        """Editorial playlists for one genre.

        Deezer has no ``editorial/{id}/playlists`` endpoint (it answers with
        ``InvalidQueryException``); the playlists live in the
        ``editorial/{id}/charts`` bundle next to tracks, albums, artists and
        podcasts, so only that bucket is returned here.
        """
        payload = await self._cached(
            "get_editorial_playlists",
            (genre_id,),
            lambda: self._get(f"editorial/{genre_id}/charts"),
            self.explore_cache_ttl,
            force=force,
        )
        playlists = payload.get("playlists") if isinstance(payload, dict) else None
        data = playlists.get("data") if isinstance(playlists, dict) else None
        return data if isinstance(data, list) else []

    async def search_playlists(self, query: str, force: bool = False) -> dict[str, Any]:
        return await self._cached(
            "search_playlists",
            (query,),
            lambda: self._get("search/playlist", {"q": query}),
            self.explore_cache_ttl,
            force=force,
        )
