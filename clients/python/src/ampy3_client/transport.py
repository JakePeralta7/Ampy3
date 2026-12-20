"""Transport protocols, httpx implementations and base-URL handling.

The transport layer knows nothing about operations or retries: it sends a
prepared request and returns a raw response. TLS verification is permanently
on and redirects are permanently off in the httpx implementations; there is
deliberately no constructor argument that can change either.

Ampy3 serves both ``/api/v1`` and ``/api/auth`` from the same origin, so the
base URL is the server origin (optionally with a deployment path prefix) and
operations carry their full path. It is never forced to ``/api/v1``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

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

#: Hard ceiling for any single timeout value, including per-operation overrides.
MAX_TIMEOUT_SECONDS = 120.0

DEFAULT_MAX_CONNECTIONS = 10
DEFAULT_MAX_KEEPALIVE_CONNECTIONS = 5
DEFAULT_KEEPALIVE_EXPIRY = 30.0

_API_PATH_RE = re.compile(r"/api(?:/|$)")
_SENSITIVE_HEADERS = frozenset(
    {"authorization", "cookie", "proxy-authorization", "set-cookie", "x-csrf-token"}
)


@dataclass(frozen=True, slots=True)
class Timeout:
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


class HttpxSyncTransport:
    """Synchronous transport backed by ``httpx.Client``.

    Connection pooling is enabled; redirects are never followed and TLS
    verification is always on.
    """

    def __init__(
        self,
        *,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        max_keepalive_connections: int = DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
        keepalive_expiry: float = DEFAULT_KEEPALIVE_EXPIRY,
    ) -> None:
        self._client = httpx.Client(
            follow_redirects=False,
            verify=True,
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive_connections,
                keepalive_expiry=keepalive_expiry,
            ),
        )

    def send(self, request: PreparedRequest) -> RawResponse:
        http_request = httpx.Request(
            method=request.method,
            url=request.url,
            headers=dict(request.headers),
            content=request.content,
        )
        http_request.extensions["timeout"] = request.timeout.as_httpx().as_dict()
        response = self._client.send(http_request, follow_redirects=False)
        return _raw_response(response)

    def close(self) -> None:
        self._client.close()


class HttpxAsyncTransport:
    """Asynchronous transport backed by ``httpx.AsyncClient``.

    Connection pooling is enabled; redirects are never followed and TLS
    verification is always on.
    """

    def __init__(
        self,
        *,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        max_keepalive_connections: int = DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
        keepalive_expiry: float = DEFAULT_KEEPALIVE_EXPIRY,
    ) -> None:
        self._client = httpx.AsyncClient(
            follow_redirects=False,
            verify=True,
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive_connections,
                keepalive_expiry=keepalive_expiry,
            ),
        )

    async def send(self, request: PreparedRequest) -> RawResponse:
        http_request = httpx.Request(
            method=request.method,
            url=request.url,
            headers=dict(request.headers),
            content=request.content,
        )
        http_request.extensions["timeout"] = request.timeout.as_httpx().as_dict()
        response = await self._client.send(http_request, follow_redirects=False)
        return _raw_response(response)

    async def aclose(self) -> None:
        await self._client.aclose()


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


def _raw_response(response: httpx.Response) -> RawResponse:
    return RawResponse(
        status_code=response.status_code,
        headers=dict(response.headers),
        content=response.content,
        request_id=response.headers.get("x-request-id"),
    )
