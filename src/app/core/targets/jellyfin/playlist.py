"""Jellyfin playlist operations (CRUD, search, details)."""

import json
import logging
from collections import Counter
from typing import Any

import httpx

from src.app.core.targets.jellyfin.client import JellyfinClient
from src.app.core.targets.playlist_lookup import meta_from_summary
from src.app.core.targets.retry import (
    call_with_retry,
    is_explicit_transient_http_error,
    is_not_found,
    to_upstream_error,
)
from src.app.core.urls import source_id_from_url

logger = logging.getLogger(__name__)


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


class JellyfinPlaylistManager:
    """Handles all playlist operations for Jellyfin."""

    def __init__(self, client: JellyfinClient) -> None:
        self._client = client

    async def client_url(self, playlist_id: str) -> str:
        """Return the Jellyfin web-app URL that opens the given playlist item."""
        return f"{self._client.base_url}/web/index.html#/details?id={playlist_id}"

    async def search_playlists(self, query: str) -> list[dict[str, Any]]:
        """Search for playlists matching a title or description.

        Transport/5xx failures raise upstream-unavailable: returning ``[]``
        would make lookup report "no such playlist" and create a duplicate.
        """
        try:
            items = await self._client._get_all_items(
                f"/Users/{self._client.user_id}/Items",
                {
                    "IncludeItemTypes": "Playlist",
                    "Recursive": "true",
                    "Fields": "ChildCount,Overview",
                    "SortBy": "SortName",
                },
            )
            out = [self._client._playlist_out(item) for item in items]
            if not query:
                return out
            q = query.lower().strip()
            return [p for p in out if q in str(p.get("title", "")).lower()]
        except httpx.HTTPStatusError as exc:
            if is_not_found(exc):
                return []
            logger.error("Failed to search Jellyfin playlists: %s", exc)
            raise to_upstream_error("Jellyfin playlist search", exc) from exc
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Failed to search Jellyfin playlists: %s", exc)
            raise to_upstream_error("Jellyfin playlist search", exc) from exc

    async def get_playlist_details(self, playlist_id: str) -> dict[str, Any] | None:
        """Gets full details for a specific playlist.

        ``None`` only for a genuine 404; transport/5xx raise
        upstream-unavailable so callers do not create duplicates.
        """

        async def _fetch():
            resp = await self._client.client.get(
                f"/Users/{self._client.user_id}/Items/{playlist_id}"
            )
            resp.raise_for_status()
            return resp

        try:
            resp = await call_with_retry(_fetch)
            item = resp.json()
            return self._client._playlist_out(item)
        except httpx.HTTPStatusError as exc:
            if is_not_found(exc):
                return None
            logger.error("Failed to get Jellyfin playlist %s: %s", playlist_id, exc)
            raise to_upstream_error(f"Jellyfin playlist {playlist_id}", exc) from exc
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Failed to get Jellyfin playlist %s: %s", playlist_id, exc)
            raise to_upstream_error(f"Jellyfin playlist {playlist_id}", exc) from exc

    async def create_playlist(
        self,
        title: str,
        items: list[dict[str, Any]],
        custom_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Creates a new Jellyfin playlist and adds matched tracks to it."""
        ids = [str(i.get("item_id") or i.get("id") or "") for i in items]
        ids = [i for i in ids if i]
        try:
            # Current Jellyfin spec: POST /Playlists takes a JSON
            # CreatePlaylistDto body; the query-param form is marked
            # obsolete (ParameterObsolete) in PlaylistsController, with
            # query taking precedence only for backwards compatibility.
            # The DTO is {Name, Ids: [Guid], UserId, MediaType, Users,
            # IsPublic} — Users/IsPublic are omitted here so the server
            # defaults apply, exactly as the old query form left them.
            # There is no Overview field on the DTO (see the follow-up
            # metadata write below).
            body: dict[str, Any] = {
                "Name": title,
                "UserId": self._client.user_id,
                "MediaType": "Audio",
                "Ids": ids,
            }

            async def _create():
                resp = await self._client.client.post("/Playlists", json=body)
                resp.raise_for_status()
                return resp

            # Non-idempotent create: retry only explicit 429/5xx (see
            # is_explicit_transient_http_error).  A transport timeout may
            # already have created the playlist server-side; retrying would
            # orphan a duplicate Jellyfin cannot find by source id.
            resp = await call_with_retry(_create, is_transient=is_explicit_transient_http_error)
            data = resp.json()
            playlist_id = data.get("Id")
            if (not isinstance(playlist_id, str) or not playlist_id) and isinstance(
                data.get("ItemId"), str
            ):
                playlist_id = data["ItemId"]
            if not isinstance(playlist_id, str) or not playlist_id:
                logger.error("Jellyfin playlist creation response missing Id: %s", data)
                return None

            # CreatePlaylistDto has no Overview field: write metadata via a
            # follow-up item update so get_playlist_by_source_id can locate
            # this playlist by its source identity later.
            if custom_metadata:
                try:

                    async def _store_meta():
                        resp = await self._client.client.post(
                            f"/Items/{playlist_id}",
                            json={"Overview": json.dumps(custom_metadata, default=str)},
                        )
                        resp.raise_for_status()
                        return resp

                    await call_with_retry(_store_meta)
                except Exception as exc:
                    logger.warning(
                        "Created Jellyfin playlist %s but failed to store metadata: %s",
                        playlist_id,
                        exc,
                    )

            # Read back what the server actually stored. A create call that
            # answers with an Id but drops tracks would otherwise be reported
            # as a successful sync.
            if ids:
                stored = await self.get_items_in_playlist(playlist_id)
                if len(stored) < len(ids):
                    logger.error(
                        "Jellyfin playlist %s: server stored %d/%d tracks — discarding it",
                        playlist_id,
                        len(stored),
                        len(ids),
                    )
                    await self.delete_playlist(playlist_id)
                    return None

            return playlist_id
        except Exception as exc:
            logger.error("Failed to create Jellyfin playlist '%s': %s", title, exc)
            return None

    async def update_playlist(self, playlist_id: str, items: list[dict[str, Any]]) -> bool:
        """Update playlist items in place while preserving its Jellyfin ID.

        Multiset (``Counter``) diffing: edits are minimal (only excess
        copies removed, only deficit copies appended) unless append-only
        edits cannot reach the desired order, in which case the playlist
        is rebuilt.  The pre-update contents are snapshotted and restored
        best-effort on any mid-update failure, so a failed remove-all /
        add-all can never strand an empty or half-written playlist.  A
        failure to *read* the current contents raises before any mutation.
        """
        current = await self.get_items_in_playlist(playlist_id)
        snapshot_ids = [str(i.get("item_id")) for i in current if i.get("item_id")]
        desired_ids = [str(i.get("item_id") or i.get("id") or "") for i in items]
        desired_ids = [i for i in desired_ids if i]

        if snapshot_ids == desired_ids:
            return True

        current_counter = Counter(snapshot_ids)
        desired_counter = Counter(desired_ids)
        to_remove = _multiset_excess(snapshot_ids, desired_counter)
        to_add_ids = _multiset_excess(desired_ids, current_counter)
        remaining_ids = _multiset_kept(snapshot_ids, desired_counter)
        additions_in_order = _multiset_excess(desired_ids, Counter(remaining_ids))
        append_only_ok = desired_ids == [*remaining_ids, *additions_in_order]

        mutated = False
        try:
            if append_only_ok:
                if to_remove:
                    mutated = True
                    removed = await self.remove_items_from_playlist(playlist_id, to_remove)
                    if removed < len(to_remove):
                        logger.error(
                            "Jellyfin playlist %s: only removed %d/%d stale items",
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
                            "Jellyfin playlist %s: only added %d/%d desired items",
                            playlist_id,
                            added,
                            len(to_add_ids),
                        )
                        await self._restore_playlist(playlist_id, snapshot_ids)
                        return False
            else:
                # Desired order is unreachable by appends: rebuild.  Remove
                # every physical entry first, then add in desired order.
                if snapshot_ids:
                    mutated = True
                    removed = await self.remove_items_from_playlist(playlist_id, snapshot_ids)
                    if removed < len(snapshot_ids):
                        logger.error(
                            "Jellyfin playlist %s: only removed %d/%d items during rebuild",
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
                            "Jellyfin playlist %s: only added %d/%d desired items",
                            playlist_id,
                            added,
                            len(desired_ids),
                        )
                        await self._restore_playlist(playlist_id, snapshot_ids)
                        return False
            return True
        except Exception as exc:
            logger.error("Failed updating Jellyfin playlist %s: %s", playlist_id, exc)
            if mutated:
                await self._restore_playlist(playlist_id, snapshot_ids)
            return False

    async def _restore_playlist(self, playlist_id: str, snapshot_ids: list[str]) -> bool:
        """Best-effort restore of a playlist to its pre-update snapshot.

        The snapshot is appended only once the remnants are verifiably
        gone: appending on top of a partially-failed clear would duplicate
        tracks and leave the playlist worse than the failed update did.
        """
        try:
            current = await self.get_items_in_playlist(playlist_id)
            current_ids = [str(i.get("item_id")) for i in current if i.get("item_id")]
            if current_ids:
                removed = await self.remove_items_from_playlist(playlist_id, current_ids)
                if removed < len(current_ids):
                    logger.error(
                        "Jellyfin playlist %s: restore cleared only %d/%d remnants; "
                        "not appending snapshot on top of them",
                        playlist_id,
                        removed,
                        len(current_ids),
                    )
                    return False
                remaining = await self.get_items_in_playlist(playlist_id)
                remaining_ids = [str(i.get("item_id")) for i in remaining if i.get("item_id")]
                if remaining_ids:
                    logger.error(
                        "Jellyfin playlist %s: restore clear left %d entries behind; "
                        "not appending snapshot",
                        playlist_id,
                        len(remaining_ids),
                    )
                    return False
            if snapshot_ids:
                added = await self.add_items_to_playlist(playlist_id, snapshot_ids)
                if added < len(snapshot_ids):
                    return False
            restored = await self.get_items_in_playlist(playlist_id)
            restored_ids = [str(i.get("item_id")) for i in restored if i.get("item_id")]
            return restored_ids == snapshot_ids
        except Exception as exc:  # noqa: BLE001 - restore is best-effort
            logger.error("Failed to restore Jellyfin playlist %s: %s", playlist_id, exc)
            return False

    async def delete_playlist(self, playlist_id: str) -> bool:
        """Deletes a playlist from Jellyfin."""

        async def _delete():
            resp = await self._client.client.delete(f"/Items/{playlist_id}")
            resp.raise_for_status()
            return resp

        try:
            await call_with_retry(_delete)
            return True
        except Exception as exc:
            logger.error("Failed deleting Jellyfin playlist %s: %s", playlist_id, exc)
            return False

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict[str, Any]]:
        """Retrieves all individual items within a given playlist with pagination.

        Transport/5xx failures raise upstream-unavailable instead of
        pretending the playlist is empty; only a genuine 404 yields ``[]``.
        """
        try:
            items = await self._client._get_all_items(
                f"/Playlists/{playlist_id}/Items",
                {
                    "UserId": self._client.user_id,
                    "Fields": "RunTimeTicks,ArtistItems,Album,PlaylistItemId,ProviderIds",
                },
            )
            return [self._client._track_out(item) for item in items]
        except httpx.HTTPStatusError as exc:
            if is_not_found(exc):
                return []
            logger.error("Failed to list Jellyfin playlist items for %s: %s", playlist_id, exc)
            raise to_upstream_error(f"Jellyfin playlist items {playlist_id}", exc) from exc
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Failed to list Jellyfin playlist items for %s: %s", playlist_id, exc)
            raise to_upstream_error(f"Jellyfin playlist items {playlist_id}", exc) from exc

    @staticmethod
    def _meta_from_overview(playlist: dict[str, Any]) -> dict[str, Any]:
        return meta_from_summary(str(playlist.get("summary") or ""))

    @staticmethod
    def _source_id_from_url(url: str) -> str:
        return source_id_from_url(url)

    # ── Item management ──────────────────────────────────────────

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        """Adds tracks to a playlist."""
        if not item_ids:
            return 0
        ids = [str(i) for i in item_ids if i]
        if not ids:
            return 0
        try:
            # Checked against the current PlaylistsController: add-items
            # (and remove-items) still bind ids/userId/entryIds FromQuery
            # with no obsolete marker and no JSON-body alternative, unlike
            # create. The query form is therefore kept here deliberately.

            async def _add():
                resp = await self._client.client.post(
                    f"/Playlists/{playlist_id}/Items",
                    params={
                        "UserId": self._client.user_id,
                        "Ids": ",".join(ids),
                    },
                )
                resp.raise_for_status()
                return resp

            # Non-idempotent add: explicit 429/5xx only (see _create note).
            await call_with_retry(_add, is_transient=is_explicit_transient_http_error)
            return len(ids)
        except Exception as exc:
            logger.error("Failed adding items to Jellyfin playlist %s: %s", playlist_id, exc)
            return 0

    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        """Removes tracks from a playlist (one entry per requested copy)."""
        if not item_ids:
            return 0
        items = await self.get_items_in_playlist(playlist_id)
        # Counter demand: removing one copy of a duplicated track must
        # delete exactly one playlist entry, not every occurrence.
        demand = Counter(str(i) for i in item_ids)
        entry_ids: list[str] = []
        for item in items:
            item_id = str(item.get("item_id"))
            if demand[item_id] > 0 and item.get("playlist_item_id"):
                demand[item_id] -= 1
                entry_ids.append(str(item["playlist_item_id"]))
        if not entry_ids:
            return 0
        try:

            async def _remove():
                resp = await self._client.client.delete(
                    f"/Playlists/{playlist_id}/Items",
                    params={
                        "UserId": self._client.user_id,
                        "EntryIds": ",".join(entry_ids),
                    },
                )
                resp.raise_for_status()
                return resp

            await call_with_retry(_remove)
            return len(entry_ids)
        except Exception as exc:
            logger.error("Failed removing items from Jellyfin playlist %s: %s", playlist_id, exc)
            return 0
