"""UTC normalization helper and its token/session callers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.core.errors import ValidationFailedError
from app.core.time import ensure_utc


def test_ensure_utc_treats_naive_values_as_utc():
    value = datetime(2026, 1, 2, 3, 4, 5)
    assert ensure_utc(value) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def test_ensure_utc_converts_aware_non_utc_values_to_utc():
    plus_five_thirty = timezone(timedelta(hours=5, minutes=30))
    value = datetime(2026, 1, 2, 12, 0, tzinfo=plus_five_thirty)
    result = ensure_utc(value)
    assert result == datetime(2026, 1, 2, 6, 30, tzinfo=UTC)
    assert result.tzinfo is UTC


def test_ensure_utc_keeps_utc_values_and_none():
    value = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert ensure_utc(value) == value
    assert ensure_utc(None) is None


def test_token_auth_is_live_normalizes_aware_non_utc_expiry():
    from app.auth.api_tokens import is_live

    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    plus_five_thirty = timezone(timedelta(hours=5, minutes=30))
    future = SimpleNamespace(
        revoked_at=None, expires_at=datetime(2026, 1, 1, 18, 0, tzinfo=plus_five_thirty)
    )
    expired = SimpleNamespace(
        revoked_at=None, expires_at=datetime(2026, 1, 1, 17, 0, tzinfo=plus_five_thirty)
    )

    assert is_live(future, now=now) is True
    assert is_live(expired, now=now) is False


def test_token_service_normalize_expiry_returns_utc():
    from app.services.api_tokens import normalize_expiry

    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    plus_five_thirty = timezone(timedelta(hours=5, minutes=30))
    requested = datetime(2026, 1, 10, 17, 30, tzinfo=plus_five_thirty)
    expiry = normalize_expiry(requested, now=now)

    assert expiry == datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    assert expiry.tzinfo is UTC
    with pytest.raises(ValidationFailedError, match="timezone"):
        normalize_expiry(datetime(2026, 1, 10, 12, 0), now=now)


class _FakeResult:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row

    def first(self):
        return None


class _FakeSession:
    def __init__(self, row):
        self._row = row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def execute(self, _statement):
        return _FakeResult(self._row)

    async def commit(self):
        return None


async def test_verify_session_compares_aware_non_utc_expiry_as_utc(monkeypatch):
    from app.auth import tokens
    from app.services.crypto import encrypt_token

    plus_five_thirty = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(UTC)
    row = SimpleNamespace(
        id="sess-aware",
        plex_user_id="user-1",
        username="alice",
        email=None,
        thumb=None,
        plex_token=encrypt_token("plex-token"),
        expires_at=(now + timedelta(hours=1)).astimezone(plus_five_thirty),
    )
    monkeypatch.setattr(tokens, "AsyncSessionLocal", lambda: _FakeSession(row))
    monkeypatch.setattr(tokens, "verify_session_id", lambda _cookie, _secret: "sess-aware")

    assert await tokens.verify_session("sess-aware.sig", b"secret") is not None

    expired_row = SimpleNamespace(
        **{
            **row.__dict__,
            "expires_at": (now - timedelta(hours=1)).astimezone(plus_five_thirty),
        }
    )
    monkeypatch.setattr(tokens, "AsyncSessionLocal", lambda: _FakeSession(expired_row))

    # The expired row has no schedules, so verification deletes it and returns None.
    assert await tokens.verify_session("sess-aware.sig", b"secret") is None
