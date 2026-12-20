"""The sync and async executors must behave identically."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from ampy3_client.errors import PermissionDeniedError
from ampy3_client.executor import AsyncExecutor, SyncExecutor
from ampy3_client.operations import default_registry
from ampy3_client.testing import AsyncFakeTransport, FakeTransport, make_problem, make_response

VERSION_BODY = {
    "version": "0.1.35",
    "repository_url": "https://github.com/JakePeralta7/Ampy3",
}


def _sync(transport: FakeTransport, sleep) -> SyncExecutor:
    return SyncExecutor(
        transport,
        registry=default_registry(),
        base_url="https://ampy3.example.test",
        token=SecretStr("amp_fake"),
        sleep=sleep,
        clock=lambda: 0.0,
    )


def _async(transport: AsyncFakeTransport, sleeps: list[float]) -> AsyncExecutor:
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return AsyncExecutor(
        transport,
        registry=default_registry(),
        base_url="https://ampy3.example.test",
        token=SecretStr("amp_fake"),
        sleep=sleep,
        clock=lambda: 0.0,
    )


async def test_success_parity() -> None:
    sync_sleeps: list[float] = []
    sync_result = _sync(
        FakeTransport([make_response(200, VERSION_BODY)]), sync_sleeps.append
    ).execute("system.version")
    async_sleeps: list[float] = []
    async_result = await _async(
        AsyncFakeTransport([make_response(200, VERSION_BODY)]), async_sleeps
    ).execute("system.version")
    assert sync_result.status == async_result.status
    assert sync_result.data == async_result.data
    assert sync_result.attempts == async_result.attempts
    assert sync_sleeps == async_sleeps == []


async def test_error_parity() -> None:
    problem = make_problem(403, code="insufficient_scope", detail="write scope required")
    with pytest.raises(PermissionDeniedError) as sync_error:
        _sync(FakeTransport([problem]), lambda seconds: None).execute("system.version")
    with pytest.raises(PermissionDeniedError) as async_error:
        await _async(AsyncFakeTransport([problem]), []).execute("system.version")
    assert sync_error.value.code == async_error.value.code
    assert sync_error.value.detail == async_error.value.detail
    assert sync_error.value.errors == async_error.value.errors


async def test_retry_parity() -> None:
    problem = make_problem(503, code="service_unavailable", detail="later")
    sync_sleeps: list[float] = []
    sync_result = _sync(
        FakeTransport([problem, make_response(200, VERSION_BODY)]), sync_sleeps.append
    ).execute("system.version")
    async_sleeps: list[float] = []
    async_result = await _async(
        AsyncFakeTransport([problem, make_response(200, VERSION_BODY)]), async_sleeps
    ).execute("system.version")
    assert sync_result.attempts == async_result.attempts == 2
    assert len(sync_sleeps) == len(async_sleeps) == 1
