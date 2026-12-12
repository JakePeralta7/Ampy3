"""Plex library search operations."""

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from src.app.core.errors import UpstreamUnavailableError
from src.app.core.matching import (
    _best_match,
    _extract_primary_artist,
    _find_exact_match,
    _normalize_album,
    normalize,
)
from src.app.core.targets.plex.client import PlexClient, parse_track_guids
from src.app.core.targets.plex_errors import categorize_plex_error
from src.app.core.targets.retry import call_with_retry, is_not_found, to_upstream_error
from src.app.core.targets.search import SearchStrategy, TitleArtistAlbumSearch
from src.app.core.urls import source_id_from_url

logger = logging.getLogger(__name__)


def _normalize_for_compare(text: str) -> str:
    """Normalize a string for quote-insensitive comparison.

    Plex stores artist names with curly quotes (U+2018/2019) while YTMusic
    sends straight quotes (U+0027).  This strips all quote characters so
    comparisons succeed regardless of the Unicode code point used.
    """
    return normalize(text, strip_quotes=True)


def _normalize_search_query(query: str) -> str:
    """Strip characters that cause Plex search API issues."""
    query = re.sub(r"\(.*?\)", "", query)
    query = re.sub(r"\[.*?\]", "", query)
    query = re.sub(r"\{.*?\}", "", query)
    query = re.sub(r"[(){}\[\]]", "", query)
    query = re.sub(r"\.{2,}", " ", query)
    query = query.replace(",", " ")
    return normalize(query, strip_quotes=True, collapse_whitespace=True)


def _is_transient(error: Exception) -> bool:
    return categorize_plex_error(error).is_transient


def _best_candidate(
    title: str,
    artist: str,
    tracks: list[dict[str, Any]],
    duration_ms: int | None = None,
    provider_ids: dict[str, str] | None = None,
    isrc: str | None = None,
) -> dict[str, Any] | None:
    """Return the strongest candidate without deciding whether it is right.

    Accepting here belongs to the active match rule: this used to gate on a
    title-only score at the default 0.75 threshold, which dropped legitimate
    candidates before the rule saw them (a containment title scores
    0.85 * 0.85 = 0.72). Scoring with the artist and no threshold keeps one
    candidate and defers the decision.

    The source ``duration_ms`` is threaded into the scoring so the
    pre-selection is duration-aware: a same-title candidate whose duration
    conflicts (live/outro variant) is penalised instead of winning blind on
    title+artist alone.  Candidates still carry their own ``duration_ms``
    for the match node to score.

    The source recording identifiers (``provider_ids``/``isrc``) are
    threaded the same way: ``_best_match`` runs its exact-ID fast path
    before fuzzy scoring, so a Guid/ISRC-identical candidate wins
    pre-selection here instead of being discarded by fuzzy scoring and
    never reaching the match strategy. (Only whitelisted recording-level
    keys participate — see ``matching.legacy``.)
    """
    if not tracks or not title:
        return None
    return _best_match(
        title,
        tracks,
        threshold=0.0,
        search_artist=artist or None,
        title_weight=0.6,
        artist_weight=0.4,
        search_duration_ms=duration_ms,
        search_provider_ids=provider_ids,
        search_isrc=isrc,
    )


class PlexSearchManager:
    """Handles all library search operations for Plex."""

    search_strategy: SearchStrategy = TitleArtistAlbumSearch()

    def __init__(self, client: PlexClient) -> None:
        self._client = client

    async def _expand_artists(
        self, dirs: list[ET.Element], genre: str = ""
    ) -> list[dict[str, Any]]:
        """Expands Directory (artist) entries into their tracks via allLeaves.

        Uses bounded concurrency (max 5 parallel requests) to avoid overwhelming
        the Plex server with sequential allLeaves calls.
        """
        semaphore = asyncio.Semaphore(5)

        async def fetch_artist_tracks(d: ET.Element) -> list[dict[str, Any]]:
            artist_name = d.get("title", "")
            artist_key = d.get("key", "")
            leaf_key = artist_key.replace("/children", "/allLeaves")
            async with semaphore:

                async def _fetch_leaves():
                    resp = await self._client.client.get(leaf_key)
                    resp.raise_for_status()
                    return resp

                try:
                    leaf_resp = await call_with_retry(_fetch_leaves, is_transient=_is_transient)
                    leaf_root = ET.fromstring(leaf_resp.text)
                    tracks = []
                    for track in leaf_root.findall(".//Track"):
                        duration_ms = int(track.get("duration", 0))
                        tracks.append(
                            {
                                "item_id": track.get("key"),
                                "title": track.get("title"),
                                "artist_name": track.get("grandparentTitle") or artist_name,
                                "album_name": track.get("parentTitle") or "",
                                "duration_ms": duration_ms,
                                "track_number": (
                                    int(track.get("index", 0)) if track.get("index") else None
                                ),
                                "genre": genre or None,
                                "guids": parse_track_guids(track),
                            }
                        )
                    return tracks
                except httpx.HTTPStatusError as e:
                    if is_not_found(e):
                        return []
                    self._client._log_plex_error(f"expand_artist({artist_name})", e)
                    raise to_upstream_error(f"Plex artist expansion for '{artist_name}'", e) from e
                except (httpx.HTTPError, ET.ParseError) as e:
                    self._client._log_plex_error(f"expand_artist({artist_name})", e)
                    raise to_upstream_error(f"Plex artist expansion for '{artist_name}'", e) from e

        results = await asyncio.gather(*[fetch_artist_tracks(d) for d in dirs])
        return [track for artist_tracks in results for track in artist_tracks]

    async def _get_xml(self, url: str, params: dict[str, str], operation: str) -> ET.Element:
        """GET + parse XML with retry; transport/5xx become upstream errors.

        A genuine 404 is the only error mapped to an empty container —
        callers distinguish "server said the resource is absent" from
        "the server could not answer", which must never look like an
        empty result set.
        """

        async def _fetch():
            resp = await self._client.client.get(url, params=params)
            resp.raise_for_status()
            return resp

        try:
            response = await call_with_retry(_fetch, is_transient=_is_transient)
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return ET.fromstring("<MediaContainer/>")
            self._client._log_plex_error(operation, e)
            raise to_upstream_error(operation, e) from e
        except httpx.HTTPError as e:
            self._client._log_plex_error(operation, e)
            raise to_upstream_error(operation, e) from e
        try:
            return ET.fromstring(response.text)
        except ET.ParseError as e:
            logger.error("XML parse error in %s: %s", operation, e)
            raise to_upstream_error(operation, e) from e

    async def search_artist_tracks(self, artist: str, genre: str = "") -> list[dict[str, Any]]:
        """Search Plex for an artist directory and expand all their tracks.

        Within a sync run (engine search cache active) the expansion is
        fetched once per artist/genre and reused for every subsequent
        track by that artist — including the internal whole-catalogue
        exact-ID pass for each track's title+artist+album search. Outside
        a run the call goes straight through.
        """
        from src.app.core.search_cache import cached_search, search_cache_key

        query = _normalize_search_query(artist)
        key = search_cache_key("Plex", "artist_tracks_expansion", artist=query, genre=genre)
        return await cached_search(key, lambda: self._search_artist_tracks_uncached(artist, genre))

    async def _search_artist_tracks_uncached(
        self, artist: str, genre: str = ""
    ) -> list[dict[str, Any]]:
        query = _normalize_search_query(artist)
        if not query:
            return []
        artist_root = await self._get_xml(
            "/search", {"query": query, "limit": "50"}, "Plex artist search"
        )
        dirs = artist_root.findall(".//Directory")
        if not dirs:
            words = query.split()
            if len(words) > 1:
                fallback_query = words[0]
                artist_root = await self._get_xml(
                    "/search",
                    {"query": fallback_query, "limit": "50"},
                    "Plex artist search (fallback)",
                )
                dirs = artist_root.findall(".//Directory")
            if not dirs:
                return []
        return await self._expand_artists(dirs, genre)

    async def search_title_only(self, title: str) -> list[dict[str, Any]]:
        """Direct Plex track search by title only."""
        query = _normalize_search_query(title)
        if not query:
            return []
        root = await self._get_xml(
            "/hubs/search", {"query": query, "limit": "100"}, "Plex title search"
        )
        tracks = root.findall(".//Track")
        return self._parse_tracks(tracks) if tracks else []

    async def _search_by_title_artist_album(
        self,
        title: str,
        artist: str,
        album: str = "",
        genre: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search by title, artist, and optional album (Plex-specific combined search)."""
        try:
            primary_artist = _extract_primary_artist(artist)
            log_msg = f"Searching for track by artist='{primary_artist}', title='{title}'"
            if album:
                log_msg += f", album='{album}'"
            if genre:
                log_msg += f", genre='{genre}'"
            logger.debug(log_msg)

            result_tracks = await self.search_artist_tracks(primary_artist, genre)

            if result_tracks:
                logger.debug("Expanded artist '%s' to %d tracks", artist, len(result_tracks))

                # Exact-ID pass over the WHOLE artist catalogue first: a
                # Guid/ISRC-identical candidate must win even when fuzzy
                # pre-selection would pick another track, and even when
                # its album tag differs from the requested album (the
                # album-scoped branch below would otherwise return a
                # fuzzy album candidate first). _find_exact_match only
                # fires on shared whitelisted recording identifiers.
                if provider_ids or isrc:
                    exact = _find_exact_match(
                        result_tracks,
                        search_provider_ids=provider_ids,
                        search_isrc=isrc,
                    )
                    if exact is not None:
                        logger.debug(
                            "Exact-ID match: '%s' -> '%s' (item_id=%s)",
                            title,
                            exact.get("title"),
                            exact.get("item_id"),
                        )
                        return [{**exact, "score": 1.0}]

                if album:
                    norm_album = _normalize_album(album)
                    album_tracks = [
                        t
                        for t in result_tracks
                        if _normalize_album(t.get("album_name", "")) == norm_album
                    ]
                    logger.debug("Found %d tracks in album '%s'", len(album_tracks), album)
                    if album_tracks:
                        match = _best_candidate(
                            title, artist, album_tracks, duration_ms, provider_ids, isrc
                        )
                        if match:
                            logger.debug(
                                "Album match: '%s' -> '%s' in '%s'",
                                title,
                                match.get("title"),
                                album,
                            )
                            return [match]

                match = _best_candidate(
                    title, artist, result_tracks, duration_ms, provider_ids, isrc
                )
                if match:
                    logger.debug(
                        "Matched '%s' -> '%s' by %s",
                        title,
                        match.get("title"),
                        match.get("artist_name", ""),
                    )
                    return [match]

                logger.debug("No match found for '%s' by '%s'", title, artist)
                return []

            logger.debug(
                "Artist directory not found: '%s' - falling back to title-only search",
                artist,
            )
            if title:
                results = await self.search_title_only(title)
                if results:
                    norm_artist = _normalize_for_compare(artist)
                    filtered = [
                        t
                        for t in results
                        if norm_artist in _normalize_for_compare(t.get("artist_name", ""))
                        or _normalize_for_compare(t.get("artist_name", "")) in norm_artist
                    ]
                    if filtered:
                        return filtered
                    logger.debug(
                        "No results matching artist '%s' in title-only fallback",
                        artist,
                    )
                    return []
            return []
        except UpstreamUnavailableError:
            raise
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return []
            self._client._log_plex_error("search_library", e)
            raise to_upstream_error("Plex search", e) from e
        except (httpx.HTTPError, ET.ParseError) as e:
            self._client._log_plex_error("search_library", e)
            logger.error("Failed _search_by_title_artist_album: %s", e)
            raise to_upstream_error("Plex search", e) from e

    async def _search_by_genre(self, genre: str) -> list[dict[str, Any]]:
        """Search for artists by genre."""
        try:
            root = await self._get_xml(
                "/library/all", {"type": "8", "genre": genre}, "Plex genre search"
            )
            dirs = root.findall(".//Directory")
            results = []
            for d in dirs:
                results.append(
                    {
                        "item_id": d.get("ratingKey"),
                        "title": f"[Artist] {d.get('title', '')}",
                        "artist_name": d.get("title", ""),
                        "album_name": "",
                        "duration_ms": 0,
                        "track_number": None,
                        "genre": genre,
                        "guids": parse_track_guids(d),
                    }
                )
                logger.debug("Found %d artists matching genre '%s'", len(results), genre)
            return results
        except UpstreamUnavailableError:
            raise
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return []
            self._client._log_plex_error("search_by_genre", e)
            raise to_upstream_error("Plex genre search", e) from e
        except (httpx.HTTPError, ET.ParseError) as e:
            self._client._log_plex_error("search_by_genre", e)
            logger.error("Failed _search_by_genre: %s", e)
            raise to_upstream_error("Plex genre search", e) from e

    async def search_library(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the Plex music library using the configured search strategy."""
        return await self._search_via_strategy(
            title=title,
            artist=artist,
            genre=genre,
            album=album,
            duration_ms=duration_ms,
            provider_ids=provider_ids,
            isrc=isrc,
        )

    async def _search_via_strategy(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Dispatch to the configured search strategy.

        The strategy calls back into this manager (``_do_search``,
        ``_search_by_title_artist_album``, ``search_artist_tracks``,
        ``search_title_only``, ``_search_by_genre``), which is why the manager
        is passed as the strategy's ``target``.
        """
        from src.app.core.targets.search import SearchCriteria

        criteria = SearchCriteria(
            title=title,
            artist=artist,
            genre=genre,
            album=album,
            duration_ms=duration_ms,
            provider_ids=provider_ids,
            isrc=isrc,
        )
        candidates = await self.search_strategy.search(self, criteria)
        return [candidate.to_dict() for candidate in candidates]

    def _parse_tracks(self, track_elements: list[ET.Element]) -> list[dict[str, Any]]:
        """Parses Track XML elements into dicts."""
        results = []
        for track in track_elements:
            duration_ms = int(track.get("duration", 0))
            results.append(
                {
                    "item_id": track.get("key"),
                    "title": track.get("title"),
                    "artist_name": track.get("grandparentTitle") or "",
                    "album_name": track.get("parentTitle") or "",
                    "duration_ms": duration_ms,
                    "track_number": int(track.get("index", 0)) if track.get("index") else None,
                    "guids": parse_track_guids(track),
                }
            )
        return results
