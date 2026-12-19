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
from collections.abc import Awaitable, Callable
from typing import Any

from ytmusicapi import YTMusic
from ytmusicapi.navigation import (
    CAROUSEL_CONTENTS,
    GRID_ITEMS,
    NAVIGATION_BROWSE_ID,
    SECTION_LIST,
    SINGLE_COLUMN_TAB,
    TITLE,
    nav,
)
from ytmusicapi.parsers.browsing import parse_playlist

from src.app.core.clients.base import MusicSourceClient
from src.app.settings_context import current_settings

logger = logging.getLogger(__name__)

#: Resolves the current stored YouTube Music auth payload (None = anonymous).
#: Supplied by the caller/composition root: this module never imports the
#: service layer that owns config access.
AuthProvider = Callable[[], Awaitable[dict[str, Any] | None]]

# Sentinel distinguishing "no auth snapshot supplied" (resolve the current
# stored auth at call time, the historical behaviour) from an explicit
# snapshot — including an explicit ``None`` (anonymous).
_UNSET = object()


def _mood_playlists(client: YTMusic, params: str) -> list[dict[str, Any]]:
    """Return the playlists of one "Moods & Genres" category.

    Mirrors ``YTMusic.get_mood_playlists`` but tolerates mixed shelves. Genre
    pages also contain song, album and video carousels, and the SDK parser
    raises ``Unable to find 'navigationEndpoint'`` on those, which blanked
    roughly half the categories. Only playlist entries (``VL…`` browse ids)
    are parsed here; everything else is skipped.
    """
    response = client._send_request(  # noqa: SLF001 - the SDK has no public browse()
        "browse", {"browseId": "FEmusic_moods_and_genres_category", "params": params}
    )
    playlists: list[dict[str, Any]] = []
    for section in nav(response, SINGLE_COLUMN_TAB + SECTION_LIST):
        if "gridRenderer" in section:
            path = GRID_ITEMS
        elif "musicCarouselShelfRenderer" in section:
            path = CAROUSEL_CONTENTS
        elif "musicImmersiveCarouselShelfRenderer" in section:
            path = ["musicImmersiveCarouselShelfRenderer", "contents"]
        else:
            continue
        for item in nav(section, path, True) or []:
            renderer = item.get("musicTwoRowItemRenderer") or item.get(
                "musicResponsiveListItemRenderer"
            )
            if not isinstance(renderer, dict):
                continue
            browse_id = nav(renderer, TITLE + NAVIGATION_BROWSE_ID, True)
            if not isinstance(browse_id, str) or not browse_id.startswith("VL"):
                continue
            try:
                playlists.append(parse_playlist(renderer))
            except KeyError, IndexError, TypeError:
                logger.debug("Skipping unparsable playlist entry in mood %s", params)
    return playlists


class YouTubeMusicClient(MusicSourceClient):
    """Cached wrapper around the ``ytmusicapi`` ``YTMusic`` SDK."""

    source_id = "youtube_music"

    def __init__(self, auth_provider: AuthProvider | None = None) -> None:
        self._auth_provider = auth_provider
        self._client: YTMusic | None = None
        self._client_auth_key: str | None = None
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    # ── session management ──────────────────────────────────────────

    @property
    def _explore_timeout(self) -> int:
        return current_settings().ytmusic_explore_timeout_seconds

    async def _resolve_auth(self) -> dict[str, Any] | None:
        """Return the caller-supplied auth snapshot (``None`` = anonymous)."""
        if self._auth_provider is None:
            return None
        return await self._auth_provider()

    async def _get_client(self, auth: Any = _UNSET) -> YTMusic:
        """Return the SDK instance for the stored auth payload.

        The SDK holds its request headers, so it is rebuilt whenever the
        stored authentication changes. Pass an explicit *auth* snapshot
        (from :meth:`_auth_snapshot`) to pin the client to the same
        snapshot the cache key was derived from.
        """
        if auth is _UNSET:
            auth = await self._resolve_auth()
        key = json.dumps(auth, sort_keys=True) if auth else None
        if self._client is not None and self._client_auth_key == key:
            return self._client
        if auth:
            self._client = YTMusic(auth=auth)
        else:
            self._client = YTMusic()
        self._client_auth_key = key
        return self._client

    @staticmethod
    def _tag_for_auth(auth: dict[str, Any] | None) -> str:
        if not auth:
            return "anon"
        digest = hashlib.sha256(json.dumps(auth, sort_keys=True).encode()).hexdigest()
        return f"session:{digest[:16]}"

    async def _session_tag(self, auth: Any = _UNSET) -> str:
        """Return a stable tag identifying the current auth session.

        ``get_home`` returns a *personalised* feed, so its cache key is
        annotated with the identity of the session that produced it. After a
        re-auth the stored payload changes, which changes this tag — the old
        session's cached feed is never served afterwards, and simply expires
        at its TTL. The same tagging now covers playlist and search
        results, which can also vary by signed-in account/region.
        """
        if auth is _UNSET:
            auth = await self._resolve_auth()
        return self._tag_for_auth(auth)

    async def _auth_snapshot(self) -> tuple[dict[str, Any] | None, str]:
        """Resolve ``(auth, session_tag)`` from one auth lookup.

        Callers cache under the tag and fetch through the *same* auth
        snapshot, so a re-auth landing between key computation and fetch
        can never serve the new session's payload under the old key (or
        vice versa).
        """
        auth = await self._resolve_auth()
        return auth, self._tag_for_auth(auth)

    async def _run(
        self,
        method_name: str,
        *args,
        timeout_seconds: int | None = None,
        _auth: Any = _UNSET,
        **kwargs,
    ) -> Any:
        """Run a ``YTMusic`` method in a thread, serialised by a lock."""
        return await self._run_in_thread(
            method_name,
            lambda client: getattr(client, method_name)(*args, **kwargs),
            timeout_seconds=timeout_seconds,
            _auth=_auth,
        )

    async def _run_in_thread(
        self,
        label: str,
        call: Callable[[YTMusic], Any],
        *,
        timeout_seconds: int | None = None,
        _auth: Any = _UNSET,
    ) -> Any:
        """Run *call(client)* in a thread, serialised by a lock.

        Calls are bounded by ``yt_dlp_timeout`` unless *timeout_seconds*
        overrides it (Explore calls pass the separate, short explore
        timeout); a hung upstream request raises ``TimeoutError`` rather
        than stalling the pipeline. The worker runs on a persistent event
        loop, so the lock is created once and reused for the lifetime of
        the client.

        On timeout, the lock is held until the background thread completes
        to prevent concurrent access to the non-thread-safe SDK.
        """
        timeout = current_settings().yt_dlp_timeout if timeout_seconds is None else timeout_seconds
        if _auth is _UNSET:
            client = await self._get_client()
        else:
            client = await self._get_client(_auth)
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        await self._lock.acquire()
        task = asyncio.create_task(asyncio.to_thread(call, client))
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout)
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
                        logger.warning("ytmusic straggler %s failed: %s", label, exc)

            task.add_done_callback(_release_lock_on_done)
            raise TimeoutError(f"ytmusic {label} timed out after {timeout}s") from None
        except asyncio.CancelledError:
            lock = self._lock
            if lock is not None:
                if task.done():
                    lock.release()
                else:
                    task.add_done_callback(lambda t, lock=lock: lock.release())
            raise

    # ── cached interface ────────────────────────────────────────────

    async def get_playlist(self, playlist_id: str, limit: int | None = None) -> dict[str, Any]:
        # Key carries the session tag and the limit: results can vary by
        # signed-in account and by how many tracks were requested, and
        # neither may ever be served for a different session/limit.
        auth, session_tag = await self._auth_snapshot()
        return await self._cached(
            "get_playlist",
            (playlist_id, session_tag, f"limit:{limit}"),
            lambda: self._run("get_playlist", playlist_id, limit=limit, _auth=auth),
            self.playlist_cache_ttl,
        )

    async def get_home(self, force: bool = False) -> dict[str, Any]:
        """Return the personalised home feed for the current session."""
        auth, session_tag = await self._auth_snapshot()
        return await self._cached(
            "get_home",
            (session_tag,),
            lambda: self._run("get_home", timeout_seconds=self._explore_timeout, _auth=auth),
            self.explore_cache_ttl,
            force=force,
        )

    async def has_auth(self) -> bool:
        """Whether a YouTube Music account is configured.

        Lets callers skip endpoints that can only fail without credentials —
        ``get_home`` spends seconds failing before it reports auth-required.
        """
        return bool(await self._resolve_auth())

    async def get_charts(self, force: bool = False) -> dict[str, Any]:
        return await self._cached(
            "get_charts",
            (),
            lambda: self._run("get_charts", timeout_seconds=self._explore_timeout),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_mood_categories(self, force: bool = False) -> dict[str, Any]:
        return await self._cached(
            "get_mood_categories",
            (),
            lambda: self._run("get_mood_categories", timeout_seconds=self._explore_timeout),
            self.explore_cache_ttl,
            force=force,
        )

    async def get_mood_playlists(self, mood_id: str, force: bool = False) -> list[dict[str, Any]]:
        return await self._cached(
            "get_mood_playlists",
            (mood_id,),
            lambda: self._run_in_thread(
                "get_mood_playlists",
                lambda client: _mood_playlists(client, mood_id),
                timeout_seconds=self._explore_timeout,
            ),
            self.explore_cache_ttl,
            force=force,
        )

    async def search_playlists(self, query: str, force: bool = False) -> list[dict[str, Any]]:
        auth, session_tag = await self._auth_snapshot()
        return await self._cached(
            "search_playlists",
            (query, session_tag),
            lambda: self._run(
                "search",
                query,
                filter="playlists",
                timeout_seconds=self._explore_timeout,
                _auth=auth,
            ),
            self.explore_cache_ttl,
            force=force,
        )
