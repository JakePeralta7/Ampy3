"""Hardened httpx transport for Lidarr: origin pinning, SSRF guard and DNS pin.

pyarr's own session defaults follow redirects and do no destination policy, so
Ampy3 injects an ``httpx.AsyncClient`` backed by this transport with redirects
disabled and TLS verification always on. Every request is checked against the
configured base origin, its hostname resolved through the shared network policy
and pinned to a validated address (``sni_hostname``/Host header preserved) so a
malicious resolver cannot swap in a private address between validation and
connect (DNS rebinding).
"""

from __future__ import annotations

import asyncio
import ssl

import httpx

from app.core.integrations.network import (
    HostResolutionError,
    NetworkGuardError,
    NormalizedServiceUrl,
    Resolver,
    resolve_host_addresses,
)
from app.core.tls import tls_verify


class RedirectBlockedError(ValueError):
    """The peer answered with a 3xx redirect, which is never followed."""


def _resolve_verify(
    verify: bool | ssl.SSLContext | None, *, default: bool | ssl.SSLContext
) -> bool | ssl.SSLContext:
    """Resolve the httpx verify argument while refusing to disable TLS checks."""
    if verify is None:
        return default
    if verify is True or isinstance(verify, ssl.SSLContext):
        return verify
    raise ValueError("TLS verification cannot be disabled")


class GuardedAsyncTransport(httpx.AsyncBaseTransport):
    """Validate, resolve-pin and forward requests to the Lidarr origin."""

    def __init__(
        self,
        base_url: NormalizedServiceUrl,
        *,
        allow_private_network: bool = False,
        resolver: Resolver | None = None,
        inner: httpx.AsyncBaseTransport | None = None,
        verify: bool | ssl.SSLContext | None = None,
    ) -> None:
        self._base = base_url
        self._allow_private_network = allow_private_network
        self._resolver = resolver
        resolved_verify = _resolve_verify(verify, default=True)
        self._inner: httpx.AsyncBaseTransport = (
            inner
            if inner is not None
            else httpx.AsyncHTTPTransport(retries=0, verify=resolved_verify)
        )

    @property
    def inner(self) -> httpx.AsyncBaseTransport:
        return self._inner

    async def _validate_url(self, url: httpx.URL) -> None:
        if url.username or url.password:
            raise NetworkGuardError("Lidarr request URL must not contain userinfo")
        scheme = url.scheme
        if scheme not in ("http", "https"):
            raise NetworkGuardError(f"Lidarr request URL must be http(s), got {scheme!r}")
        port = url.port or (443 if scheme == "https" else 80)
        host = (url.host or "").lower()
        if scheme != self._base.scheme or host != self._base.host or port != self._base.port:
            raise NetworkGuardError("Lidarr request URL leaves the configured origin")
        path = url.path or "/"
        prefix = self._base.path_prefix
        if prefix and path != prefix and not path.startswith(prefix + "/"):
            raise NetworkGuardError("Lidarr request URL leaves the configured base path")

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await self._validate_url(request.url)
        host = (request.url.host or "").lower()
        try:
            addresses = await asyncio.to_thread(
                resolve_host_addresses,
                host,
                allow_private_network=self._allow_private_network,
                resolver=self._resolver,
            )
        except NetworkGuardError, HostResolutionError:
            raise
        pinned_host = addresses[0]
        if pinned_host != host:
            pinned_url = request.url.copy_with(host=pinned_host)
            request = httpx.Request(
                method=request.method,
                url=pinned_url,
                headers=request.headers,
                stream=request.stream,
                extensions={
                    **request.extensions,
                    "sni_hostname": self._base.host,
                },
            )
            request.headers["host"] = self._base.host_header
        else:
            request.extensions["sni_hostname"] = self._base.host
        response = await self._inner.handle_async_request(request)
        if 300 <= response.status_code < 400:
            await response.aclose()
            raise RedirectBlockedError(
                "Lidarr answered with a redirect "
                f"(HTTP {response.status_code}); redirects are not allowed"
            )
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def build_session(
    base_url: NormalizedServiceUrl,
    *,
    allow_private_network: bool = False,
    resolver: Resolver | None = None,
    inner: httpx.AsyncBaseTransport | None = None,
    verify: bool | ssl.SSLContext | None = None,
) -> httpx.AsyncClient:
    """Build the hardened async session injected into ``AsyncLidarr``."""
    resolved_verify = _resolve_verify(verify, default=tls_verify())
    transport = GuardedAsyncTransport(
        base_url,
        allow_private_network=allow_private_network,
        resolver=resolver,
        inner=inner,
        verify=resolved_verify,
    )
    return httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0),
        follow_redirects=False,
        verify=resolved_verify,
        trust_env=False,
    )
