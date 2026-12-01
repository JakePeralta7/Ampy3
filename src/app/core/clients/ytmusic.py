"""Shared YouTube Music client with Valkey caching.

Wraps the synchronous ``ytmusicapi`` SDK behind an async, self-caching
interface shared by the sync source and the Explore provider.

The SDK is not thread-safe, so every call is serialised through
``asyncio.to_thread`` under a lock. Each call is additionally guarded by
``yt_dlp_timeout`` so a hung upstream request surfaces as a timeout instead
of blocking a worker forever. The SDK runs on the caller's event loop: Celery
workers use a single persistent loop (see ``worker.session.run_async``), so
the lock only ever needs to be created once per client.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

from ytmusicapi import YTMusic

from src.app.core.clients.base import MusicSourceClient
from src.app.services.ytauth import get_ytmusic_auth
from src.app.settings import settings

logger = logging.getLogger(__name__)


class YouTubeMusicClient(MusicSourceClient):
    """Cached wrapper around the ``ytmusicapi`` ``YTMusic`` SDK."""

    source_id = "youtube_music"

    def __init__(self) -> None:
        self._client: YTMusic | None = None
        self._client_auth_key: str | None = None
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    # ── session management ──────────────────────────────────────────

    async def _get_client(self) -> YTMusic:
        """Return the SDK instance for the currently stored auth payload.

        The SDK holds its request headers, so it is rebuilt whenever the
        stored authentication changes.
        """
        auth = await get_ytmusic_auth()
        key = json.dumps(auth, sort_keys=True) if auth else None
        if self._client is not None and self._client_auth_key == key:
            return self._client
        if auth:
            self._client = YTMusic(auth=auth)
        else:
            self._client = YTMusic()
        self._client_auth_key = key
        return self._client

    async def _session_tag(self) -> str:
        """Return a stable tag identifying the current auth session.

        ``get_home`` returns a *personalised* feed, so its cache key is
        annotated with the identity of the session that produced it. After a
        re-auth the stored payload changes, which changes this tag — the old
        session's cached feed is never served afterwards, and simply expires
        at its TTL.
        """
        auth = await get_ytmusic_auth()
        if not auth:
            return "anon"
        digest = hashlib.sha256(json.dumps(auth, sort_keys=True).encode()).hexdigest()
        return f"session:{digest[:16]}"

    async def _run(self, method_name: str, *args, **kwargs) -> Any:
        """Run a ytmusicapi method in a thread, serialised by a lock.

        Every call is bounded by ``yt_dlp_timeout``; a hung upstream request
        raises ``asyncio.TimeoutError`` rather than stalling the pipeline. The
        worker runs on a persistent event loop, so the lock is created once
        and reused for the lifetime of the client.

        On timeout, the lock is held until the background thread completes
        to prevent concurrent access to the non-thread-safe SDK.
        """
        client = await self._get_client()
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        await self._lock.acquire()
        task = asyncio.create_task(asyncio.to_thread(getattr(client, method_name), *args, **kwargs))
        try:
            done, _ = await asyncio.wait({task}, timeout=settings.yt_dlp_timeout)
            if done:
                try:
                    return task.result()
                finally:
                    self._lock.release()

            # Timeout: background thread is still running. Hold the lock
            # until it actually finishes to prevent concurrent SDK access.
            assert self._lock is not None  # Lock acquired above

            def _release_lock_on_done(t: asyncio.Task) -> None:
                assert self._lock is not None
                self._lock.release()
                if not t.cancelled():
                    exc = t.exception()
                    if exc is not None:
                        logger.warning("ytmusic straggler %s failed: %s", method_name, exc)

            task.add_done_callback(_release_lock_on_done)
            raise TimeoutError(
                f"ytmusic {method_name} timed out after {settings.yt_dlp_timeout}s"
            ) from None
        except asyncio.CancelledError:
            lock = self._lock
            if lock is not None:
                if task.done():
                    lock.release()
                else:
                    task.add_done_callback(lambda t, lock=lock: lock.release())
            raise

    # ── cached interface ────────────────────────────────────────────

    async def get_playlist(
        self, playlist_id: str, limit: int | None = None, *, force: bool = False
    ) -> dict[str, Any]:
        return await self._cached(
            "get_playlist",
            (playlist_id,),
            lambda: self._run("get_playlist", playlist_id, limit=limit),
            self.playlist_cache_ttl,
            force=force,
        )

    async def get_home(self, force: bool = False) -> dict[str, Any]:
        """Return the personalised home feed for the current session."""
        session_tag = await self._session_tag()
        return await self._cached(
            "get_home",
            (session_tag,),
            lambda: self._run("get_home"),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_charts(self, force: bool = False) -> dict[str, Any]:
        return await self._cached(
            "get_charts",
            (),
            lambda: self._run("get_charts"),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_mood_categories(self, force: bool = False) -> dict[str, Any]:
        return await self._cached(
            "get_mood_categories",
            (),
            lambda: self._run("get_mood_categories"),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_mood_playlists(self, mood_id: str, force: bool = False) -> list[dict[str, Any]]:
        return await self._cached(
            "get_mood_playlists",
            (mood_id,),
            lambda: self._run("get_mood_playlists", mood_id),
            self.explore_cache_ttl,
            force=force,
        )

    async def search_playlists(self, query: str, force: bool = False) -> list[dict[str, Any]]:
        return await self._cached(
            "search_playlists",
            (query,),
            lambda: self._run("search", query, filter="playlists"),
            self.explore_cache_ttl,
            force=force,
        )

    # ── target support (matching + writes) ──────────────────────────

    async def search_songs(
        self, query: str, limit: int = 20, *, force: bool = False
    ) -> list[dict[str, Any]]:
        """Search the YouTube Music catalogue for songs.

        Search results are cacheable per query for the playlist TTL: a sync
        matches many tracks against the same catalogue and the result for a
        given ``(title, artist)`` query does not change within a run.
        """
        return await self._cached(
            "search_songs",
            (query, str(limit)),
            lambda: self._run("search", query, filter="songs", limit=limit),
            self.playlist_cache_ttl,
            force=force,
        )

    async def get_library_playlists(self, *, force: bool = False) -> list[dict[str, Any]]:
        """Return every playlist in the authenticated user's library."""
        return await self._cached(
            "get_library_playlists",
            (),
            lambda: self._run("get_library_playlists", limit=None),
            self.playlist_cache_ttl,
            force=force,
        )

    async def get_account_info(self) -> dict[str, Any]:
        """Return the signed-in account. Raises when unauthenticated."""
        return await self._run("get_account_info")

    async def create_playlist(
        self,
        title: str,
        description: str,
        video_ids: list[str] | None,
        privacy_status: str = "PRIVATE",
    ) -> str | None:
        """Create a playlist; returns its id or ``None`` when YouTube refused."""
        result = await self._run(
            "create_playlist",
            title,
            description,
            privacy_status=privacy_status,
            video_ids=video_ids or None,
        )
        if isinstance(result, str) and result:
            await self._invalidate_library()
            return result
        logger.warning("ytmusic create_playlist returned an error payload: %s", result)
        return None

    async def add_playlist_items(self, playlist_id: str, video_ids: list[str]) -> bool:
        """Append videos to a playlist. Returns ``True`` on success."""
        result = await self._run("add_playlist_items", playlist_id, videoIds=video_ids)
        await self._invalidate_playlist(playlist_id)
        return _is_write_success(result)

    async def remove_playlist_items(self, playlist_id: str, videos: list[dict[str, Any]]) -> bool:
        """Remove playlist entries (each needs ``videoId`` and ``setVideoId``)."""
        result = await self._run("remove_playlist_items", playlist_id, videos)
        await self._invalidate_playlist(playlist_id)
        return _is_write_success(result)

    async def delete_playlist(self, playlist_id: str) -> bool:
        """Delete a playlist owned by the signed-in user."""
        result = await self._run("delete_playlist", playlist_id)
        await self._invalidate_playlist(playlist_id)
        await self._invalidate_library()
        return _is_write_success(result)

    async def _invalidate_playlist(self, playlist_id: str) -> None:
        await self._cache_delete(self._cache_key("get_playlist", playlist_id))

    async def _invalidate_library(self) -> None:
        await self._cache_delete(self._cache_key("get_library_playlists"))


def _is_write_success(result: Any) -> bool:
    """Interpret a ytmusicapi write response.

    Mutations return either a status string (``STATUS_SUCCEEDED``) or a dict
    carrying one; anything else is an error payload.
    """
    if isinstance(result, str):
        return "SUCCEED" in result.upper()
    if isinstance(result, dict):
        return "SUCCEED" in str(result.get("status", "")).upper()
    return False
