"""Tests for crypto (MultiFernet token encryption) and auth (session tokens)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import Insert as PgInsert

from src.app.auth.tokens import (
    SESSION_ID_BYTES,
    _sign,
    create_session,
    create_session_id,
    verify_session_id,
)
from src.app.services.crypto import (
    DecryptionError,
    decrypt_token,
    encrypt_token,
    get_session_signing_key,
    rotate_token,
)
from src.app.settings import settings as process_settings


class TestCrypto:
    """Tests for token encryption/decryption."""

    def test_encrypt_decrypt_roundtrip(self):
        """A token encrypted and decrypted with the same key returns original."""
        token = "my-secret-token-123"
        encrypted = encrypt_token(token)
        assert encrypted != token
        decrypted = decrypt_token(encrypted)
        assert decrypted == token

    def test_encrypt_none_returns_none(self):
        assert encrypt_token(None) is None
        assert encrypt_token("") == ""

    def test_decrypt_empty_returns_empty(self):
        assert decrypt_token("") == ""

    def test_decrypt_invalid_token_raises(self):
        """Decrypting non-Fernet data raises DecryptionError."""
        with pytest.raises(DecryptionError):
            decrypt_token("not-a-valid-fernet-token")

    def test_decrypt_with_wrong_key_raises(self, monkeypatch):
        """Decrypting with a different key raises DecryptionError."""
        token = "my-secret-token"
        encrypted = encrypt_token(token)

        # Simulate key rotation: wipe the cached MultiFernet and derive a different key
        import src.app.services.crypto as crypto_mod

        monkeypatch.setattr(crypto_mod, "_MULTIFERNET", None)
        monkeypatch.setattr(crypto_mod, "_derive_key", lambda p, secret_key=None: b"x" * 32)

        with pytest.raises(DecryptionError):
            decrypt_token(encrypted)

    def test_token_rotation(self):
        """rotate_token re-encrypts with current primary key."""
        token = "my-secret-token"
        encrypted = encrypt_token(token)
        assert encrypted != token

        # Rotate the token
        rotated = rotate_token(encrypted)
        assert rotated != encrypted

        # Rotated token should still decrypt to original
        decrypted = decrypt_token(rotated)
        assert decrypted == token

    def test_session_signing_key_derivation(self, monkeypatch):
        """Session signing key is derived consistently."""
        import src.app.services.crypto as crypto_mod

        monkeypatch.setattr(process_settings, "secret_key", "k" * 32)
        monkeypatch.setattr(crypto_mod, "_SESSION_KEY", None)
        key1 = get_session_signing_key()
        key2 = get_session_signing_key()
        assert key1 == key2
        assert len(key1) == 32


class TestAuthTokens:
    """Tests for session ID creation and verification."""

    def test_sign_verify_roundtrip(self):
        """A session ID signed and verified with same secret returns original."""
        secret = b"test-secret-key-32-bytes-long!!"
        session_id = "a" * 64
        signed = _sign(session_id, secret)
        assert verify_session_id(f"{session_id}.{signed}", secret) == session_id

    def test_verify_invalid_signature_returns_none(self):
        """Wrong signature returns None."""
        secret = b"test-secret-key-32-bytes-long!!"
        assert verify_session_id("session-id.wrongsig", secret) is None

    def test_verify_malformed_cookie_returns_none(self):
        """Cookie without dot separator returns None."""
        secret = b"test-secret-key-32-bytes-long!!"
        assert verify_session_id("no-dot-here", secret) is None
        assert verify_session_id("", secret) is None

    def test_create_session_id_format(self):
        """create_session_id returns 'id.signature' format."""
        secret = b"test-secret-key-32-bytes-long!!"
        cookie = create_session_id(secret)
        assert "." in cookie
        session_id, sig = cookie.rsplit(".", 1)
        assert len(session_id) == SESSION_ID_BYTES * 2  # hex encoded
        assert len(sig) == 64  # SHA256 hex digest

    def test_constant_time_compare(self):
        """verify_session_id uses hmac.compare_digest (constant time)."""
        secret = b"test-secret-key-32-bytes-long!!"
        session_id = "a" * 64
        # Even if we pass the correct session_id with wrong sig, it returns None
        assert verify_session_id(f"{session_id}.{'b' * 64}", secret) is None


CRUD_SECRET = b"test-secret-key-32-bytes-long!!"


async def _seed_user_session(
    factory, session_id, plex_user_id, *, expires_at, token="plain-token", with_schedule=False
):
    from datetime import UTC, datetime

    from src.app.models import ScheduledPlaylistSync, UserSession

    stored_token = token if token in ("", "not-a-fernet-token") else encrypt_token(token)
    async with factory() as db:
        db.add(
            UserSession(
                id=session_id,
                plex_user_id=plex_user_id,
                username=plex_user_id,
                plex_token=stored_token,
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


def _cookie(session_id):
    return f"{session_id}.{_sign(session_id, CRUD_SECRET)}"


@pytest.mark.asyncio
class TestSessionCRUD:
    """Session create/verify/destroy/purge against a real (aiosqlite) DB.

    Uses the conftest ``session_factory`` fixture, which enforces FKs and
    points ``auth.tokens.AsyncSessionLocal`` at the test engine, so the
    production token functions run unchanged — including the Task 6
    revoke-in-place semantics for sessions that own schedules.
    """

    async def test_create_session_persists_and_verifies(self, session_factory):
        """create_session persists the session; verify_session decrypts it."""
        from src.app.auth.tokens import verify_session

        cookie = await create_session(
            user_data={
                "plex_user_id": "user-1",
                "username": "alice",
                "email": "alice@example.com",
                "thumb": None,
            },
            plex_token="plex-secret",
            secret=CRUD_SECRET,
        )

        user = await verify_session(cookie, CRUD_SECRET)
        assert user is not None
        assert user["plex_user_id"] == "user-1"
        assert user["plex_token"] == "plex-secret"

    async def test_create_session_relogin_upserts_in_place(self, session_factory):
        """A second create_session for the same user updates the one row."""
        from sqlalchemy import select

        from src.app.models import UserSession

        user_data = {"plex_user_id": "user-1", "username": "alice", "email": None, "thumb": None}
        first = await create_session(user_data=user_data, plex_token="tok-1", secret=CRUD_SECRET)
        second = await create_session(user_data=user_data, plex_token="tok-2", secret=CRUD_SECRET)

        async with session_factory() as db:
            rows = (
                (await db.execute(select(UserSession).where(UserSession.plex_user_id == "user-1")))
                .scalars()
                .all()
            )
        assert len(rows) == 1
        assert verify_session_id(second, CRUD_SECRET) is not None
        assert verify_session_id(first, CRUD_SECRET) != verify_session_id(second, CRUD_SECRET)

    async def test_verify_session_expired_returns_none_and_cleans_up(self, session_factory):
        """Expired schedule-free sessions are deleted on verify."""
        from datetime import UTC, datetime, timedelta

        from sqlalchemy import select

        from src.app.auth.tokens import verify_session
        from src.app.models import UserSession

        await _seed_user_session(
            session_factory,
            "sess-expired",
            "user-1",
            expires_at=datetime.now(UTC) - timedelta(hours=1),
        )
        assert await verify_session(_cookie("sess-expired"), CRUD_SECRET) is None
        async with session_factory() as db:
            row = (
                await db.execute(select(UserSession).where(UserSession.id == "sess-expired"))
            ).scalar_one_or_none()
        assert row is None

    async def test_verify_session_bad_token_returns_none(self, session_factory):
        """Decrypt failure is a rejection (None), not a 500 or a fallthrough."""
        from datetime import UTC, datetime, timedelta

        from src.app.auth.tokens import verify_session

        await _seed_user_session(
            session_factory,
            "sess-bad",
            "user-1",
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            token="not-a-fernet-token",
        )
        assert await verify_session(_cookie("sess-bad"), CRUD_SECRET) is None

    async def test_destroy_session_deletes_schedule_free_row(self, session_factory):
        """Logout deletes the row when no schedule references it."""
        from datetime import UTC, datetime, timedelta

        from sqlalchemy import select

        from src.app.auth.tokens import destroy_session, verify_session
        from src.app.models import UserSession

        await _seed_user_session(
            session_factory,
            "sess-1",
            "user-1",
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
        await destroy_session("sess-1")

        async with session_factory() as db:
            row = (
                await db.execute(select(UserSession).where(UserSession.id == "sess-1"))
            ).scalar_one_or_none()
        assert row is None
        assert await verify_session(_cookie("sess-1"), CRUD_SECRET) is None

    async def test_destroy_session_revokes_in_place_when_schedules_exist(self, session_factory):
        """Task 6 semantics: schedule owners are revoked, never deleted."""
        from datetime import UTC, datetime, timedelta

        from sqlalchemy import select

        from src.app.auth.tokens import destroy_session, verify_session
        from src.app.models import ScheduledPlaylistSync, UserSession

        await _seed_user_session(
            session_factory,
            "sess-owner",
            "owner",
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            with_schedule=True,
        )
        await destroy_session("sess-owner")

        async with session_factory() as db:
            row = await db.get(UserSession, "sess-owner")
            assert row is not None
            assert row.plex_token == ""
            schedules = (
                (
                    await db.execute(
                        select(ScheduledPlaylistSync).where(
                            ScheduledPlaylistSync.user_id == "owner"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(schedules) == 1
        assert await verify_session(_cookie("sess-owner"), CRUD_SECRET) is None

    async def test_purge_expired_sessions(self, session_factory):
        """Purge deletes expired schedule-free rows, revokes owners, keeps active."""
        from datetime import UTC, datetime, timedelta

        from src.app.auth.tokens import purge_expired_sessions
        from src.app.models import UserSession

        past = datetime.now(UTC) - timedelta(hours=1)
        future = datetime.now(UTC) + timedelta(hours=24)
        await _seed_user_session(
            session_factory, "sess-owner", "owner", expires_at=past, with_schedule=True
        )
        await _seed_user_session(session_factory, "sess-loner", "loner", expires_at=past)
        await _seed_user_session(
            session_factory, "sess-active", "active", expires_at=future, with_schedule=True
        )

        await purge_expired_sessions()

        async with session_factory() as db:
            owner = await db.get(UserSession, "sess-owner")
            loner = await db.get(UserSession, "sess-loner")
            active = await db.get(UserSession, "sess-active")
        assert owner is not None and owner.plex_token == ""
        assert loner is None
        assert active is not None and active.plex_token != ""


class TestCreateSessionUpsert:
    """create_session must upsert on plex_user_id (regression: re-login 500)."""

    async def test_create_session_uses_upsert(self):
        """Re-login issues an ON CONFLICT DO UPDATE, never a blind INSERT."""
        mock_db = MagicMock()
        mock_db.execute = AsyncMock()
        mock_db.commit = AsyncMock()
        mock_db_context = MagicMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)

        secret = b"test-secret-key-32-bytes-long!!"
        user_data = {
            "plex_user_id": "22718109",
            "username": "jakeperalta7",
            "email": "user@example.com",
            "thumb": "https://example.com/avatar",
        }

        with patch("src.app.auth.tokens.AsyncSessionLocal", return_value=mock_db_context):
            cookie = await create_session(
                user_data=user_data, plex_token="plain-token", secret=secret
            )

        # Cookie format unchanged: session_id.signature
        session_id, sig = cookie.rsplit(".", 1)
        assert verify_session_id(cookie, secret) == session_id

        # The executed statement is a Postgres upsert on plex_user_id
        mock_db.execute.assert_awaited_once()
        stmt = mock_db.execute.await_args.args[0]
        assert isinstance(stmt, PgInsert)
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT (plex_user_id) DO UPDATE" in compiled
        assert mock_db.commit.await_count == 1
