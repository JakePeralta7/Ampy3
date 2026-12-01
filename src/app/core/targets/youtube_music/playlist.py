"""YouTube Music playlist operations (CRUD, details, identity lookup).

Playlist identity is persisted in the playlist *description* as the same JSON
blob Plex/Jellyfin store in their summary/overview field, so a sync whose
junction row was lost can recover its playlist instead of creating a duplicate.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from src.app.core.targets.playlist_lookup import (
    find_playlist_by_name,
    find_playlist_by_source_id,
)

logger = logging.getLogger(__name__)

#: Public URL shape of a YouTube Music playlist.
PLAYLIST_URL = "https://music.youtube.com/playlist?list={playlist_id}"


def _duration_ms(entry: dict[str, Any]) -> int | None:
    """Return a track length in milliseconds from a ytmusicapi entry."""
    seconds = entry.get("duration_seconds")
    if isinstance(seconds, int | float) and seconds > 0:
        return int(seconds * 1000)
    raw = entry.get("duration")
    if isinstance(raw, str) and ":" in raw:
        try:
            minutes, secs = raw.split(":")[:2]
            return (int(minutes) * 60 + int(secs)) * 1000
        except ValueError:
            return None
    return None


def _artist_names(entry: dict[str, Any]) -> str:
    artists = entry.get("artists") or []
    return ", ".join(a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name"))


def track_out(entry: dict[str, Any]) -> dict[str, Any]:
    """Map a ytmusicapi song/playlist entry to a target track dict."""
    album = entry.get("album")
    return {
        "item_id": entry.get("videoId") or "",
        "title": entry.get("title") or "",
        "artist_name": _artist_names(entry),
        "album_name": album.get("name", "") if isinstance(album, dict) else "",
        "duration_ms": _duration_ms(entry),
        "set_video_id": entry.get("setVideoId"),
    }


class YouTubeMusicPlaylistManager:
    """Playlist CRUD backed by the shared YouTube Music client."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def client_url(self, playlist_id: str) -> str:
        return PLAYLIST_URL.format(playlist_id=playlist_id)

    # ── listing ─────────────────────────────────────────────────────

    async def _list_playlists(self) -> list[dict[str, Any]]:
        """List the user's playlists (library items carry no description)."""
        try:
            playlists = await self._client.get_library_playlists()
        except Exception as exc:
            logger.error("Failed to list YouTube Music playlists: %s", exc)
            return []

        out: list[dict[str, Any]] = []
        for playlist in playlists:
            playlist_id = playlist.get("playlistId")
            if not playlist_id:
                continue
            out.append(
                {
                    "playlist_id": playlist_id,
                    "title": playlist.get("title") or "",
                    "summary": "",
                    "track_count": _as_int(playlist.get("count")),
                    "owned": bool(playlist.get("owned")),
                }
            )
        return out

    async def search_playlists(self, query: str) -> list[dict[str, Any]]:
        playlists = await self._list_playlists()
        if not query:
            return playlists
        needle = query.lower().strip()
        return [p for p in playlists if needle in p["title"].lower()]

    async def get_playlist_details(self, playlist_id: str) -> dict[str, Any] | None:
        try:
            data = await self._client.get_playlist(playlist_id, limit=None)
        except Exception as exc:
            logger.warning("Failed to read YouTube Music playlist %s: %s", playlist_id, exc)
            return None
        if not isinstance(data, dict) or not data:
            return None
        tracks = data.get("tracks") or []
        return {
            "playlist_id": playlist_id,
            "title": data.get("title") or "",
            "summary": data.get("description") or "",
            "track_count": len(tracks),
            "owned": bool(data.get("owned")),
        }

    # ── identity lookup ─────────────────────────────────────────────

    async def get_playlist_by_name(self, name: str) -> dict[str, Any] | None:
        return find_playlist_by_name(await self._list_playlists(), name)

    async def get_playlist_by_source_id(self, source_id: str) -> dict[str, Any] | None:
        """Recover an Ampy3 playlist by the metadata in its description.

        Library listings do not include descriptions, so each owned playlist is
        read once (a handful of calls, cached) and compared exactly.
        """
        for playlist in await self._list_playlists():
            if not playlist.get("owned"):
                continue
            details = await self.get_playlist_details(playlist["playlist_id"])
            if details and find_playlist_by_source_id([details], source_id):
                return details
        return None

    # ── items ───────────────────────────────────────────────────────

    async def _read_tracks(self, playlist_id: str, *, force: bool = True) -> list[dict[str, Any]]:
        """Read raw playlist entries, propagating upstream failures.

        Writes use this strict read: treating a failed read as "the playlist is
        empty" would either delete a freshly created playlist or append a
        second copy of every track instead of replacing them.
        """
        data = await self._client.get_playlist(playlist_id, limit=None, force=force)
        tracks = (data or {}).get("tracks") or []
        return [t for t in tracks if isinstance(t, dict) and t.get("videoId")]

    async def _entries(self, playlist_id: str, *, force: bool = True) -> list[dict[str, Any]]:
        """Best-effort read used by read-only callers."""
        try:
            return await self._read_tracks(playlist_id, force=force)
        except Exception as exc:
            logger.warning(
                "Failed to read tracks of YouTube Music playlist %s: %s", playlist_id, exc
            )
            return []

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict[str, Any]]:
        return [track_out(entry) for entry in await self._entries(playlist_id)]

    # ── writes ──────────────────────────────────────────────────────

    async def create_playlist(
        self,
        title: str,
        items: list[dict[str, Any]],
        custom_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        video_ids = _item_ids(items)
        description = json.dumps(custom_metadata, default=str) if custom_metadata else ""
        try:
            playlist_id = await self._client.create_playlist(
                title=title,
                description=description,
                video_ids=video_ids or None,
            )
        except Exception as exc:
            logger.error("Failed to create YouTube Music playlist '%s': %s", title, exc)
            return None
        if not playlist_id:
            return None

        # Read back what YouTube stored: a create call that reports an id but
        # silently drops tracks must not be reported as a successful sync. A
        # failed read is not proof of data loss, so it never deletes anything.
        try:
            stored = {entry["videoId"] for entry in await self._read_tracks(playlist_id)}
        except Exception as exc:
            logger.warning(
                "Created YouTube Music playlist %s but could not verify it: %s", playlist_id, exc
            )
            return playlist_id
        if not set(video_ids) <= stored:
            logger.error(
                "YouTube Music playlist %s stored %d/%d tracks — deleting it",
                playlist_id,
                len(stored),
                len(video_ids),
            )
            await self.delete_playlist(playlist_id)
            return None
        return playlist_id

    async def update_playlist(self, playlist_id: str, items: list[dict[str, Any]]) -> bool:
        """Replace the playlist contents, preserving the playlist id.

        YouTube Music has no atomic replace: remove the current entries, then
        add the desired ones in order. Both steps are verified.
        """
        desired = _item_ids(items)
        try:
            current = await self._read_tracks(playlist_id, force=True)
            removable = [e for e in current if e.get("setVideoId")]
            if len(removable) != len(current):
                logger.error(
                    "Playlist %s has %d entries without setVideoId — not owned by this account",
                    playlist_id,
                    len(current) - len(removable),
                )
                return False
            if removable and not await self._client.remove_playlist_items(playlist_id, removable):
                logger.error("Failed to clear YouTube Music playlist %s", playlist_id)
                return False

            if desired and not await self._client.add_playlist_items(playlist_id, desired):
                logger.error("Failed to add items to YouTube Music playlist %s", playlist_id)
                return False

            stored = {entry["videoId"] for entry in await self._read_tracks(playlist_id)}
            if not set(desired) <= stored:
                logger.error(
                    "YouTube Music playlist %s is missing %d of %d desired tracks",
                    playlist_id,
                    len(set(desired) - stored),
                    len(set(desired)),
                )
                return False
            return True
        except Exception as exc:
            logger.error("Failed updating YouTube Music playlist %s: %s", playlist_id, exc)
            return False

    async def delete_playlist(self, playlist_id: str) -> bool:
        try:
            return bool(await self._client.delete_playlist(playlist_id))
        except Exception as exc:
            logger.error("Failed deleting YouTube Music playlist %s: %s", playlist_id, exc)
            return False

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        ids = [i for i in item_ids if i]
        if not ids:
            return 0
        try:
            if await self._client.add_playlist_items(playlist_id, ids):
                return len(ids)
        except Exception as exc:
            logger.error("Failed adding items to YouTube Music playlist %s: %s", playlist_id, exc)
        return 0

    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        wanted = {i for i in item_ids if i}
        if not wanted:
            return 0
        entries = [
            entry
            for entry in await self._entries(playlist_id)
            if entry.get("videoId") in wanted and entry.get("setVideoId")
        ]
        if not entries:
            return 0
        try:
            if await self._client.remove_playlist_items(playlist_id, entries):
                return len(entries)
        except Exception as exc:
            logger.error(
                "Failed removing items from YouTube Music playlist %s: %s", playlist_id, exc
            )
        return 0


def _item_ids(items: list[dict[str, Any]]) -> list[str]:
    return [
        str(item.get("item_id") or item.get("id") or "")
        for item in items
        if item.get("item_id") or item.get("id")
    ]


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return 0


__all__ = ["PLAYLIST_URL", "YouTubeMusicPlaylistManager", "track_out"]
