"""Shared transport retry helper for sync-target HTTP clients.

One bounded policy for Plex and Jellyfin (reused later by other transports):
retry only transient failures (connection/timeout errors and HTTP
408/429/5xx), at most :data:`DEFAULT_MAX_RETRIES` retries after the first
attempt, with exponential backoff plus jitter.  A ``Retry-After`` header on
429/503 (or any transient response) takes precedence over the computed
backoff and is capped so a hostile or buggy server cannot park a worker.

Non-transient failures (auth, ordinary 4xx, parse errors) are never retried —
repeating them cannot help and only delays the real error.

Non-idempotent writes (playlist create / add-items) must NOT use the
transient-wide predicate above: a timeout may fire *after* the server
processed the request, so retrying creates a duplicate playlist/entry.
Those call sites use :func:`is_explicit_transient_http_error`, which retries
only explicit HTTP 429/5xx responses (the server answered and rejected the
request, so nothing was created).  Reads/searches and idempotent
DELETE/remove operations keep the transient-wide policy.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from src.app.core.errors import UpstreamUnavailableError

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 3
DEFAULT_BASE_DELAY = 0.5
DEFAULT_MAX_DELAY = 30.0
MAX_RETRY_AFTER = 60.0

TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


def http_status_code(exc: BaseException) -> int | None:
    """Return the HTTP status carried by *exc*, or ``None``."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def is_not_found(exc: BaseException) -> bool:
    """Whether *exc* is a genuine HTTP 404 (the only "empty" error)."""
    return http_status_code(exc) == 404


def is_transient_http_error(exc: BaseException) -> bool:
    """Generic transient classifier for target transports.

    Transport failures (connect errors, timeouts, resets) and 408/429/5xx
    responses are transient; everything else is permanent.
    """
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in TRANSIENT_STATUS_CODES or (
            exc.response.status_code >= 500
        )
    return isinstance(exc, httpx.RequestError)


def is_explicit_transient_http_error(exc: BaseException) -> bool:
    """Retry predicate for non-idempotent writes (create/add).

    True only for an explicit HTTP 429 or 5xx response — the server
    answered and rejected the request, so retrying cannot duplicate a
    playlist or entry.  Transport failures (timeout/connect/reset) are
    ambiguous (the server may already have processed the write) and are
    never retried here; 408 is likewise excluded.
    """
    status = http_status_code(exc)
    return status is not None and (status == 429 or status >= 500)


def parse_retry_after(value: str | int | float | None) -> float | None:
    """Parse a ``Retry-After`` header value into seconds (capped).

    Accepts delay-seconds and HTTP-date forms; returns ``None`` when the
    value is absent or unparseable.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return min(max(float(value), 0.0), MAX_RETRY_AFTER)
    text = str(value).strip()
    if not text:
        return None
    try:
        return min(max(float(text), 0.0), MAX_RETRY_AFTER)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except TypeError, ValueError:
        return None
    if when is None:
        return None
    import datetime as _dt

    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.UTC)
    delay = (when - _dt.datetime.now(_dt.UTC)).total_seconds()
    return min(max(delay, 0.0), MAX_RETRY_AFTER)


def retry_after_from_exc(exc: BaseException) -> float | None:
    """Extract a capped ``Retry-After`` delay from an HTTP error, if any."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("Retry-After") or headers.get("retry-after")
    except AttributeError:
        return None
    return parse_retry_after(value)


def backoff_delay(
    attempt: int,
    *,
    base_delay: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
    jitter: Callable[[], float] | None = None,
) -> float:
    """Exponential backoff for retry *attempt* (0-based) with jitter."""
    delay = min(max_delay, base_delay * (2**attempt))
    extra = jitter() if jitter is not None else random.uniform(0, 0.25 * delay + 0.05)
    return delay + extra


def to_upstream_error(operation: str, exc: BaseException) -> UpstreamUnavailableError:
    """Map a transport/HTTP failure to the domain upstream error."""
    return UpstreamUnavailableError(f"{operation} failed: {exc}")


async def call_with_retry[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    is_transient: Callable[[BaseException], bool] = is_transient_http_error,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    base_delay: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
    jitter: Callable[[], float] | None = None,
) -> T:
    """Await *operation*, retrying transient failures with bounded backoff.

    *operation* is a zero-argument async callable (so each attempt issues a
    fresh request).  ``Retry-After`` on the failing response wins over the
    computed backoff.  The last exception is re-raised unchanged once retries
    are exhausted; non-transient exceptions propagate immediately.
    """
    if sleep is None:
        sleep = asyncio.sleep
    retries = max(0, max_retries)
    attempt = 0
    while True:
        try:
            return await operation()
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt >= retries or not is_transient(exc):
                raise
            delay = retry_after_from_exc(exc)
            if delay is None:
                delay = backoff_delay(
                    attempt, base_delay=base_delay, max_delay=max_delay, jitter=jitter
                )
            logger.debug(
                "Transient failure (attempt %d/%d), retrying in %.2fs: %s",
                attempt + 1,
                retries + 1,
                delay,
                exc,
            )
            await sleep(delay)
            attempt += 1


def call_sync_with_retry[T](
    operation: Callable[[], T],
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    is_transient: Callable[[BaseException], bool] = is_transient_http_error,
    sleep: Callable[[float], None] | None = None,
    base_delay: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
    jitter: Callable[[], float] | None = None,
) -> T:
    """Synchronous twin of :func:`call_with_retry` for blocking clients."""
    if sleep is None:
        sleep = time.sleep
    retries = max(0, max_retries)
    attempt = 0
    while True:
        try:
            return operation()
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt >= retries or not is_transient(exc):
                raise
            delay = retry_after_from_exc(exc)
            if delay is None:
                delay = backoff_delay(
                    attempt, base_delay=base_delay, max_delay=max_delay, jitter=jitter
                )
            sleep(delay)
            attempt += 1
