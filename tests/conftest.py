"""Shared pytest setup: dummy deployment env defaults + real-DB fixtures.

``app/settings.py`` instantiates ``Settings()`` at import time and
``DATABASE_USERNAME``/``DATABASE_PASSWORD`` have no defaults, so a bare
``pytest`` run in a clean environment would fail at collection. The
``setdefault`` calls below run before any test module is imported (pytest
loads this conftest first) and never override values already present in the
environment (CI sets real ones). They only satisfy import-time Settings
construction; tests that need a database use the fixtures below or the
PostgreSQL-gated ``AMPY3_TEST_DATABASE_URL`` pattern. PostgreSQL-gated tests
build sync/async URLs and scratch-database guards through ``tests/postgres.py``
(exact-pinned ``quoin-devtools``): the URL must be PostgreSQL and the target
database name must contain ``_test`` unless ``AMPY3_TEST_ALLOW_DESTRUCTIVE=1``
explicitly acknowledges destruction. Never point the tests at a live database.

Fixtures hoisted from the modules that used to define them locally:

* ``session`` — async in-memory SQLite session (from
  ``test_schedule_service.py``), ``expire_on_commit=False``.
* ``session_factory`` — FK-enforcing async factory (from
  ``test_session_revocation.py``); also points ``auth.tokens`` at it so the
  production session functions run against the test engine.
* ``sync_db_factory`` — sync SQLite factory (``StaticPool`` so every session
  sees the same in-memory database) for the worker code paths, which use
  synchronous sessions.
"""

import os

os.environ.setdefault("DATABASE_USERNAME", "ampy3-test")
os.environ.setdefault("DATABASE_PASSWORD", "ampy3-test-password")

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.settings import settings as _settings

# Dummy master secret on the shared settings singleton, like the dummy
# DATABASE_* env defaults above: token encryption refuses to derive a
# key from an empty secret, and the suite exercises encrypt/decrypt
# flows that assume a configured instance. Fresh Settings() instances
# still default to "" (tests for the empty-secret paths monkeypatch
# the singleton explicitly).
_settings.secret_key = "ampy3-test-secret-key-for-tests-only"


@pytest.fixture
async def session():
    """Async in-memory SQLite session (hoisted from test_schedule_service)."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


@pytest.fixture
async def session_factory(tmp_path, monkeypatch):
    """FK-enforcing async factory (hoisted from test_session_revocation).

    File-backed so connections cannot each see a private in-memory database.
    ``PRAGMA foreign_keys=ON`` is applied per connection, and
    ``auth.tokens.AsyncSessionLocal`` is pointed at the factory so
    ``create_session``/``verify_session``/``destroy_session``/
    ``purge_expired_sessions`` run against this engine.
    """
    from app.auth import tokens

    url = f"sqlite+aiosqlite:///{(tmp_path / 'sessions.db').as_posix()}"
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=True)
    monkeypatch.setattr(tokens, "AsyncSessionLocal", factory)
    yield factory
    await engine.dispose()


@pytest.fixture
def sync_db_factory():
    """Sync in-memory SQLite factory for worker (sync-session) code paths."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()
