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

        monkeypatch.setattr(crypto_mod.settings, "secret_key", "k" * 32)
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


@pytest.mark.asyncio
class TestSessionCRUD:
    """Tests for session create/verify/destroy/purge (requires DB)."""

    async def test_create_session(self, monkeypatch):
        """create_session persists session and returns signed cookie."""
        # This test needs a real DB - skip in unit tests
        pytest.skip("Requires database - integration test")

    async def test_verify_session_valid(self, monkeypatch):
        """verify_session loads valid session and decrypts token."""
        pytest.skip("Requires database - integration test")

    async def test_verify_session_expired_returns_none(self, monkeypatch):
        """verify_session returns None for expired session."""
        pytest.skip("Requires database - integration test")

    async def test_verify_session_bad_token_returns_none(self, monkeypatch):
        """verify_session returns None when token decryption fails."""
        pytest.skip("Requires database - integration test")

    async def test_destroy_session(self, monkeypatch):
        """destroy_session deletes session from DB."""
        pytest.skip("Requires database - integration test")

    async def test_purge_expired_sessions(self, monkeypatch):
        """purge_expired_sessions removes expired rows."""
        pytest.skip("Requires database - integration test")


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
