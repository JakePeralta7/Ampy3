"""Transport protocols, httpx implementations and base-URL handling.

The generic transport primitives come from ``quoin-client`` (redirects off,
TLS verification on, ``trust_env`` off, cookies never replayed, bounded reads).
Ampy3 keeps its own base-URL normalization and public API surface.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx
from quoin_client.errors import ConfigurationError as _QuoinConfigurationError
from quoin_client.transport import (
    DEFAULT_MAX_RESPONSE_BYTES,
    MAX_TIMEOUT_SECONDS,
)
from quoin_client.transport import HttpxAsyncTransport as _QuoinHttpxAsyncTransport
from quoin_client.transport import HttpxSyncTransport as _QuoinHttpxSyncTransport
from quoin_client.transport import Timeout as _QuoinTimeout

from .errors import ConfigurationError

__all__ = [
    "DEFAULT_TIMEOUT",
    "MAX_TIMEOUT_SECONDS",
    "AsyncTransport",
    "HttpxAsyncTransport",
    "HttpxSyncTransport",
    "PreparedRequest",
    "RawResponse",
    "SyncTransport",
    "Timeout",
    "normalize_base_url",
]

#: The /api marker only matches a real path segment.
_API_PATH_RE = re.compile(r"/api(?:/|$)")
_SENSITIVE_HEADERS = frozenset(
    {"authorization", "cookie", "proxy-authorization", "set-cookie", "x-csrf-token"}
)


@dataclass(frozen=True, slots=True)
class Timeout(_QuoinTimeout):
    """Finite connect/read/write/pool timeouts, each bounded by ``MAX_TIMEOUT_SECONDS``.

    There is no "no timeout" option: every value must be a finite positive
    number no greater than :data:`MAX_TIMEOUT_SECONDS`.
    """

    connect: float = 5.0
    read: float = 30.0
    write: float = 10.0
    pool: float = 5.0

    def __post_init__(self) -> None:
        for name in ("connect", "read", "write", "pool"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigurationError(f"timeout.{name} must be a number, got {value!r}")
            if not math.isfinite(value) or value <= 0:
                raise ConfigurationError(
                    f"timeout.{name} must be a finite positive number, got {value!r}"
                )
            if value > MAX_TIMEOUT_SECONDS:
                raise ConfigurationError(
                    f"timeout.{name} must be <= {MAX_TIMEOUT_SECONDS}, got {value!r}"
                )
            object.__setattr__(self, name, float(value))

    def as_httpx(self) -> httpx.Timeout:
        """Convert to the equivalent ``httpx.Timeout``."""
        return httpx.Timeout(
            connect=self.connect,
            read=self.read,
            write=self.write,
            pool=self.pool,
        )


#: Default timeout used when a caller does not supply one.
DEFAULT_TIMEOUT = Timeout()


@dataclass(frozen=True, slots=True)
class PreparedRequest:
    """A fully rendered request, ready for a transport to send.

    The repr deliberately omits the body and redacts credential-bearing
    headers so a logged or raised request can never expose the bearer token.
    """

    method: str
    url: str
    headers: Mapping[str, str]
    content: bytes | None
    timeout: Timeout

    def __repr__(self) -> str:
        headers = {
            name: ("[REDACTED]" if name.lower() in _SENSITIVE_HEADERS else value)
            for name, value in self.headers.items()
        }
        length = 0 if self.content is None else len(self.content)
        return (
            f"PreparedRequest(method={self.method!r}, url={self.url!r}, "
            f"headers={headers!r}, content=<{length} bytes>, timeout={self.timeout!r})"
        )


@dataclass(frozen=True, slots=True)
class RawResponse:
    """An HTTP response before any Ampy3-specific interpretation."""

    status_code: int
    headers: Mapping[str, str] = field(default_factory=dict)
    content: bytes = b""
    request_id: str | None = None


class SyncTransport(Protocol):
    """Blocking transport used by the synchronous client."""

    def send(self, request: PreparedRequest) -> RawResponse: ...

    def close(self) -> None: ...


class AsyncTransport(Protocol):
    """Awaitable transport used by the asynchronous client."""

    async def send(self, request: PreparedRequest) -> RawResponse: ...

    async def aclose(self) -> None: ...


def _map_quoin_config_error(exc: _QuoinConfigurationError) -> ConfigurationError:
    return ConfigurationError(str(exc))


class HttpxSyncTransport(_QuoinHttpxSyncTransport):
    """Synchronous transport backed by ``httpx.Client``.

    Delegates to quoin-client's transport for security defaults (redirects off,
    TLS verification on, trust_env off, no cookies, bounded response reads).
    """

    def __init__(
        self,
        *,
        max_connections: int = 10,
        max_keepalive_connections: int = 5,
        keepalive_expiry: float = 30.0,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        httpx_transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            super().__init__(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive_connections,
                keepalive_expiry=keepalive_expiry,
                max_response_bytes=max_response_bytes,
                httpx_transport=httpx_transport,
            )
        except _QuoinConfigurationError as exc:
            raise _map_quoin_config_error(exc) from exc

    def send(self, request: PreparedRequest) -> RawResponse:  # type: ignore[override]
        from quoin_client.transport import PreparedRequest as _QuoinPreparedRequest

        prepared = _QuoinPreparedRequest(
            method=request.method,
            url=request.url,
            headers=request.headers,
            content=request.content,
            timeout=request.timeout,
        )
        response = super().send(prepared)
        if isinstance(response, RawResponse):
            return response
        return RawResponse(
            status_code=response.status_code,
            headers=response.headers,
            content=response.content,
            request_id=response.request_id,
        )


class HttpxAsyncTransport(_QuoinHttpxAsyncTransport):
    """Asynchronous transport backed by ``httpx.AsyncClient``.

    Delegates to quoin-client's transport for security defaults (redirects off,
    TLS verification on, trust_env off, no cookies, bounded response reads).
    """

    def __init__(
        self,
        *,
        max_connections: int = 10,
        max_keepalive_connections: int = 5,
        keepalive_expiry: float = 30.0,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        httpx_async_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        try:
            super().__init__(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive_connections,
                keepalive_expiry=keepalive_expiry,
                max_response_bytes=max_response_bytes,
                httpx_async_transport=httpx_async_transport,
            )
        except _QuoinConfigurationError as exc:
            raise _map_quoin_config_error(exc) from exc

    async def send(self, request: PreparedRequest) -> RawResponse:  # type: ignore[override]
        from quoin_client.transport import PreparedRequest as _QuoinPreparedRequest

        prepared = _QuoinPreparedRequest(
            method=request.method,
            url=request.url,
            headers=request.headers,
            content=request.content,
            timeout=request.timeout,
        )
        response = await super().send(prepared)
        if isinstance(response, RawResponse):
            return response
        return RawResponse(
            status_code=response.status_code,
            headers=response.headers,
            content=response.content,
            request_id=response.request_id,
        )


def normalize_base_url(url: str, *, allow_insecure_http: bool = False) -> str:
    """Validate and normalize an Ampy3 base URL to a server origin.

    Only absolute ``https`` URLs are accepted; ``http`` requires the explicit
    ``allow_insecure_http=True`` opt-in. Userinfo, queries and fragments are
    rejected, as is any URL that already contains an ``/api`` path: operations
    carry ``/api/v1`` or ``/api/auth`` themselves, so a base URL pointing at an
    API path would double the prefix. A deployment path prefix is preserved
    (``https://host/ampy3`` -> ``https://host/ampy3``), with no trailing slash.
    """
    if not isinstance(url, str) or not url.strip():
        raise ConfigurationError("base URL must be a non-empty absolute URL")
    if url != url.strip():
        raise ConfigurationError("base URL must not have surrounding whitespace")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ConfigurationError(f"base URL must be absolute http(s), got {url!r}")
    if parts.scheme == "http" and not allow_insecure_http:
        raise ConfigurationError("plain http base URLs require allow_insecure_http=True; use https")
    if not parts.hostname:
        raise ConfigurationError(f"base URL has no host: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ConfigurationError("base URL must not contain userinfo")
    if parts.query or parts.fragment:
        raise ConfigurationError("base URL must not contain a query or fragment")

    path = parts.path.rstrip("/")
    if _API_PATH_RE.search(path):
        raise ConfigurationError(
            "base URL must be the server origin, not an API path; "
            "ampy3-client adds /api/v1 and /api/auth itself"
        )
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))
