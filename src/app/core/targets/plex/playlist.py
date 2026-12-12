"""Plex playlist operations (CRUD, search, details)."""

import json
import logging
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter, deque
from typing import Any

import httpx

from src.app.core.errors import UpstreamUnavailableError
from src.app.core.targets.plex.client import PlexClient, parse_track_guids
from src.app.core.targets.plex_errors import categorize_plex_error
from src.app.core.targets.retry import (
    call_with_retry,
    is_explicit_transient_http_error,
    is_not_found,
    to_upstream_error,
)

logger = logging.getLogger(__name__)


def _plex_is_transient(error: Exception) -> bool:
    return categorize_plex_error(error).is_transient


def _multiset_excess(source: list[str], allowed: Counter[str]) -> list[str]:
    """Items of *source* (in order, with multiplicity) beyond *allowed*."""
    remaining = Counter(allowed)
    excess: list[str] = []
    for item in source:
        if remaining[item] > 0:
            remaining[item] -= 1
        else:
            excess.append(item)
    return excess


def _multiset_kept(source: list[str], allowed: Counter[str]) -> list[str]:
    """Items of *source* (in order) covered by *allowed* (first copies)."""
    remaining = Counter(allowed)
    kept: list[str] = []
    for item in source:
        if remaining[item] > 0:
            remaining[item] -= 1
            kept.append(item)
    return kept


class PlexPlaylistManager:
    """Handles all playlist operations for Plex."""

    def __init__(self, client: PlexClient) -> None:
        self._client = client

    async def client_url(self, playlist_id: str) -> str:
        """Return the Plex web-app URL that opens the given playlist."""
        machine_id = await self._client._ensure_machine_id()
        rating_key = self._client._rating_key(playlist_id)
        key_param = urllib.parse.quote(f"/playlists/{rating_key}", safe="")
        return (
            f"{self._client.base_url.rstrip('/')}/web/index.html"
            f"#!/server/{machine_id}/playlist?key={key_param}"
        )

    async def search_playlists(self, query: str) -> list[dict[str, Any]]:
        """Searches for playlists matching a title or description.

        Transport/5xx failures raise :class:`UpstreamUnavailableError` —
        returning ``[]`` there would make playlist lookup report "no such
        playlist" and create a duplicate on the next sync.
        """

        async def _fetch():
            resp = await self._client.client.get("/playlists")
            resp.raise_for_status()
            return resp

        try:
            response = await call_with_retry(_fetch, is_transient=_plex_is_transient)
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return []
            self._client._log_plex_error("search_playlists", e)
            raise to_upstream_error("Plex playlist search", e) from e
        except httpx.HTTPError as e:
            self._client._log_plex_error("search_playlists", e)
            raise to_upstream_error("Plex playlist search", e) from e
        try:
            root = ET.fromstring(response.text)
            results = []
            for pl in root.findall(".//Playlist"):
                title = pl.get("title", "")
                if not query or query.lower() in title.lower():
                    results.append(
                        {
                            "title": title,
                            "rating_key": pl.get("ratingKey"),
                            "playlist_id": pl.get("ratingKey"),
                            "summary": pl.get("summary", ""),
                            "track_count": int(pl.get("leafCount", 0)),
                        }
                    )

            logger.debug("Found %d playlists matching query: %s", len(results), query or "*")
            return results
        except ET.ParseError as e:
            logger.error("XML parse error in search_playlists: %s", e)
            raise to_upstream_error("Plex playlist search", e) from e

    async def get_playlist_details(self, playlist_id: str) -> dict[str, Any] | None:
        """Gets full details for a specific playlist.

        ``None`` is reserved for a genuine absence (404 / no Playlist
        element); transport and 5xx failures raise upstream-unavailable so
        callers do not mistake "Plex is down" for "playlist is gone" and
        create a duplicate.
        """

        async def _fetch():
            resp = await self._client.client.get(f"/playlists/{playlist_id}")
            resp.raise_for_status()
            return resp

        try:
            response = await call_with_retry(_fetch, is_transient=_plex_is_transient)
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return None
            self._client._log_plex_error(f"get_playlist_details({playlist_id})", e)
            raise to_upstream_error(f"Plex playlist details {playlist_id}", e) from e
        except httpx.HTTPError as e:
            self._client._log_plex_error(f"get_playlist_details({playlist_id})", e)
            raise to_upstream_error(f"Plex playlist details {playlist_id}", e) from e
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError as e:
            logger.warning("Failed to parse playlist details XML for %s", playlist_id)
            raise to_upstream_error(f"Plex playlist details {playlist_id}", e) from e
        playlist = root.find("Playlist")
        if playlist is None:
            return None
        return playlist.attrib

    async def create_playlist(
        self,
        title: str,
        items: list[dict[str, Any]],
        custom_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Creates a new Plex playlist and adds matched tracks to it."""
        try:
            mi = await self._client._ensure_machine_id()
            params = [
                ("title", title),
                ("type", "audio"),
                ("smart", "0"),
            ]
            if custom_metadata:
                params.append(("summary", json.dumps(custom_metadata)))

            key = None
            if items:
                key = self._client._rating_key(items[0].get("item_id", ""))
                if key:
                    params.append(
                        ("uri", f"server://{mi}/com.plexapp.plugins.library/library/metadata/{key}")
                    )

            qs = "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in params)

            async def _send_create():
                request = self._client.client.build_request("POST", f"/playlists?{qs}")
                request.headers.pop("Content-Type", None)
                resp = await self._client.client.send(request)
                resp.raise_for_status()
                return resp

            # Non-idempotent create: retry only explicit 429/5xx responses
            # (see retry.is_explicit_transient_http_error).  A transport
            # timeout may already have created the playlist server-side;
            # retrying under the transient-wide Plex predicate would
            # duplicate it.
            response = await call_with_retry(
                _send_create, is_transient=is_explicit_transient_http_error
            )

            root = ET.fromstring(response.text)
            playlist = root.find(".//Playlist")
            if playlist is None:
                logger.error("No playlist in response after creation")
                return None

            playlist_id = playlist.get("ratingKey")
            if playlist_id is None:
                logger.error("Created playlist has no ratingKey")
                return None
            logger.info("Created playlist '%s' with ID: %s", title, playlist_id)

            expected = len([item for item in items if item.get("item_id")])
            remaining = [item["item_id"] for item in items[1:] if item.get("item_id")]
            accepted = 1 if key else 0
            if remaining:
                accepted += await self.add_items_to_playlist(playlist_id, remaining)

            if accepted < expected:
                # Leaving a half-written playlist behind would look like a
                # successful sync on the next run; remove it instead.
                logger.error(
                    "Playlist %s: Plex accepted %d/%d tracks — discarding the playlist",
                    playlist_id,
                    accepted,
                    expected,
                )
                await self.delete_playlist(playlist_id)
                return None

            return playlist_id
        except httpx.HTTPError as e:
            self._client._log_plex_error("create_playlist", e)
            return None
        except ET.ParseError as e:
            logger.error("XML parse error in create_playlist: %s", e)
            return None

    async def update_playlist(self, playlist_id: str, items: list[dict[str, Any]]) -> bool:
        """Update playlist items in place while preserving its Plex ID.

        Multiset (``Counter``) arithmetic throughout: a track appearing
        twice in the playlist is two entries, so "remove one copy" and
        "add one copy" are distinct from set membership.  The current
        contents are snapshotted before any mutation; on a mid-update
        failure (short remove/add counts, or an exception after mutations
        began) the snapshot is restored best-effort so a failed reorder
        never leaves a half-emptied playlist behind.  A failure to even
        *read* the current contents raises upstream-unavailable before
        anything was touched.
        """
        # Snapshot first: failures here raise (nothing mutated yet), and
        # the snapshot is the restore point for failures below.
        current_items = await self.get_items_in_playlist(playlist_id)
        snapshot_ids = [item["item_id"] for item in current_items if item.get("item_id")]
        desired_ids = [item["item_id"] for item in items if item.get("item_id")]

        if snapshot_ids == desired_ids:
            logger.debug(
                "Playlist %s already up to date (%d items)",
                playlist_id,
                len(snapshot_ids),
            )
            return True

        current_counter = Counter(snapshot_ids)
        desired_counter = Counter(desired_ids)
        # Excess copies currently present, and deficit copies wanted —
        # each in playlist/desired order, multiplicity preserved.
        to_remove = _multiset_excess(snapshot_ids, desired_counter)
        to_add_ids = _multiset_excess(desired_ids, current_counter)
        remaining_ids = _multiset_kept(snapshot_ids, desired_counter)

        mutated = False
        try:
            needs_reorder = self._playlist_needs_reorder(remaining_ids, to_add_ids, desired_ids)

            if needs_reorder:
                # Append-only cannot reach the desired order (Plex adds go
                # to the end): rebuild the whole list — remove *every*
                # physical entry (including excess copies), then add in
                # desired order.
                if snapshot_ids:
                    mutated = True
                    removed = await self.remove_items_from_playlist(playlist_id, snapshot_ids)
                    if removed < len(snapshot_ids):
                        logger.error(
                            "Playlist %s: only removed %d/%d items during reorder",
                            playlist_id,
                            removed,
                            len(snapshot_ids),
                        )
                        await self._restore_playlist(playlist_id, snapshot_ids)
                        return False
                if desired_ids:
                    mutated = True
                    added = await self.add_items_to_playlist(playlist_id, desired_ids)
                    if added < len(desired_ids):
                        logger.error(
                            "Playlist %s: only added %d/%d items during reorder",
                            playlist_id,
                            added,
                            len(desired_ids),
                        )
                        await self._restore_playlist(playlist_id, snapshot_ids)
                        return False
                logger.info("Reordered playlist %s: %d items", playlist_id, len(desired_ids))
            else:
                if to_remove:
                    mutated = True
                    removed = await self.remove_items_from_playlist(playlist_id, to_remove)
                    if removed < len(to_remove):
                        logger.error(
                            "Playlist %s: only removed %d/%d stale items",
                            playlist_id,
                            removed,
                            len(to_remove),
                        )
                        await self._restore_playlist(playlist_id, snapshot_ids)
                        return False
                if to_add_ids:
                    mutated = True
                    added = await self.add_items_to_playlist(playlist_id, to_add_ids)
                    if added < len(to_add_ids):
                        logger.error(
                            "Playlist %s: only added %d/%d new items",
                            playlist_id,
                            added,
                            len(to_add_ids),
                        )
                        await self._restore_playlist(playlist_id, snapshot_ids)
                        return False
                logger.info(
                    "Updated playlist %s: removed %d, added %d",
                    playlist_id,
                    len(to_remove),
                    len(to_add_ids),
                )
            return True
        except Exception as e:
            logger.error("Failed to update playlist %s in place: %s", playlist_id, e)
            if mutated:
                await self._restore_playlist(playlist_id, snapshot_ids)
            return False

    async def _restore_playlist(self, playlist_id: str, snapshot_ids: list[str]) -> bool:
        """Best-effort restore of a playlist to its pre-update snapshot.

        Clears whatever the failed update left behind and re-adds the
        snapshot in order.  Returns whether the playlist verifiably holds
        exactly the snapshot afterwards; the caller reports the overall
        update as failed either way.

        The snapshot is appended only once the remnants are verifiably
        gone: appending on top of a partially-failed clear would duplicate
        tracks and leave the playlist worse than the failed update did.
        """
        try:
            current_items = await self.get_items_in_playlist(playlist_id)
            current_ids = [i["item_id"] for i in current_items if i.get("item_id")]
            if current_ids:
                removed = await self.remove_items_from_playlist(playlist_id, current_ids)
                if removed < len(current_ids):
                    logger.error(
                        "Playlist %s: restore cleared only %d/%d remnants; "
                        "not appending snapshot on top of them",
                        playlist_id,
                        removed,
                        len(current_ids),
                    )
                    return False
                remaining_items = await self.get_items_in_playlist(playlist_id)
                remaining_ids = [i["item_id"] for i in remaining_items if i.get("item_id")]
                if remaining_ids:
                    logger.error(
                        "Playlist %s: restore clear left %d entries behind; not appending snapshot",
                        playlist_id,
                        len(remaining_ids),
                    )
                    return False
            if snapshot_ids:
                added = await self.add_items_to_playlist(playlist_id, snapshot_ids)
                if added < len(snapshot_ids):
                    return False
            restored_items = await self.get_items_in_playlist(playlist_id)
            restored_ids = [i["item_id"] for i in restored_items if i.get("item_id")]
            return restored_ids == snapshot_ids
        except Exception as e:  # noqa: BLE001 - restore is best-effort
            logger.error("Failed to restore playlist %s after failed update: %s", playlist_id, e)
            return False

    @staticmethod
    def _playlist_needs_reorder(
        remaining_ids: list[str],
        to_add_ids: list[str],
        desired_ids: list[str],
    ) -> bool:
        """Whether append-only edits cannot reach *desired_ids* order.

        Appends land at the end, so append-only works iff the desired list
        is exactly the remaining entries followed by the additions (in
        desired order).  Anything else — remaining entries out of order,
        duplicates interleaved, additions in the middle — needs a rebuild.
        """
        if not remaining_ids:
            return False
        additions_in_desired_order = _multiset_excess(desired_ids, Counter(remaining_ids))
        return desired_ids != [*remaining_ids, *additions_in_desired_order]

    async def delete_playlist(self, playlist_id: str) -> bool:
        """Deletes a playlist from Plex."""

        async def _delete():
            resp = await self._client.client.delete(f"/playlists/{playlist_id}")
            resp.raise_for_status()
            return resp

        try:
            await call_with_retry(_delete, is_transient=_plex_is_transient)
            logger.info("Successfully deleted playlist %s", playlist_id)
            return True
        except httpx.HTTPError as e:
            self._client._log_plex_error(f"delete_playlist({playlist_id})", e)
            return False

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict[str, Any]]:
        """Retrieves all individual items within a given playlist with pagination.

        Transport/5xx failures raise upstream-unavailable: returning ``[]``
        there would make the update algorithm believe the playlist is empty
        and re-add everything (duplicates) or wipe it on a "remove-all"
        path.  Only a genuine 404 (playlist gone) yields ``[]``.
        """
        items = []
        offset = 0
        limit = 500

        try:
            while True:
                url = f"/playlists/{playlist_id}/items?limit={limit}&offset={offset}"

                async def _fetch_page(url: str = url):
                    resp = await self._client.client.get(url)
                    resp.raise_for_status()
                    return resp

                response = await call_with_retry(_fetch_page, is_transient=_plex_is_transient)

                root = ET.fromstring(response.text)
                tracks = root.findall(".//Track")

                logger.debug(
                    "Playlist %s: Retrieved %d tracks at offset %d",
                    playlist_id,
                    len(tracks),
                    offset,
                )

                if not tracks:
                    logger.debug(
                        "Playlist %s: No more tracks at offset %s, stopping pagination",
                        playlist_id,
                        offset,
                    )
                    break

                for track in tracks:
                    artist_name = track.get("grandparentTitle", "")
                    raw_dur = track.get("duration", 0)
                    dur = int(raw_dur) // 1000 if track.get("duration") else 0
                    items.append(
                        {
                            "item_id": track.get("key"),
                            "playlist_item_id": track.get("playlistItemID"),
                            "title": track.get("title"),
                            "artist_name": artist_name,
                            "album_name": track.get("parentTitle"),
                            "duration": dur,
                            "guids": parse_track_guids(track),
                        }
                    )

                if len(tracks) < limit:
                    logger.debug(
                        "Playlist %s: Got %d tracks (less than limit %s), stopping pagination",
                        playlist_id,
                        len(tracks),
                        limit,
                    )
                    break

                offset += limit

            logger.debug("Playlist %s: Total items retrieved: %d", playlist_id, len(items))
            return items
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return []
            self._client._log_plex_error(f"get_items_in_playlist({playlist_id})", e)
            raise to_upstream_error(f"Plex playlist items {playlist_id}", e) from e
        except (httpx.HTTPError, ET.ParseError) as e:
            self._client._log_plex_error(f"get_items_in_playlist({playlist_id})", e)
            raise to_upstream_error(f"Plex playlist items {playlist_id}", e) from e

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        """Adds tracks to a playlist one at a time to avoid URL length issues."""
        if not item_ids:
            return 0

        mi = await self._client._ensure_machine_id()
        added_count = 0

        for i, raw_id in enumerate(item_ids):
            uri = f"server://{mi}/com.plexapp.plugins.library/library/metadata/{self._client._rating_key(raw_id)}"
            params = {"uri": uri}

            async def _put_item(params: dict[str, str] = params):
                resp = await self._client.client.put(
                    f"/playlists/{playlist_id}/items", params=params
                )
                resp.raise_for_status()
                return resp

            try:
                # Non-idempotent add: explicit 429/5xx only — a transport
                # timeout may already have added the item server-side.
                await call_with_retry(_put_item, is_transient=is_explicit_transient_http_error)
                added_count += 1
                logger.debug(
                    "Added item %d/%d to playlist %s",
                    i + 1,
                    len(item_ids),
                    playlist_id,
                )
            except httpx.HTTPError as e:
                self._client._log_plex_error(f"add_items_to_playlist({playlist_id})", e)

        return added_count

    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        """Removes tracks from a playlist one at a time.

        Plex addresses playlist entries by their ``playlistItemID``, not by the
        track's metadata key. ``DELETE /playlists/{id}/items?uri=...`` is not a
        filter: it empties the whole playlist, which silently dropped every
        track whenever a sync had to remove one.
        """
        if not item_ids:
            return 0

        entries = await self.get_items_in_playlist(playlist_id)
        # Map item_id -> queue of playlist entry ids, in playlist order.
        # A dict keyed by item_id would collapse duplicate entries of the
        # same track into one and remove the wrong count.
        playlist_item_ids: dict[str, deque[str]] = {}
        for entry in entries:
            if entry.get("item_id") and entry.get("playlist_item_id"):
                playlist_item_ids.setdefault(entry["item_id"], deque()).append(
                    entry["playlist_item_id"]
                )

        removed_count = 0

        for i, raw_id in enumerate(item_ids):
            queue = playlist_item_ids.get(raw_id)
            if not queue:
                logger.warning(
                    "Playlist %s: no playlist entry for item %s, skipping removal",
                    playlist_id,
                    raw_id,
                )
                continue
            playlist_item_id = queue.popleft()
            try:

                async def _delete_entry(playlist_item_id: str = playlist_item_id):
                    resp = await self._client.client.delete(
                        f"/playlists/{playlist_id}/items/{playlist_item_id}"
                    )
                    resp.raise_for_status()
                    return resp

                await call_with_retry(_delete_entry, is_transient=_plex_is_transient)
                removed_count += 1
                logger.debug(
                    "Removed item %d/%d from playlist %s",
                    i + 1,
                    len(item_ids),
                    playlist_id,
                )
            except httpx.HTTPError as e:
                self._client._log_plex_error(f"remove_items_from_playlist({playlist_id})", e)

        return removed_count
