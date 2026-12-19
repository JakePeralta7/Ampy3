"""Fixed-window Valkey rate limiting for abuse-sensitive endpoints.

Reuses the atomic ``RATE_LIMIT_SCRIPT`` pattern from the Plex PIN flow
(INCR + EXPIRE in one Lua call, so a counter can never lose its TTL).

``check_rate_limit`` raises ``429`` when the bucket is exhausted. When
Valkey is unreachable the behaviour depends on ``fail_closed``:

- ``fail_closed=True`` (pre-auth surfaces such as the setup bootstrap-token
  check, where the limiter is part of the brute-force defence): ``503``.
- ``fail_closed=False`` (already-authenticated endpoints such as sync
  trigger and the connection-test endpoints, where the caller has passed
  session + CSRF and the limiter is purely abuse throttling for the
  single owner): log and allow, so a Valkey blip does not take down
  authenticated actions that do not themselves need Valkey to be safe.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request

from src.app.core.errors import RateLimitedError, ServiceUnavailableError
from src.app.core.trusted_proxies import resolve_client_ip
from src.app.services.valkey import RATE_LIMIT_SCRIPT, ValkeyService
from src.app.settings_context import current_settings

logger = logging.getLogger(__name__)


def request_client_ip(request: Request) -> str:
    """Client IP for rate limiting, via the trusted-proxy right-walk."""
    peer_ip = request.client.host if getattr(request, "client", None) else None
    headers = getattr(request, "headers", {}) or {}
    try:
        forwarded_for = headers.get("x-forwarded-for")
    except AttributeError:
        forwarded_for = None
    current = current_settings()
    resolved = resolve_client_ip(
        peer_ip,
        forwarded_for,
        behind_proxy=current.behind_proxy,
        trusted_proxies=current.trusted_proxies,
    )
    return resolved or "unknown"


async def check_rate_limit(
    key: str,
    *,
    window_seconds: int,
    max_attempts: int,
    fail_closed: bool = True,
) -> None:
    """Increment *key*'s fixed-window counter; raise 429/503 as decided.

    Raises:
        RateLimitedError: when ``max_attempts`` is exceeded.
        ServiceUnavailableError: when the limiter is unavailable and
            ``fail_closed`` is set. (Domain errors, per the layering
            rule: services never raise HTTPException; the API's error
            handlers map these to 429/503.)
    """
    try:
        client: Any = ValkeyService.get_instance()
        count = int(await client.eval(RATE_LIMIT_SCRIPT, 1, key, window_seconds))
    except Exception as exc:  # noqa: BLE001 - mapped to 503 or swallowed below
        logger.warning("Rate limit check failed for %s: %s", key, exc)
        if fail_closed:
            raise ServiceUnavailableError("Rate limiter unavailable. Try again shortly.") from exc
        return
    if count > max_attempts:
        logger.warning("Rate limit exceeded for %s: %s attempts", key, count)
        raise RateLimitedError("Too many requests. Try again shortly.")
