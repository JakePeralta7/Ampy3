"""Database configuration and initialization."""

import logging
import secrets
from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime

from alembic.config import Config
from sqlalchemy import create_engine, delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from alembic import command
from src.app.settings import settings

logger = logging.getLogger(__name__)

# Create async engine for PostgreSQL (used by FastAPI)
async_engine = create_async_engine(
    settings.database_url.replace("postgresql://", "postgresql+asyncpg://", 1),
    echo=False,
    future=True,
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=10,
    pool_recycle=3600,
)

# Async session factory for FastAPI endpoints
AsyncSessionLocal = async_sessionmaker(
    async_engine,
    class_=AsyncSession,
    expire_on_commit=True,
    future=True,
)

# Create synchronous engine for Celery tasks
sync_engine = create_engine(
    settings.sync_database_url,
    pool_pre_ping=True,
    echo=False,
    pool_size=20,
    max_overflow=10,
    pool_recycle=3600,
)

# Synchronous session factory for Celery tasks
SessionLocal = sessionmaker(
    bind=sync_engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=True,
)


# Base class for ORM models
class Base(DeclarativeBase):
    pass


async def get_async_session() -> AsyncGenerator[AsyncSession]:
    """Dependency for getting async database sessions."""
    async with AsyncSessionLocal() as session:
        yield session


def get_sync_session() -> Generator[Session]:
    """Dependency for getting synchronous database sessions (for Celery)."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _alembic_config() -> Config:
    cfg = Config("alembic/alembic.ini")
    cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
    return cfg


async def _is_alembic_managed() -> bool:
    """Return whether the database has already been stamped by Alembic."""
    async with async_engine.connect() as conn:
        return await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).has_table("alembic_version")
        )


async def init_db() -> None:
    """Bootstrap fresh databases and upgrade Alembic-managed databases.

    A fresh database is created from the current ORM metadata and stamped at
    Alembic head. Once stamped, all later schema changes must be handled by
    Alembic migrations; ``create_all`` is never run for an existing database.
    """
    import src.app.models  # noqa: F401

    cfg = _alembic_config()
    if await _is_alembic_managed():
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
    """Close database connections."""
    await async_engine.dispose()
    sync_engine.dispose()
