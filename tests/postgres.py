"""Shared PostgreSQL test-database configuration and destructive-name guards.

PostgreSQL-gated tests read ``AMPY3_TEST_DATABASE_URL`` (falling back to the
legacy ``TEST_DATABASE_URL``) from the environment. The URL is normalized for
the SQLAlchemy sync/async driver and guarded by the exact-pinned
``quoin-devtools`` helpers: only PostgreSQL URLs are accepted, the target
database name must contain ``_test`` unless ``AMPY3_TEST_ALLOW_DESTRUCTIVE=1``
explicitly acknowledges destruction, and error messages never echo
credentials. Generated scratch database names are re-checked with the same
guard and quoted with the shared identifier helper before any DDL.

Never point the tests at a live deployment database.
"""

from __future__ import annotations

import os

import pytest
from quoin_devtools.pytest_helpers import require_destructive_database_url
from quoin_devtools.testing import (
    DestructiveDatabaseError,
    ensure_destructive_database_name,
    normalize_postgres_url,
    quote_identifier,
)

TEST_DATABASE_URL_ENV = "AMPY3_TEST_DATABASE_URL"
FALLBACK_TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
DESTRUCTIVE_OVERRIDE_ENV = "AMPY3_TEST_ALLOW_DESTRUCTIVE"
DATABASE_NAME_MARKER = "_test"
_ERROR_CONTEXT = "the test suite drops and recreates all application tables"
MISSING_DATABASE_MESSAGE = (
    f"{TEST_DATABASE_URL_ENV} is not set. Point it at a disposable PostgreSQL "
    f"test database whose name contains {DATABASE_NAME_MARKER!r} (for example "
    "ampy3_test) or set the URL to an explicitly disposable database and "
    f"acknowledge it with {DESTRUCTIVE_OVERRIDE_ENV}=1."
)


def _selected_env() -> tuple[str, str] | None:
    for env_var in (TEST_DATABASE_URL_ENV, FALLBACK_TEST_DATABASE_URL_ENV):
        raw = os.environ.get(env_var, "").strip()
        if raw:
            return env_var, raw
    return None


def is_configured() -> bool:
    """Whether a test database URL is present (without validating it yet)."""
    return _selected_env() is not None


def database_url(*, driver: str) -> str | None:
    """Normalized, guarded test database URL for *driver*, or None if unset."""
    selected = _selected_env()
    if selected is None:
        return None
    env_var, _raw = selected
    return require_destructive_database_url(
        env_var,
        override_env=DESTRUCTIVE_OVERRIDE_ENV,
        marker=DATABASE_NAME_MARKER,
        match="contains",
        driver=driver,
        replace_driver=True,
        missing_message=MISSING_DATABASE_MESSAGE,
        error_context=_ERROR_CONTEXT,
    )


def sync_database_url() -> str | None:
    """Guarded ``postgresql+psycopg`` test URL, or None when unset."""
    return database_url(driver="psycopg")


def async_database_url() -> str | None:
    """Guarded ``postgresql+asyncpg`` test URL, or None when unset."""
    return database_url(driver="asyncpg")


def require_sync_database_url() -> str:
    """Guarded synchronous test URL, raising UsageError when unset."""
    url = sync_database_url()
    if url is None:
        raise pytest.UsageError(MISSING_DATABASE_MESSAGE)
    return url


def require_async_database_url() -> str:
    """Guarded asynchronous test URL, raising UsageError when unset."""
    url = async_database_url()
    if url is None:
        raise pytest.UsageError(MISSING_DATABASE_MESSAGE)
    return url


def normalize_database_url(url: str, *, driver: str) -> str:
    """Normalize an already-selected PostgreSQL URL for *driver*."""
    try:
        return normalize_postgres_url(
            url,
            driver=driver,
            replace_driver=True,
            label="test database URL",
        )
    except ValueError as error:
        raise pytest.UsageError(str(error)) from error


def guard_database_name(name: str) -> None:
    """Refuse a destructive operation against a non-disposable database name."""
    try:
        ensure_destructive_database_name(
            name,
            override_env=DESTRUCTIVE_OVERRIDE_ENV,
            marker=DATABASE_NAME_MARKER,
            match="contains",
            error_context=_ERROR_CONTEXT,
        )
    except DestructiveDatabaseError as error:
        raise pytest.UsageError(str(error)) from error


__all__ = [
    "DATABASE_NAME_MARKER",
    "DESTRUCTIVE_OVERRIDE_ENV",
    "FALLBACK_TEST_DATABASE_URL_ENV",
    "MISSING_DATABASE_MESSAGE",
    "TEST_DATABASE_URL_ENV",
    "async_database_url",
    "database_url",
    "guard_database_name",
    "is_configured",
    "normalize_database_url",
    "quote_identifier",
    "require_async_database_url",
    "require_sync_database_url",
    "sync_database_url",
]
