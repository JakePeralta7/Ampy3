"""Session revocation must not delete rows that own schedules (FK safety).

``scheduled_playlist_syncs.user_id`` references ``user_sessions.plex_user_id``
with no cascade, so the old delete-on-logout / delete-on-expiry /
delete-on-purge paths either failed with an integrity error or would have
destroyed schedules. The fix revokes in place (clears the token, expires the
row) when schedules exist and deletes only schedule-free rows.

Runs against a real FK-enforcing SQLite database (``PRAGMA foreign_keys=ON``
per connection) via the production token functions with their session
factory pointed at the test engine.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.app.auth import tokens
from src.app.auth.tokens import _sign, destroy_session, purge_expired_sessions, verify_session
from src.app.db import Base
from src.app.models import ScheduledPlaylistSync, UserSession
from src.app.services.crypto import encrypt_token

SECRET = b"test-secret-key-32-bytes-long!!"
_PAST = datetime.now(UTC) - timedelta(hours=1)
_FUTURE = datetime.now(UTC) + timedelta(hours=24)


@pytest.fixture
async def session_factory(tmp_path, monkeypatch):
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


async def _seed(factory, plex_user_id: str, *, expires_at, with_schedule: bool):
    session_id = f"session-{plex_user_id}"
    async with factory() as db:
        db.add(
            UserSession(
                id=session_id,
                plex_user_id=plex_user_id,
                username=plex_user_id,
                plex_token=encrypt_token("plex-secret-token"),
                expires_at=expires_at,
            )
        )
        await db.flush()
        if with_schedule:
            db.add(
                ScheduledPlaylistSync(
                    user_id=plex_user_id,
                    source="youtube_music",
                    source_url="https://music.youtube.com/playlist?list=PL1",
                    target_playlist_name="Owned Mix",
                    schedule_interval="daily",
                    next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        await db.commit()
    return session_id


async def _get_row(factory, session_id: str) -> UserSession | None:
    async with factory() as db:
        return await db.get(UserSession, session_id)


async def _schedule_count(factory, plex_user_id: str) -> int:
    async with factory() as db:
        result = await db.execute(
            select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.user_id == plex_user_id)
        )
        return len(result.scalars().all())


def _cookie(session_id: str) -> str:
    return f"{session_id}.{_sign(session_id, SECRET)}"


async def test_fk_is_enforced_in_this_harness(session_factory):
    """Guard: the harness really enforces FKs, so the tests below are meaningful."""
    session_id = await _seed(session_factory, "owner", expires_at=_FUTURE, with_schedule=True)
    async with session_factory() as db:
        with pytest.raises(Exception) as excinfo:  # noqa: B017 - dialect-specific error type
            await db.execute(text("DELETE FROM user_sessions WHERE id = :sid"), {"sid": session_id})
            await db.commit()
        assert "FOREIGN KEY" in str(excinfo.value).upper()
        await db.rollback()
    assert await _schedule_count(session_factory, "owner") == 1


async def test_destroy_session_with_schedule_revokes_in_place(session_factory):
    session_id = await _seed(session_factory, "owner", expires_at=_FUTURE, with_schedule=True)

    await destroy_session(session_id)

    row = await _get_row(session_factory, session_id)
    assert row is not None
    assert row.plex_token == ""
    assert await _schedule_count(session_factory, "owner") == 1
    # The revoked credential no longer verifies.
    assert await verify_session(_cookie(session_id), SECRET) is None


async def test_destroy_session_without_schedule_deletes_row(session_factory):
    session_id = await _seed(session_factory, "loner", expires_at=_FUTURE, with_schedule=False)

    await destroy_session(session_id)

    assert await _get_row(session_factory, session_id) is None


async def test_verify_expired_session_with_schedule_revokes_in_place(session_factory):
    session_id = await _seed(session_factory, "owner", expires_at=_PAST, with_schedule=True)

    assert await verify_session(_cookie(session_id), SECRET) is None

    row = await _get_row(session_factory, session_id)
    assert row is not None
    assert row.plex_token == ""
    assert await _schedule_count(session_factory, "owner") == 1


async def test_verify_expired_session_without_schedule_deletes_row(session_factory):
    session_id = await _seed(session_factory, "loner", expires_at=_PAST, with_schedule=False)

    assert await verify_session(_cookie(session_id), SECRET) is None

    assert await _get_row(session_factory, session_id) is None


async def test_purge_expired_sessions_keeps_schedule_owners(session_factory):
    owned = await _seed(session_factory, "owner", expires_at=_PAST, with_schedule=True)
    lone_expired = await _seed(session_factory, "loner", expires_at=_PAST, with_schedule=False)
    active = await _seed(session_factory, "active", expires_at=_FUTURE, with_schedule=True)

    await purge_expired_sessions()

    owned_row = await _get_row(session_factory, owned)
    assert owned_row is not None
    assert owned_row.plex_token == ""
    assert await _schedule_count(session_factory, "owner") == 1

    assert await _get_row(session_factory, lone_expired) is None

    active_row = await _get_row(session_factory, active)
    assert active_row is not None
    assert active_row.plex_token != ""


async def test_verify_valid_session_with_schedule_is_unchanged(session_factory):
    session_id = await _seed(session_factory, "owner", expires_at=_FUTURE, with_schedule=True)

    user = await verify_session(_cookie(session_id), SECRET)

    assert user is not None
    assert user["plex_user_id"] == "owner"
    assert user["plex_token"] == "plex-secret-token"
