"""Client facades: configuration, secret hygiene, sync/async execution."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from ampy3_client import Ampy3Client, AsyncAmpy3Client
from ampy3_client.errors import ConfigurationError, NotFoundError
from ampy3_client.models import VersionResponse
from ampy3_client.testing import AsyncFakeTransport, FakeTransport, make_problem, make_response

VERSION_BODY = {
    "version": "0.1.35",
    "repository_url": "https://github.com/JakePeralta7/Ampy3",
}
TOKEN = "amp_client-test-token"


def test_client_normalizes_the_origin_and_never_reveals_the_token() -> None:
    client = Ampy3Client("https://ampy3.example.test/", SecretStr(TOKEN), transport=FakeTransport())
    try:
        assert client.base_url == "https://ampy3.example.test"
        assert client.token_configured
        assert TOKEN not in repr(client)
        assert "SecretStr('**********')" in repr(client)
    finally:
        client.close()


def test_token_must_be_a_secret_str() -> None:
    with pytest.raises(ConfigurationError):
        Ampy3Client("https://ampy3.example.test", "plain-token", transport=FakeTransport())


@pytest.mark.parametrize("token", ["", "   ", "\t\n"])
def test_an_empty_token_is_rejected(token: str) -> None:
    with pytest.raises(ConfigurationError, match="must not be empty"):
        Ampy3Client("https://ampy3.example.test", SecretStr(token), transport=FakeTransport())


def test_plain_http_needs_the_explicit_opt_in() -> None:
    with pytest.raises(ConfigurationError):
        Ampy3Client("http://127.0.0.1:8000", SecretStr(TOKEN), transport=FakeTransport())
    client = Ampy3Client(
        "http://127.0.0.1:8000",
        SecretStr(TOKEN),
        transport=FakeTransport(),
        allow_insecure_http=True,
    )
    client.close()


def test_an_invalid_registry_is_rejected() -> None:
    from dataclasses import replace

    from ampy3_client.operations import default_registry
    from ampy3_client.registry import OperationRegistry, Scope

    invalid = OperationRegistry(
        [replace(default_registry().get("system.version"), required_scope=Scope.WRITE)]
    )
    with pytest.raises(ConfigurationError):
        Ampy3Client(
            "https://ampy3.example.test",
            SecretStr(TOKEN),
            registry=invalid,
            transport=FakeTransport(),
        )


def test_sync_client_executes_typed_resources_and_the_escape_hatch() -> None:
    transport = FakeTransport([make_response(200, VERSION_BODY), make_response(200, VERSION_BODY)])
    with Ampy3Client("https://ampy3.example.test", SecretStr(TOKEN), transport=transport) as client:
        first = client.system.version()
        second = client.execute("system.version")
    assert isinstance(first.data, VersionResponse)
    assert isinstance(second.data, VersionResponse)
    assert transport.closed
    assert len(transport.requests) == 2


def test_sync_client_surfaces_typed_errors() -> None:
    transport = FakeTransport([make_problem(404, code="not_found", detail="missing")])
    with Ampy3Client("https://ampy3.example.test", SecretStr(TOKEN), transport=transport) as client:
        with pytest.raises(NotFoundError):
            client.schedules.get(1)


async def test_async_client_executes_typed_resources_and_the_escape_hatch() -> None:
    transport = AsyncFakeTransport(
        [make_response(200, VERSION_BODY), make_response(200, VERSION_BODY)]
    )
    async with AsyncAmpy3Client(
        "https://ampy3.example.test", SecretStr(TOKEN), transport=transport
    ) as client:
        first = await client.system.version()
        second = await client.execute("system.version")
    assert isinstance(first.data, VersionResponse)
    assert isinstance(second.data, VersionResponse)
    assert transport.closed


async def test_async_client_surfaces_typed_errors() -> None:
    transport = AsyncFakeTransport([make_problem(404, code="not_found", detail="missing")])
    async with AsyncAmpy3Client(
        "https://ampy3.example.test", SecretStr(TOKEN), transport=transport
    ) as client:
        with pytest.raises(NotFoundError):
            await client.schedules.get(1)


def test_httpx_transport_is_the_default() -> None:
    # Construction must not open a connection; closing the pooled client is enough.
    from ampy3_client.transport import HttpxSyncTransport

    client = Ampy3Client("https://ampy3.example.test", SecretStr(TOKEN))
    try:
        assert isinstance(client._transport, HttpxSyncTransport)
    finally:
        client.close()


def test_paginated_operations_declare_their_envelope_fields() -> None:
    from ampy3_client.operations import default_registry

    registry = default_registry()
    audit = registry.get("audit.logs")
    history = registry.get("syncs.history")
    tracks = registry.get("syncs.tracks")
    assert (audit.items_field, audit.total_field) == ("logs", "total")
    assert (tracks.items_field, tracks.total_field) == ("tracks", "total_count")
    assert audit.page_size_cap == 500
    assert history.page_size_cap == 1000
    assert tracks.page_size_cap == 5000


def _paged_registry():
    from ampy3_client.registry import Operation, OperationRegistry, PaginationKind, Scope

    return OperationRegistry(
        [
            Operation(
                id="test.list",
                method="GET",
                path="/api/v1/test",
                resource="test",
                required_scope=Scope.READ,
                request_model=None,
                response_model=None,
                pagination=PaginationKind.LIMIT_OFFSET,
                items_field="entries",
                total_field="total",
            )
        ]
    )


def test_iter_all_uses_the_operation_metadata() -> None:
    transport = FakeTransport(
        [
            make_response(200, {"entries": [1, 2, 3], "total": 3}),
            make_response(200, {"entries": [3], "total": 3}),
        ]
    )
    with Ampy3Client(
        "https://ampy3.example.test",
        SecretStr(TOKEN),
        registry=_paged_registry(),
        transport=transport,
    ) as client:
        assert list(client.iter_all("test.list", page_size=2, max_rows=10)) == [1, 2, 3]
    assert "offset=0" in transport.requests[0].url
    assert "limit=3" in transport.requests[0].url
    assert "offset=2" in transport.requests[1].url


def test_iter_all_rejects_non_paginated_or_unknown_operations() -> None:
    client = Ampy3Client("https://ampy3.example.test", SecretStr(TOKEN), transport=FakeTransport())
    try:
        with pytest.raises(ConfigurationError):
            client.iter_all("system.version")
        with pytest.raises(ConfigurationError):
            client.iter_all("nope.nope")
    finally:
        client.close()


async def test_async_iter_all_uses_the_operation_metadata() -> None:
    transport = AsyncFakeTransport(
        [
            make_response(200, {"entries": [1, 2, 3], "total": 3}),
            make_response(200, {"entries": [3], "total": 3}),
        ]
    )
    async with AsyncAmpy3Client(
        "https://ampy3.example.test",
        SecretStr(TOKEN),
        registry=_paged_registry(),
        transport=transport,
    ) as client:
        items = [item async for item in client.aiter_all("test.list", page_size=2, max_rows=10)]
    assert items == [1, 2, 3]
