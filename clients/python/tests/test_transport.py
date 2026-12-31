"""Base-URL normalization, timeouts, request reprs and httpx transport policy."""

from __future__ import annotations

import inspect

import httpx
import pytest

from ampy3_client.errors import ConfigurationError
from ampy3_client.transport import (
    HttpxAsyncTransport,
    HttpxSyncTransport,
    PreparedRequest,
    RawResponse,
    Timeout,
    normalize_base_url,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://ampy3.example.test", "https://ampy3.example.test"),
        ("https://ampy3.example.test/", "https://ampy3.example.test"),
        ("https://ampy3.example.test/ampy3/", "https://ampy3.example.test/ampy3"),
        ("https://ampy3.example.test:8443", "https://ampy3.example.test:8443"),
    ],
)
def test_base_url_is_the_origin_without_a_forced_api_path(raw, expected) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "https://ampy3.example.test/api/v1",
        "https://ampy3.example.test/api",
        "https://ampy3.example.test/api/auth/me",
        "https://user:pass@ampy3.example.test",
        "https://ampy3.example.test?x=1",
        "https://ampy3.example.test#fragment",
        "ftp://ampy3.example.test",
        "not-a-url",
        " https://ampy3.example.test",
    ],
)
def test_invalid_base_urls_are_rejected(raw) -> None:
    with pytest.raises(ConfigurationError):
        normalize_base_url(raw)


def test_plain_http_requires_the_explicit_opt_in() -> None:
    with pytest.raises(ConfigurationError):
        normalize_base_url("http://127.0.0.1:8000")
    assert (
        normalize_base_url("http://127.0.0.1:8000", allow_insecure_http=True)
        == "http://127.0.0.1:8000"
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"connect": 0},
        {"read": -1},
        {"write": float("inf")},
        {"pool": 121},
        {"connect": True},
        {"read": "30"},
    ],
)
def test_timeouts_are_finite_positive_and_bounded(kwargs) -> None:
    with pytest.raises(ConfigurationError):
        Timeout(**kwargs)


def test_timeout_converts_to_httpx() -> None:
    timeout = Timeout(connect=1, read=2, write=3, pool=4).as_httpx()
    assert timeout.connect == 1
    assert timeout.read == 2
    assert timeout.write == 3
    assert timeout.pool == 4


def test_prepared_request_repr_redacts_credentials_and_omits_the_body() -> None:
    request = PreparedRequest(
        method="POST",
        url="https://ampy3.example.test/api/v1/syncs/",
        headers={
            "Authorization": "Bearer super-secret-token",
            "Cookie": "ampy3_session=secret",
            "Accept": "application/json",
        },
        content=b'{"playlist_url": "https://example.test/playlist"}',
        timeout=Timeout(),
    )
    rendered = repr(request)
    assert "super-secret-token" not in rendered
    assert "ampy3_session=secret" not in rendered
    assert "playlist_url" not in rendered
    assert "[REDACTED]" in rendered


def test_httpx_transports_expose_no_tls_or_redirect_switch() -> None:
    for transport in (HttpxSyncTransport, HttpxAsyncTransport):
        parameters = inspect.signature(transport).parameters
        assert "verify" not in parameters
        assert "follow_redirects" not in parameters


def _prepared() -> PreparedRequest:
    return PreparedRequest(
        method="GET",
        url="https://ampy3.example.test/api/v1/system/version",
        headers={"Accept": "application/json"},
        content=None,
        timeout=Timeout(),
    )


def test_sync_transport_does_not_follow_redirects(monkeypatch) -> None:
    transport = HttpxSyncTransport()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"location": "https://elsewhere.test/"})

    monkeypatch.setattr(transport, "_client", httpx.Client(transport=httpx.MockTransport(handler)))
    try:
        response = transport.send(_prepared())
    finally:
        transport.close()
    assert response.status_code == 302
    assert len(calls) == 1


async def test_async_transport_does_not_follow_redirects(monkeypatch) -> None:
    transport = HttpxAsyncTransport()
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"location": "https://elsewhere.test/"})

    monkeypatch.setattr(
        transport, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        response = await transport.send(_prepared())
    finally:
        await transport.aclose()
    assert response.status_code == 302
    assert len(calls) == 1


def test_transport_surfaces_the_request_id_header(monkeypatch) -> None:
    transport = HttpxSyncTransport()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"x-request-id": "rid-42"}, json={"ok": True})

    monkeypatch.setattr(transport, "_client", httpx.Client(transport=httpx.MockTransport(handler)))
    try:
        response = transport.send(_prepared())
    finally:
        transport.close()
    assert response.request_id == "rid-42"
    assert response.status_code == 200


def test_httpx_transports_disable_trust_env() -> None:
    sync_transport = HttpxSyncTransport()
    try:
        assert sync_transport._client.trust_env is False
    finally:
        sync_transport.close()


async def test_httpx_async_transport_disables_trust_env() -> None:
    transport = HttpxAsyncTransport()
    try:
        assert transport._client.trust_env is False
    finally:
        await transport.aclose()


def test_httpx_sync_transport_does_not_persist_cookies(monkeypatch) -> None:
    seen_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie"))
        if len(seen_cookies) == 1:
            return httpx.Response(
                200,
                headers={"set-cookie": "session=secret; Path=/"},
                json={"ok": True},
            )
        return httpx.Response(200, json={"ok": True})

    transport = HttpxSyncTransport(httpx_transport=httpx.MockTransport(handler))
    try:
        transport.send(_prepared())
        transport.send(_prepared())
    finally:
        transport.close()
    assert seen_cookies == [None, None]


async def test_httpx_async_transport_does_not_persist_cookies() -> None:
    seen_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie"))
        if len(seen_cookies) == 1:
            return httpx.Response(
                200,
                headers={"set-cookie": "session=secret; Path=/"},
                json={"ok": True},
            )
        return httpx.Response(200, json={"ok": True})

    transport = HttpxAsyncTransport(httpx_async_transport=httpx.MockTransport(handler))
    try:
        await transport.send(_prepared())
        await transport.send(_prepared())
    finally:
        await transport.aclose()
    assert seen_cookies == [None, None]


def test_httpx_sync_transport_enforces_max_response_bytes() -> None:
    from quoin_client.errors import ResponseTooLargeError

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 64)

    transport = HttpxSyncTransport(
        max_response_bytes=16, httpx_transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(ResponseTooLargeError):
            transport.send(_prepared())
    finally:
        transport.close()


async def test_httpx_async_transport_enforces_max_response_bytes() -> None:
    from quoin_client.errors import ResponseTooLargeError

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 64)

    transport = HttpxAsyncTransport(
        max_response_bytes=16, httpx_async_transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(ResponseTooLargeError):
            await transport.send(_prepared())
    finally:
        await transport.aclose()


def test_httpx_transport_constructor_maps_quoin_config_errors() -> None:
    with pytest.raises(ConfigurationError):
        HttpxSyncTransport(max_response_bytes=0)
    with pytest.raises(ConfigurationError):
        HttpxAsyncTransport(max_response_bytes=0)


def test_raw_response_defaults_preserved() -> None:
    response = RawResponse(status_code=204)
    assert response.headers == {}
    assert response.content == b""
    assert response.request_id is None


def test_exported_transport_types_are_ampy3_owned() -> None:
    from quoin_client.transport import AsyncTransport as QuoinAsyncTransport
    from quoin_client.transport import PreparedRequest as QuoinPreparedRequest
    from quoin_client.transport import RawResponse as QuoinRawResponse
    from quoin_client.transport import SyncTransport as QuoinSyncTransport

    from ampy3_client.transport import AsyncTransport, SyncTransport

    assert PreparedRequest is not QuoinPreparedRequest
    assert RawResponse is not QuoinRawResponse
    assert SyncTransport is not QuoinSyncTransport
    assert AsyncTransport is not QuoinAsyncTransport


def test_prepared_request_repr_redacts_x_csrf_token() -> None:
    request = PreparedRequest(
        method="GET",
        url="https://ampy3.example.test/api/v1/system/version",
        headers={"X-CSRF-Token": "csrf-secret", "Accept": "application/json"},
        content=None,
        timeout=Timeout(),
    )
    rendered = repr(request)
    assert "csrf-secret" not in rendered
    assert "[REDACTED]" in rendered


def test_timeout_and_httpx_transport_class_identity() -> None:
    from quoin_client.transport import HttpxAsyncTransport as QuoinHttpxAsyncTransport
    from quoin_client.transport import HttpxSyncTransport as QuoinHttpxSyncTransport
    from quoin_client.transport import Timeout as QuoinTimeout

    from ampy3_client.transport import DEFAULT_TIMEOUT

    timeout = Timeout()
    assert type(timeout) is Timeout
    assert type(timeout) is not QuoinTimeout
    assert isinstance(timeout, QuoinTimeout)
    assert type(DEFAULT_TIMEOUT) is Timeout
    assert issubclass(HttpxSyncTransport, QuoinHttpxSyncTransport)
    assert issubclass(HttpxAsyncTransport, QuoinHttpxAsyncTransport)
