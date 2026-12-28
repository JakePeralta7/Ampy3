"""Fail-open Valkey cache for Lidarr unmatched-artist lookups.

Missing Artists asks Lidarr/MusicBrainz to look up each local artist name.
Caching sanitized lookup results per connection revision and normalized artist
key keeps paging and back/forward navigation fast without repeating those
outbound calls. The cached set of Lidarr artist MusicBrainz IDs replaces one
per-row existence request with a single cached list read.

Only public artist metadata is stored; API keys and local track details never
enter cache keys or values. Cache failures are logged at debug level and
treated as misses so an unavailable Valkey never blocks the listing.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from app.services.valkey import ValkeyService

logger = logging.getLogger(__name__)

LOOKUP_CACHE_TTL_SECONDS = 1800
EXISTING_ARTIST_IDS_CACHE_TTL_SECONDS = 300
CACHE_OPERATION_TIMEOUT_SECONDS = 0.5
_CACHE_ROOT = "ampy3:lidarr:listing:v1"


def lookup_cache_key(connection_id: int, revision: int, artist_key: str) -> str:
    """Return the cache key for one artist lookup under a connection revision."""
    return f"{_CACHE_ROOT}:lookup:{connection_id}:{revision}:{artist_key}"


def existing_artist_ids_cache_key(connection_id: int, revision: int) -> str:
    """Return the cache key for the Lidarr artist MusicBrainz ID set."""
    return f"{_CACHE_ROOT}:existing:{connection_id}:{revision}"


def _sync_client() -> Any:
    """Use the loop-independent Valkey client through ``asyncio.to_thread``."""
    return ValkeyService.get_sync_instance()


def _cache_lookup_results(results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for item in results:
        foreign = str(item.get("foreign_artist_id") or "").strip()[:64]
        name = str(item.get("artist_name") or "").strip()[:255]
        if not foreign or not name:
            continue
        disambiguation = item.get("disambiguation")
        payload.append(
            {
                "foreign_artist_id": foreign,
                "artist_name": name,
                "disambiguation": (str(disambiguation).strip()[:255] if disambiguation else None),
                # Existence is re-derived from the separately cached artist-ID
                # set so an add/delete in Lidarr is not masked by stale lookup
                # metadata.
                "in_lidarr": False,
            }
        )
    return payload


def _decode_lookup_results(raw: str | None) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except TypeError, ValueError:
        return None
    if not isinstance(data, list):
        return None
    decoded: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            return None
        foreign = str(item.get("foreign_artist_id") or "").strip()
        name = str(item.get("artist_name") or "").strip()
        if not foreign or not name:
            return None
        disambiguation = item.get("disambiguation")
        decoded.append(
            {
                "foreign_artist_id": foreign[:64],
                "artist_name": name[:255],
                "disambiguation": (str(disambiguation).strip()[:255] if disambiguation else None),
                "in_lidarr": False,
            }
        )
    return decoded


async def get_lookup_results(
    connection_id: int,
    revision: int,
    artist_keys: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """Read cached lookup results, omitting misses and malformed entries."""
    unique_keys = tuple(dict.fromkeys(artist_keys))
    if not unique_keys:
        return {}
    cache_keys = [
        lookup_cache_key(connection_id, revision, artist_key) for artist_key in unique_keys
    ]

    def _read() -> list[str | None]:
        client = _sync_client()
        return [client.get(cache_key) for cache_key in cache_keys]

    try:
        async with asyncio.timeout(CACHE_OPERATION_TIMEOUT_SECONDS):
            raw_values = await asyncio.to_thread(_read)
    except Exception as exc:  # noqa: BLE001 - cache must never block the listing
        logger.debug("Lidarr lookup cache read failed (non-fatal): %s", exc)
        return {}
    hits: dict[str, list[dict[str, Any]]] = {}
    for artist_key, raw in zip(unique_keys, raw_values, strict=True):
        decoded = _decode_lookup_results(raw)
        if decoded is not None:
            hits[artist_key] = decoded
    return hits


async def set_lookup_results(
    connection_id: int,
    revision: int,
    results_by_artist_key: Mapping[str, Sequence[Mapping[str, Any]]],
) -> None:
    """Write sanitized lookup results with a bounded TTL (best effort)."""
    if not results_by_artist_key:
        return
    entries = [
        (
            lookup_cache_key(connection_id, revision, artist_key),
            json.dumps(_cache_lookup_results(results), separators=(",", ":")),
        )
        for artist_key, results in results_by_artist_key.items()
    ]

    def _write() -> None:
        client = _sync_client()
        for cache_key, payload in entries:
            client.setex(cache_key, LOOKUP_CACHE_TTL_SECONDS, payload)

    try:
        async with asyncio.timeout(CACHE_OPERATION_TIMEOUT_SECONDS):
            await asyncio.to_thread(_write)
    except Exception as exc:  # noqa: BLE001 - cache must never block the listing
        logger.debug("Lidarr lookup cache write failed (non-fatal): %s", exc)


async def get_existing_artist_ids(
    connection_id: int,
    revision: int,
) -> frozenset[str] | None:
    """Return the cached Lidarr artist MusicBrainz ID set, or ``None`` on miss."""
    cache_key = existing_artist_ids_cache_key(connection_id, revision)
    try:
        async with asyncio.timeout(CACHE_OPERATION_TIMEOUT_SECONDS):
            raw = await asyncio.to_thread(_sync_client().get, cache_key)
    except Exception as exc:  # noqa: BLE001 - cache must never block the listing
        logger.debug("Lidarr existing-artist cache read failed (non-fatal): %s", exc)
        return None
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except TypeError, ValueError:
        return None
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        return None
    return frozenset(item for item in data if item)


async def set_existing_artist_ids(
    connection_id: int,
    revision: int,
    foreign_artist_ids: frozenset[str],
) -> None:
    """Cache the Lidarr artist MusicBrainz ID set with a bounded TTL."""
    cache_key = existing_artist_ids_cache_key(connection_id, revision)
    payload = json.dumps(sorted(foreign_artist_ids), separators=(",", ":"))

    def _write() -> None:
        _sync_client().setex(cache_key, EXISTING_ARTIST_IDS_CACHE_TTL_SECONDS, payload)

    try:
        async with asyncio.timeout(CACHE_OPERATION_TIMEOUT_SECONDS):
            await asyncio.to_thread(_write)
    except Exception as exc:  # noqa: BLE001 - cache must never block the listing
        logger.debug("Lidarr existing-artist cache write failed (non-fatal): %s", exc)


def invalidate_listing_cache_sync(connection_id: int, revision: int) -> None:
    """Drop cached Lidarr artist IDs after a worker mutation (best effort).

    Lookup results remain reusable because they are classified against the
    fresh artist-ID set; only that set needs invalidation after an add.
    """
    try:
        _sync_client().delete(existing_artist_ids_cache_key(connection_id, revision))
    except Exception as exc:  # noqa: BLE001 - cache must never break worker completion
        logger.debug("Lidarr listing cache invalidation failed (non-fatal): %s", exc)
