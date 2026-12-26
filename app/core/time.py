"""UTC timestamp normalization helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import overload


@overload
def ensure_utc(value: datetime) -> datetime: ...


@overload
def ensure_utc(value: None) -> None: ...


def ensure_utc(value: datetime | None) -> datetime | None:
    """Return *value* as timezone-aware UTC, preserving the instant.

    Naive values (for example from SQLite, whose drivers drop ``tzinfo``)
    are treated as UTC; aware values are converted rather than relabeled.
    ``None`` passes through unchanged.
    """
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
