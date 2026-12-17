"""Secret-key rotation must be atomic and must never strand ciphertext."""

from types import SimpleNamespace

import pytest

from src.app.models import Config, IntegrationConnection, UserSession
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
    """Routes each SELECT to a scripted result by the entity it queries."""

    def __init__(
        self,
        rows,
        secret_row,
        *,
        integration_rows=(),
        session_rows=(),
        fail_commit=False,
    ):
        self.rows = rows
        self.secret_row = secret_row
        self.integration_rows = list(integration_rows)
        self.session_rows = list(session_rows)
        self.fail_commit = fail_commit
        self.committed = False
        self._config_reads = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        entity = statement.column_descriptions[0]["entity"]
        if entity is Config:
            self._config_reads += 1
            if self._config_reads == 1:
                return FakeResult(rows=self.rows)
            return FakeResult(scalar=self.secret_row)
        if entity is UserSession:
            return FakeResult(rows=self.session_rows)
        if entity is IntegrationConnection:
            return FakeResult(rows=self.integration_rows)
        raise AssertionError(f"unexpected entity {entity}")

    async def commit(self):
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.committed = True


def _row(key, value):
    return SimpleNamespace(key=key, value=value, updated_at=None)


def _connection(connection_id, secrets):
    return SimpleNamespace(id=connection_id, secrets=secrets)


def _prepare_service(
    monkeypatch,
    rows,
    secret_row,
    *,
    integration_rows=(),
    session_rows=(),
    fail_commit=False,
):
    """Set up a SettingsService with a routed fake session."""
    session = FakeSession(
        rows,
        secret_row,
        integration_rows=integration_rows,
        session_rows=session_rows,
        fail_commit=fail_commit,
    )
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

    return SettingsService(), session, resets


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


# ── Integration connection secrets ─────────────────────────────


async def test_rotation_re_encrypts_integration_connection_secrets(monkeypatch):
    secret = _row("secret_key", OLD_KEY)
    connection = _connection(
        7,
        {
            "token": crypto.encrypt_token_with_key("dispatch-token", OLD_KEY),
            "extra": crypto.encrypt_token_with_key("extra-value", OLD_KEY),
        },
    )
    old_ciphertexts = dict(connection.secrets)
    service, session, resets = _prepare_service(
        monkeypatch, [], secret, integration_rows=[connection]
    )

    success, message, _ = await service.rotate_secret_key(NEW_KEY)

    assert success, message
    assert session.committed
    assert resets == [True]
    assert all(connection.secrets[key] != old_ciphertexts[key] for key in old_ciphertexts)
    assert (
        crypto._fernet_for(NEW_KEY).decrypt(connection.secrets["token"].encode()).decode()
        == "dispatch-token"
    )
    assert (
        crypto._fernet_for(NEW_KEY).decrypt(connection.secrets["extra"].encode()).decode()
        == "extra-value"
    )


async def test_rotation_aborts_when_integration_secret_cannot_be_decrypted(monkeypatch):
    plex = _row("plex_token", crypto.encrypt_token_with_key("plex-secret", OLD_KEY))
    secret = _row("secret_key", OLD_KEY)
    connection = _connection(9, {"token": crypto.encrypt_token_with_key("foreign", "x" * 32)})
    service, session, resets = _prepare_service(
        monkeypatch, [plex], secret, integration_rows=[connection]
    )

    success, message, _ = await service.rotate_secret_key(NEW_KEY)

    assert not success
    assert "integration_connection.secrets" in message
    assert "9" in message
    assert not session.committed
    assert resets == []
    from src.app import settings as settings_module

    assert settings_module.settings.secret_key == OLD_KEY
    assert secret.value == OLD_KEY
    # The config secret was decrypted but must not have been rewritten.
    assert crypto._fernet_for(OLD_KEY).decrypt(plex.value.encode()).decode() == "plex-secret"
