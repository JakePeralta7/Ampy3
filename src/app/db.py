"""Database configuration and initialization."""

import logging
import secrets
import threading
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, delete, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from starlette.requests import Request

from alembic import command
from src.app.settings_context import current_settings

logger = logging.getLogger(__name__)

# Pool budget (see docs/operations/monitoring.md for the connection math
# against Postgres ``max_connections``): the web process owns the async pool
# below plus the smaller APScheduler datastore pool; each worker process
# owns one sync pool. ``pool_timeout`` bounds how long a borrower waits for
# a free connection before failing instead of queueing unboundedly, and
# ``statement_timeout`` (server-side, per connection) bounds a single query.
_ASYNC_POOL_SIZE = 20
_ASYNC_MAX_OVERFLOW = 10
_SYNC_POOL_SIZE = 20
_SYNC_MAX_OVERFLOW = 10

# Fixed PostgreSQL session-level advisory lock key serialising schema
# bootstrap/upgrade/recovery across processes. It is the ASCII string
# "Amp3LOCK" interpreted as a signed 64-bit integer and negated. The only
# other advisory lock in Ampy3 is the per-sync stat lock in
# ``src/app/worker/phases.py`` (``hash(sync_id) & 0x7FFFFFFFFFFFFFFF``),
# which is always non-negative, so this negative key cannot collide with it.
MIGRATION_ADVISORY_LOCK_KEY = -0x416D70334C4F434B


def _statement_timeout_ms(settings_obj: Any | None = None) -> int:
    s = settings_obj or current_settings()
    return getattr(s, "db_statement_timeout_ms", 60_000) or 0


def _async_connect_args(settings_obj: Any | None = None) -> dict:
    timeout_ms = _statement_timeout_ms(settings_obj)
    if timeout_ms <= 0:
        return {}
    return {"server_settings": {"statement_timeout": str(timeout_ms)}}


def _sync_connect_args(settings_obj: Any | None = None) -> dict:
    timeout_ms = _statement_timeout_ms(settings_obj)
    if timeout_ms <= 0:
        return {}
    # psycopg v3 forwards libpq connection parameters, including ``options``
    # carrying runtime GUC assignments.
    return {"options": f"-c statement_timeout={timeout_ms}"}


def async_engine_kwargs(
    settings_obj: Any | None = None,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> dict[str, Any]:
    """Explicit pool/connect kwargs for the API async engine.

    The single owner of the async pool shape (EAB-7 engine-kwargs helper):
    every async engine that should join the API pool budget derives its
    kwargs here instead of re-listing SQLAlchemy defaults. *settings_obj*
    defaults to the process settings; tests and the app factory pass their
    own snapshot explicitly.
    """
    s = settings_obj or current_settings()
    return {
        "echo": False,
        "future": True,
        "pool_pre_ping": True,
        "pool_size": _ASYNC_POOL_SIZE if pool_size is None else pool_size,
        "max_overflow": _ASYNC_MAX_OVERFLOW if max_overflow is None else max_overflow,
        "pool_recycle": 3600,
        "pool_timeout": s.db_pool_timeout_seconds,
        "connect_args": _async_connect_args(s),
    }


def sync_engine_kwargs(settings_obj: Any | None = None) -> dict[str, Any]:
    """Explicit pool/connect kwargs for the worker sync engine."""
    s = settings_obj or current_settings()
    return {
        "echo": False,
        "pool_pre_ping": True,
        "pool_size": _SYNC_POOL_SIZE,
        "max_overflow": _SYNC_MAX_OVERFLOW,
        "pool_recycle": 3600,
        "pool_timeout": s.db_pool_timeout_seconds,
        "connect_args": _sync_connect_args(s),
    }


def _build_async_engine(settings_obj: Any | None = None):
    """Construct the async engine from explicit settings values."""
    s = settings_obj or current_settings()
    return create_async_engine(s.async_database_url, **async_engine_kwargs(s))


def _build_sync_engine(settings_obj: Any | None = None):
    """Construct the sync engine from explicit settings values."""
    s = settings_obj or current_settings()
    return create_engine(s.sync_database_url, **sync_engine_kwargs(s))


class _Lazy:
    """Resolve a builder on first use instead of at import time.

    EAB-7 requires explicit engine setup with no import-time engine
    construction. Every consumer keeps importing ``async_engine``,
    ``sync_engine``, ``AsyncSessionLocal`` or ``SessionLocal`` by value, so
    this proxy preserves those names while the real object is built on the
    first attribute access or call. ``replace`` lets the startup
    reconfiguration swap the inner object without breaking holders.
    """

    __slots__ = ("_builder", "_lock", "_value")

    def __init__(self, builder: Any) -> None:
        self._builder = builder
        self._lock = threading.RLock()
        self._value = None

    def _resolve(self) -> Any:
        # Double-checked locking: concurrent first callers (request handlers
        # entering the event loop together) must build exactly one engine.
        if self._value is None:
            with self._lock:
                if self._value is None:
                    self._value = self._builder()
        return self._value

    @property
    def resolved(self) -> bool:
        """Whether the real object already exists (no builder run)."""
        return self._value is not None

    def replace(self, value: Any) -> None:
        """Swap the inner object, e.g. when startup rebuilds the engines.

        Takes the same lock as ``_resolve``: a reconfiguration racing the
        first request waits for the build and then wins, instead of being
        overwritten by the builder (which would leak the built engine).
        """
        with self._lock:
            self._value = value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve()(*args, **kwargs)


def _async_session_factory() -> async_sessionmaker[AsyncSession]:
    # ``expire_on_commit`` deliberately stays True (Task 13 audit): callers are
    # written around it — ids are captured before commit and rows are refetched
    # after — and a global flip to False would change deleted/detached-instance
    # semantics on paths that currently rely on expiry-or-refresh. See the
    # Task 13 report for the post-commit access audit.
    return async_sessionmaker(
        async_engine._resolve(),
        class_=AsyncSession,
        expire_on_commit=True,
        future=True,
    )


def _sync_session_factory():
    return sessionmaker(
        bind=sync_engine._resolve(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=True,
    )


# Lazy process engines (used by FastAPI and Celery). They are built with the
# bootstrap defaults on first use (the env is not a live source for UI-owned
# pool settings); after startup loads config-table overrides,
# reconfigure_engines_* rebuilds both engines with the stored pool/statement
# timeouts.
async_engine = _Lazy(_build_async_engine)
sync_engine = _Lazy(_build_sync_engine)
AsyncSessionLocal = _Lazy(_async_session_factory)
SessionLocal = _Lazy(_sync_session_factory)

# The (pool_timeout, statement_timeout_ms) pair the current engines were built
# with, so startup only rebuilds when stored settings differ from the bootstrap
# defaults (keeping import-time/test behavior unchanged when nothing changed).
_ENGINE_SETTINGS: tuple[int, int] = (
    current_settings().db_pool_timeout_seconds,
    current_settings().db_statement_timeout_ms,
)


def _desired_engine_settings(settings_obj: Any | None = None) -> tuple[int, int]:
    s = settings_obj or current_settings()
    return (s.db_pool_timeout_seconds, s.db_statement_timeout_ms)


def _swap_engines_if_needed() -> tuple[object | None, object | None] | None:
    """Rebuild engines when stored pool/statement settings differ.

    The lazy proxies are swapped in place (and the session factories rebuilt)
    because many modules import ``async_engine``/``AsyncSessionLocal`` by
    value. Returns the old ``(async_engine, sync_engine)`` pair for disposal
    (each entry None when that engine was never resolved), or None when
    nothing changed.
    """
    global _ENGINE_SETTINGS

    desired = _desired_engine_settings()
    if desired == _ENGINE_SETTINGS:
        return None

    new_async = _build_async_engine()
    new_sync = _build_sync_engine()
    old_async = async_engine._value
    old_sync = sync_engine._value
    async_engine.replace(new_async)
    sync_engine.replace(new_sync)
    AsyncSessionLocal.replace(_async_session_factory())
    SessionLocal.replace(_sync_session_factory())
    _ENGINE_SETTINGS = desired
    return old_async, old_sync


async def reconfigure_engines_async() -> bool:
    """Apply stored DB pool/statement timeouts to the API engines at startup."""
    swapped = _swap_engines_if_needed()
    if swapped is None:
        return False
    old_async, old_sync = swapped
    try:
        if old_async is not None:
            await old_async.dispose()  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - best effort
        logger.warning("Failed to dispose previous async engine: %s", exc)
    try:
        if old_sync is not None:
            old_sync.dispose()  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - best effort
        logger.warning("Failed to dispose previous sync engine: %s", exc)
    logger.info(
        "Database engines rebuilt with stored pool timeout (%ss) and statement timeout (%sms)",
        current_settings().db_pool_timeout_seconds,
        current_settings().db_statement_timeout_ms,
    )
    return True


def reconfigure_engines_sync() -> bool:
    """Apply stored DB pool/statement timeouts to the worker engines at startup."""
    swapped = _swap_engines_if_needed()
    if swapped is None:
        return False
    old_async, old_sync = swapped
    try:
        if old_async is not None:
            old_async.sync_engine.dispose()  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - best effort
        logger.warning("Failed to dispose previous async engine: %s", exc)
    try:
        if old_sync is not None:
            old_sync.dispose()  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - best effort
        logger.warning("Failed to dispose previous sync engine: %s", exc)
    logger.info(
        "Database engines rebuilt with stored pool timeout (%ss) and statement timeout (%sms)",
        current_settings().db_pool_timeout_seconds,
        current_settings().db_statement_timeout_ms,
    )
    return True


# Base class for ORM models
class Base(DeclarativeBase):
    pass


def ensure_session_factory(app: Any) -> async_sessionmaker[AsyncSession]:
    """Return *app*'s async session factory, creating one lazily when absent.

    The FastAPI lifespan owns the production factory on ``app.state``.
    Transports that never run it (a bare ``TestClient`, embedded apps) still
    need a pool: the first caller builds one from ``app.state.settings`` when
    present -- so stored pool knobs apply -- otherwise reuses the module
    factory, and caches the result on ``app.state`` so every later user shares
    one pool created in the serving event loop.
    """
    factory = getattr(app.state, "session_factory", None)
    if factory is not None:
        return factory
    settings_obj = getattr(app.state, "settings", None)
    if settings_obj is not None:
        engine = _build_async_engine(settings_obj)
        app.state.engine = engine
        factory = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=True, future=True
        )
    else:
        factory = AsyncSessionLocal
    app.state.session_factory = factory
    return factory


async def get_async_session(request: Request) -> AsyncGenerator[AsyncSession]:
    """Dependency for getting async database sessions.

    Resolves the factory from the serving app (``ensure_session_factory``)
    instead of importing the module-level one, so request handlers share the
    lifespan-owned pool and tests can substitute one on ``app.state``.
    """
    async with ensure_session_factory(request.app)() as session:
        yield session


@asynccontextmanager
async def session_scope(session: AsyncSession | None = None) -> AsyncIterator[AsyncSession]:
    """Use the caller's session when injected, otherwise open one.

    Routes pass the request session; background and test callers may omit it.
    An injected session is never closed here - its owner (the FastAPI
    dependency) is responsible for that - so it stays usable after the call.
    """
    if session is not None:
        yield session
    else:
        async with AsyncSessionLocal() as owned:
            yield owned


def _alembic_config() -> Config:
    cfg = Config("alembic/alembic.ini")
    cfg.set_main_option("sqlalchemy.url", current_settings().sync_database_url)
    return cfg


# The ORM-baseline revision: restamping to it and replaying every later
# migration is the recovery path for databases stamped at revisions that no
# longer exist in ``alembic/versions/`` (stamps from removed pre-0.1.0
# revisions) and for databases that carry application tables but were never
# stamped at all.
BASELINE_REVISION = "001_orm_schema_baseline"


def _known_revisions(cfg: Config) -> set[str]:
    """Return every revision ID present in ``alembic/versions/``."""
    script = ScriptDirectory.from_config(cfg)
    return {rev.revision for rev in script.walk_revisions()}


async def _alembic_state() -> tuple[bool, list[str]]:
    """Return ``(has_version_table, stamped_revisions)`` for this database."""

    def _read(sync_conn) -> tuple[bool, list[str]]:  # noqa: ANN001
        inspector = inspect(sync_conn)
        if not inspector.has_table("alembic_version"):
            return False, []
        rows = sync_conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        return True, [row[0] for row in rows]

    async with async_engine.connect() as conn:
        return await conn.run_sync(_read)


async def _existing_app_tables() -> list[str]:
    """Return application tables (per current ORM metadata) already present."""

    def _read(sync_conn) -> list[str]:  # noqa: ANN001
        present = set(inspect(sync_conn).get_table_names())
        return sorted(name for name in Base.metadata.tables if name in present)

    async with async_engine.connect() as conn:
        return await conn.run_sync(_read)


async def _restamp_to_baseline() -> None:
    """Rewrite the ``alembic_version`` row directly to the baseline revision.

    ``command.stamp`` cannot do this: Alembic resolves the *current* heads
    before stamping and raises ``ResolutionError`` for a deleted revision,
    which is exactly the state being recovered from. Rewriting the row
    (delete + insert, so stray duplicate rows cannot survive) leaves a
    known revision for the subsequent ``upgrade`` to resolve.
    """
    async with async_engine.begin() as conn:
        await conn.execute(text("DELETE FROM alembic_version"))
        await conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
            {"rev": BASELINE_REVISION},
        )


async def _is_alembic_managed() -> bool:
    """Return whether the database has a non-empty Alembic version stamp."""
    _has_table, versions = await _alembic_state()
    return bool(versions)


@asynccontextmanager
async def _migration_advisory_lock():
    """Hold the PostgreSQL session advisory lock across migration work.

    A dedicated pooled connection owns the session-level lock for the whole
    baseline-stamp + upgrade + recovery decision, so concurrent starters are
    serialised instead of racing Alembic. The lock is released in ``finally``
    on success and failure; if the unlock itself fails the connection is
    invalidated so PostgreSQL drops the lock when the session ends.
    """
    async with async_engine.connect() as lock_conn:
        await lock_conn.execute(
            text("SELECT pg_advisory_lock(:key)"),
            {"key": MIGRATION_ADVISORY_LOCK_KEY},
        )
        # End the autobegun transaction; the session-level lock persists until
        # pg_advisory_unlock or the session ends.
        await lock_conn.commit()
        try:
            yield
        finally:
            try:
                await lock_conn.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": MIGRATION_ADVISORY_LOCK_KEY},
                )
                await lock_conn.commit()
            except Exception:
                logger.exception(
                    "Failed to release migration advisory lock %s; invalidating the "
                    "lock connection so PostgreSQL drops the lock with the session.",
                    MIGRATION_ADVISORY_LOCK_KEY,
                )
                await lock_conn.invalidate()


async def upgrade_to_head() -> None:
    """Apply pending Alembic migrations under the migration advisory lock."""
    cfg = _alembic_config()
    async with _migration_advisory_lock():
        command.upgrade(cfg, "head")


async def init_db() -> None:
    """Bootstrap fresh databases and upgrade Alembic-managed databases.

    A fresh database (no application tables, no version stamp) is created
    from the current ORM metadata and stamped at Alembic head. Once stamped,
    all later schema changes must be handled by Alembic migrations;
    ``create_all`` is never run for an existing database.

    Two drifted states are recovered loudly instead of failing obscurely:

    * a stamp naming a revision deleted from ``alembic/versions/`` — logged
      at ERROR, restamped to the ORM baseline, then upgraded to head;
    * application tables with no (or an empty) version stamp — logged at
      ERROR, stamped at the ORM baseline, then upgraded to head, so the
      migrations actually run instead of drift being masked by a head stamp.
      A schema that is already at head will fail those migrations loudly;
      stamp it at head manually after verifying it.
    """
    import src.app.models  # noqa: F401

    cfg = _alembic_config()
    async with _migration_advisory_lock():
        _has_version_table, versions = await _alembic_state()

        if versions:
            unknown = sorted(set(versions) - _known_revisions(cfg))
            if unknown:
                logger.error(
                    "Database is stamped at unknown Alembic revision(s) %s (not present in "
                    "alembic/versions/); restamping to %s and upgrading to head. Verify the "
                    "schema afterwards with `python migrate.py status`.",
                    unknown,
                    BASELINE_REVISION,
                )
                await _restamp_to_baseline()
            command.upgrade(cfg, "head")
        else:
            app_tables = await _existing_app_tables()
            if app_tables:
                logger.error(
                    "Database has application tables %s but no Alembic version stamp; "
                    "stamping baseline %s and upgrading to head instead of silently "
                    "stamping head. If this schema is already at head, stamp it at "
                    "head manually (see `python migrate.py status`).",
                    app_tables,
                    BASELINE_REVISION,
                )
                command.stamp(cfg, BASELINE_REVISION)
                command.upgrade(cfg, "head")
            else:
                async with async_engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all, checkfirst=True)
                command.stamp(cfg, "head")

    from src.app.match_rules.loader import seed_default_rules

    await seed_default_rules()


# The auth-off stub identity. Its user_sessions row is only an FK anchor for
# scheduled syncs owned by "local"; the row's session id is a random secret
# (never the literal "local") and is revoked/rotated whenever auth is on.
LOCAL_STUB_USER_ID = "local"


def _new_local_stub_id() -> str:
    return secrets.token_hex(32)


async def ensure_local_stub_session() -> None:
    """Create the auth-off stub session row if needed, with a random id.

    Called only for a configured instance with auth off (lifespan and
    settings transitions) -- never at init_db time, before the persisted
    require_auth choice has been loaded. A legacy row with the predictable
    literal id is rotated to a random one.
    """
    from src.app.models import UserSession

    async with AsyncSessionLocal() as session:
        existing = (
            await session.execute(
                select(UserSession).where(UserSession.plex_user_id == LOCAL_STUB_USER_ID)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.id == LOCAL_STUB_USER_ID:
                existing.id = _new_local_stub_id()
                await session.commit()
            return
        session.add(
            UserSession(
                id=_new_local_stub_id(),
                plex_user_id=LOCAL_STUB_USER_ID,
                username=LOCAL_STUB_USER_ID,
                plex_token="",
                expires_at=datetime(2099, 12, 31, 23, 59, 59, tzinfo=UTC),
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            # A concurrent boot created the row first; that is fine.
            await session.rollback()


async def revoke_local_stub_session() -> None:
    """Revoke the auth-off stub session (configured + auth-on transitions).

    Deletes the row outright. If existing schedules still reference it via
    FK, the delete is refused; fall back to rotating the session id to a
    fresh random value, which revokes any credential forged against the
    old id while keeping the FK anchor the schedules point at.
    """
    from src.app.models import UserSession

    async with AsyncSessionLocal() as session:
        try:
            await session.execute(
                delete(UserSession).where(UserSession.plex_user_id == LOCAL_STUB_USER_ID)
            )
            await session.commit()
            return
        except IntegrityError:
            await session.rollback()
            logger.warning(
                "Local stub session is referenced by existing schedules; "
                "rotating its session id instead of deleting the row."
            )
        existing = (
            await session.execute(
                select(UserSession).where(UserSession.plex_user_id == LOCAL_STUB_USER_ID)
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.id = _new_local_stub_id()
            await session.commit()


async def close_db() -> None:
    """Close database connections (only engines that were actually built)."""
    if async_engine.resolved:
        await async_engine.dispose()
    if sync_engine.resolved:
        sync_engine.dispose()
