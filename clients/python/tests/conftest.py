"""Shared fixtures: a fake token, deterministic clock and sleep recorders."""

from __future__ import annotations

import json

import pytest
from pydantic import SecretStr


@pytest.fixture
def token() -> SecretStr:
    return SecretStr("amp_this-is-a-fake-test-token-not-a-credential")


@pytest.fixture
def problem() -> callable:
    def build(
        status: int = 400,
        *,
        code: str = "bad_request",
        detail: str = "Something was rejected",
        request_id: str | None = "req-test-1",
        errors: list[dict[str, str]] | None = None,
        title: str | None = "Bad Request",
    ) -> bytes:
        payload: dict[str, object] = {
            "type": "about:blank",
            "title": title,
            "status": status,
            "detail": detail,
            "code": code,
        }
        if request_id:
            payload["request_id"] = request_id
        if errors is not None:
            payload["errors"] = errors
        return json.dumps(payload).encode("utf-8")

    return build


class SleepRecorder:
    """Records requested sleep durations instead of sleeping."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def sleep_recorder() -> SleepRecorder:
    return SleepRecorder()


class FakeClock:
    """A monotonic clock that advances only when told to."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()
