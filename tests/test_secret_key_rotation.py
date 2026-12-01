"""Secret-key rotation must be atomic and must never strand ciphertext."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.app.services import crypto
from src.app.services.settings_service import SettingsService

OLD_KEY = "o" * 32
NEW_KEY = "n" * 32


class FakeResult:
    def __init__(self, rows=None, scalar=None):
        self._rows = rows or []
        self._scalar = scalar

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._scalar


class FakeSession:
    def __init__(self, rows, secret_row, fail_commit=False):
        self.rows = rows
        self.secret_row = secret_row
        self.fail_commit = fail_commit
        self.execute_count = 0
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        self.execute_count += 1
        if self.execute_count == 1:
            return FakeResult(rows=self.rows)
        return FakeResult(scalar=self.secret_row)

    async def commit(self):
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.committed = True


def _row(key, value):
    return SimpleNamespace(key=key, value=value, updated_at=None)


def _prepare_service(monkeypatch, rows, secret_row, *, fail_commit=False):
    """Set up a SettingsService with mocked session factory."""
    session = FakeSession(rows, secret_row, fail_commit=fail_commit)
    resets: list[bool] = []

    # Patch the service's session factory
    import src.app.services.settings_service as svc_module

    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: session)

    # Patch crypto caches reset - must patch where the service imports it
    monkeypatch.setattr(crypto, "_MULTIFERNET", None)
    monkeypatch.setattr(svc_module, "reset_crypto_caches", lambda: resets.append(True))

    # Patch settings object used by service
    from src.app import settings as settings_module

    monkeypatch.setattr(settings_module.settings, "secret_key", OLD_KEY)
    # Don't mock load_overrides - let it run (will fail on fake data
    # but that's fine for these tests)

    # Create service instance
    service = SettingsService()
    return service, session, resets


async def test_rotation_re_encrypts_values_and_switches_key_after_commit(monkeypatch):
    plex = _row("plex_token", crypto.encrypt_token_with_key("plex-secret", OLD_KEY))
    jellyfin = _row("jellyfin_api_key", crypto.encrypt_token_with_key("jf-secret", OLD_KEY))
    secret = _row("secret_key", OLD_KEY)
    service, session, resets = _prepare_service(monkeypatch, [plex, jellyfin], secret)

    success, message, new_key = await service.rotate_secret_key(NEW_KEY)

    assert success
    assert session.committed
    assert resets == [True]
    # new_key is None when explicitly provided (only returned when auto-generated)
    assert new_key is None
    assert secret.value == NEW_KEY
    assert crypto._fernet_for(NEW_KEY).decrypt(plex.value.encode()).decode() == "plex-secret"
    assert crypto._fernet_for(NEW_KEY).decrypt(jellyfin.value.encode()).decode() == "jf-secret"


async def test_rotation_aborts_when_a_value_cannot_be_decrypted(monkeypatch):
    foreign = _row("plex_token", crypto.encrypt_token_with_key("foreign", "x" * 32))
    jellyfin = _row("jellyfin_api_key", crypto.encrypt_token_with_key("jf-secret", OLD_KEY))
    secret = _row("secret_key", OLD_KEY)
    service, session, resets = _prepare_service(monkeypatch, [foreign, jellyfin], secret)

    success, message, new_key = await service.rotate_secret_key(NEW_KEY)

    assert not success
    assert "plex_token" in message
    assert not session.committed
    assert resets == []
    assert new_key is None
    # Original key unchanged
    from src.app import settings as settings_module

    assert settings_module.settings.secret_key == OLD_KEY
    assert secret.value == OLD_KEY
    assert crypto._fernet_for(OLD_KEY).decrypt(jellyfin.value.encode()).decode() == "jf-secret"


async def test_rotation_does_not_switch_key_when_commit_fails(monkeypatch):
    plex = _row("plex_token", crypto.encrypt_token_with_key("plex-secret", OLD_KEY))
    secret = _row("secret_key", OLD_KEY)
    service, session, resets = _prepare_service(monkeypatch, [plex], secret, fail_commit=True)

    with pytest.raises(RuntimeError, match="commit failed"):
        await service.rotate_secret_key(NEW_KEY)

    assert not session.committed
    assert resets == []
    from src.app import settings as settings_module

    assert settings_module.settings.secret_key == OLD_KEY
