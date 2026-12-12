"""Shared Deezer client with Valkey caching.

Wraps the public Deezer REST API (``api.deezer.com``) behind a cached async
interface shared by the sync source and the Explore provider. No
authentication is used, so no cache entries are session-annotated.

All upstream traffic also passes through a conservative shared throttle
(``THROTTLE_RATE_PER_SECOND`` token bucket, per shared client instance) and
retries only quota/busy/429/5xx signals — see
:func:`_is_retryable_deezer_error`.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import httpx

from src.app.core.clients.base import MusicSourceClient

# NOTE: ``call_with_retry`` is imported lazily inside ``_fetch``.
# Importing ``src.app.core.targets.retry`` at module level executes the
# targets package ``__init__``, whose autoload pulls in the source
# registry — which imports this module (the Deezer source adapter) — a
# circular import. By call time every package is fully initialised.

BASE_URL = "https://api.deezer.com"
REQUEST_TIMEOUT = 15

# Conservative shared throttle: at most 5 requests/second sustained, with a
# burst allowance of 5. The bucket lives on the (singleton) shared client,
# so the sync source and Explore provider draw from the same budget.
THROTTLE_RATE_PER_SECOND = 5.0
THROTTLE_BURST = 5

# Community-sourced Deezer error codes signalling quota/busy conditions.
# Deezer's official documentation describes error types/messages but does
# not publish a normative retryability table for numeric codes; the codes
# below are the ones third-party clients report for quota/throttle-style
# failures, so they are treated as retryable hints only — unknown codes
# are never retried on code alone (message markers below also apply).
RETRYABLE_DEEZER_ERROR_CODES = frozenset({400, 429, 500, 502, 503, 504})
_RETRYABLE_MESSAGE_MARKERS = (
    "quota",
    "rate limit",
    "rate-limit",
    "too many requests",
    "too many",
    "busy",
    "temporarily unavailable",
    "try again later",
    "over capacity",
)


class DeezerAPIError(RuntimeError):
    """Raised when the Deezer API returns an error payload.

    Deezer returns HTTP 200 with a body like ``{"error": {"message": ...}}``
    for many failures, so it must be checked explicitly or the error dict
    would be cached and served as a successful result.
    """

    def __init__(self, endpoint: str, message: str, code: int | None = None) -> None:
        super().__init__(f"Deezer API error for /{endpoint}: {message}")
        self.endpoint = endpoint
        self.message = message
        self.code = code


def _is_retryable_deezer_error(exc: BaseException) -> bool:
    """Whether *exc* is a quota/busy/429/5xx signal worth bounded retries.

    Only explicit server answers qualify: an HTTP 429/5xx response, or a
    Deezer error payload whose (community-sourced) code or message signals
    quota exhaustion / a busy server. Transport failures (connect errors,
    timeouts) and ordinary 4xx/data errors are never retried here.
    """
    if isinstance(exc, DeezerAPIError):
        # Payload codes are Deezer's own numbering, not HTTP statuses
        # (e.g. 800 is the "not found" family) — only the explicit
        # community-sourced quota/busy set qualifies, never a range.
        if exc.code is not None and exc.code in RETRYABLE_DEEZER_ERROR_CODES:
            return True
        message = (exc.message or "").lower()
        return any(marker in message for marker in _RETRYABLE_MESSAGE_MARKERS)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return False


class _TokenBucket:
    """Thread-safe token bucket; ``acquire_at`` returns the wait in seconds."""

    def __init__(self, rate_per_second: float, capacity: int) -> None:
        self._rate = rate_per_second
        self._capacity = float(capacity)
        self._tokens = float(capacity)
        self._updated_at: float | None = None
        self._lock = threading.Lock()

    def acquire_at(self, now: float) -> float:
        """Consume one token if available; otherwise return seconds to wait."""
        with self._lock:
            if self._updated_at is None:
                self._updated_at = now
            elapsed = max(0.0, now - self._updated_at)
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._updated_at = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return 0.0
            return (1.0 - self._tokens) / self._rate


class DeezerClient(MusicSourceClient):
    """Cached wrapper around the public Deezer API.

    Upstream traffic goes through one pooled ``httpx.AsyncClient`` (created
    lazily for the running loop and recreated if the loop changes — the
    worker's persistent loop makes this a once-per-process client in
    production), so concurrent/sequential calls reuse connections instead
    of paying a fresh connect per request.
    """

    source_id = "deezer"

    def __init__(self) -> None:
        self._token_bucket = _TokenBucket(THROTTLE_RATE_PER_SECOND, THROTTLE_BURST)
        self._http_client: httpx.AsyncClient | None = None
        self._http_loop: asyncio.AbstractEventLoop | None = None

    def _get_http_client(self) -> httpx.AsyncClient:
        """Return the pooled async client for the running event loop."""
        loop = asyncio.get_running_loop()
        if self._http_client is None or self._http_loop is not loop:
            self._http_client = httpx.AsyncClient(
                base_url=BASE_URL,
                timeout=REQUEST_TIMEOUT,
            )
            self._http_loop = loop
        return self._http_client

    async def aclose(self) -> None:
        """Close the pooled HTTP client, if one was created."""
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None
            self._http_loop = None

    async def _athrottle(self) -> None:
        """Wait (without blocking the loop) until the bucket grants a token."""
        while True:
            wait = self._token_bucket.acquire_at(time.monotonic())
            if wait <= 0:
                return
            await asyncio.sleep(wait)

    @staticmethod
    def _raise_for_error_payload(endpoint: str, data: Any) -> None:
        """Raise :class:`DeezerAPIError` for an error payload body."""
        if not isinstance(data, dict):
            return
        error = data.get("error")
        if not (isinstance(error, dict) and error.get("message")):
            return
        raw_code = error.get("code")
        code: int | None = None
        if isinstance(raw_code, int):
            code = raw_code
        elif isinstance(raw_code, str) and raw_code.strip().lstrip("-").isdigit():
            code = int(raw_code)
        raise DeezerAPIError(endpoint, str(error["message"]), code=code)

    async def _fetch(self, endpoint: str, params: dict | None = None) -> Any:
        """One throttled Deezer GET, with quota/busy/429/5xx-only retries."""
        from src.app.core.targets.retry import call_with_retry

        async def _attempt() -> Any:
            await self._athrottle()
            resp = await self._get_http_client().get(endpoint, params=params)
            resp.raise_for_status()
            data = resp.json()
            self._raise_for_error_payload(endpoint, data)
            return data

        return await call_with_retry(_attempt, is_transient=_is_retryable_deezer_error)

    async def _get(self, endpoint: str, params: dict | None = None) -> Any:
        return await self._fetch(endpoint, params)

    async def get_playlist(self, playlist_id: str) -> dict[str, Any]:
        # Single-page read retained deliberately: the Phase-0 probe was
        # fixture-based (a synthetic payload carrying tracks.total/next),
        # which proves the fields exist but not that live responses
        # truncate. No paging loop is added until a live payload shows
        # len(tracks.data) < tracks.total. See the Task 12 report.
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
