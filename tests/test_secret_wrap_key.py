"""Task 4: env-wrapped master key, rotation completeness, worker reload.

Covers the ``wrapped:v1:`` stored secret_key format under the deployment-only
``AMPY3_SECRET_WRAP_KEY``, legacy-plaintext backward compatibility, fail-closed
startup on unwrappable secrets, rotation rewrapping plus ``user_sessions``
re-encryption in one transaction, and the per-child worker config reload.
"""

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import InvalidToken

from src.app import worker as worker_pkg
from src.app.constants import ENV_ONLY_CONFIG_KEYS
from src.app.core import startup
from src.app.core.startup import enforce_startup_gate, validate_worker_startup
from src.app.services import crypto as crypto_mod
from src.app.services import settings_service as svc_module
from src.app.services.settings_service import SettingsService
from src.app.settings import Settings, settings

ROOT = Path(__file__).resolve().parents[1]
MASTER = "m" * 32
NEW_MASTER = "n" * 32
WRAP = "wrap-key-material-for-tests-0123456789"
WRONG_WRAP = "wrong-wrap-key-material-0000000000"


def _settings(**kwargs) -> Settings:
    values = {"_env_file": None, "database_username": "u", "database_password": "p"}
    values.update(kwargs)
    return Settings(**values)


def _bind_crypto(monkeypatch, s: Settings) -> None:
    """Point the crypto module at a fresh Settings instance (test isolation)."""
    monkeypatch.setattr(crypto_mod, "settings", s)
    monkeypatch.setattr(crypto_mod, "_MULTIFERNET", None)
    monkeypatch.setattr(crypto_mod, "_SESSION_KEY", None)


# ── Wrap/unwrap primitives ────────────────────────────────────────────────


def test_wrapped_round_trip_and_domain_separation():
    wrapped = crypto_mod.wrap_secret_key(MASTER, WRAP)
    assert wrapped.startswith("wrapped:v1:")
    assert MASTER not in wrapped
    assert crypto_mod.is_wrapped_secret_key(wrapped)
    assert crypto_mod.unwrap_secret_key(wrapped, WRAP) == MASTER

    ciphertext = wrapped[len("wrapped:v1:") :]
    # Domain-separated: neither the token Fernet (master-derived) nor a plain
    # Fernet over the wrap material may read the wrapped ciphertext.
    with pytest.raises(InvalidToken):
        crypto_mod._fernet_for(WRAP).decrypt(ciphertext.encode())
    with pytest.raises(InvalidToken):
        crypto_mod._fernet_for(MASTER).decrypt(ciphertext.encode())


def test_unwrap_missing_or_wrong_wrap_key_fails_loudly(monkeypatch):
    monkeypatch.setattr(settings, "ampy3_secret_wrap_key", "")
    wrapped = crypto_mod.wrap_secret_key(MASTER, WRAP)
    with pytest.raises(crypto_mod.DecryptionError, match="AMPY3_SECRET_WRAP_KEY"):
        crypto_mod.unwrap_secret_key(wrapped, "")
    with pytest.raises(crypto_mod.DecryptionError, match="AMPY3_SECRET_WRAP_KEY"):
        crypto_mod.unwrap_secret_key(wrapped, WRONG_WRAP)
    # None means "use the settings/env wrap key" (unset here -> also fails).
    with pytest.raises(crypto_mod.DecryptionError, match="AMPY3_SECRET_WRAP_KEY"):
        crypto_mod.unwrap_secret_key(wrapped)
    # Legacy plaintext passes through unchanged (boot warning is covered below).
    assert crypto_mod.unwrap_secret_key(MASTER, WRAP) == MASTER
    # No wrap key configured: legacy plaintext storage stays plaintext.
    assert crypto_mod.wrap_secret_key(MASTER, "") == MASTER
    assert crypto_mod.wrap_secret_key(MASTER) == MASTER


def test_wrap_key_read_from_environment(monkeypatch):
    monkeypatch.setenv("AMPY3_SECRET_WRAP_KEY", WRAP)
    s = _settings()
    assert s.ampy3_secret_wrap_key == WRAP


# ── load_overrides: legacy boot, wrapped boot, fail-closed ───────────────


def test_legacy_plaintext_boot_warns_and_keeps_working(monkeypatch, caplog):
    s = _settings(ampy3_secret_wrap_key=WRAP)
    _bind_crypto(monkeypatch, s)
    token = crypto_mod.encrypt_token_with_key("plex-plain", MASTER)

    with caplog.at_level(logging.WARNING, logger="src.app.services.crypto"):
        s.load_overrides({"secret_key": MASTER, "plex_token": token})
    assert "secret_key stored unwrapped" in caplog.text
    assert s.secret_key == MASTER
    assert s.plex_token == "plex-plain"
    assert s.failed_decryptions == set()

    # The warning fires once per settings load while the value stays
    # unwrapped, so a legacy boot is never silent about the plaintext master.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="src.app.services.crypto"):
        s.load_overrides({"secret_key": MASTER})
    assert caplog.text.count("secret_key stored unwrapped") == 1


def test_wrapped_boot_round_trip_through_load_overrides(monkeypatch):
    s = _settings(ampy3_secret_wrap_key=WRAP)
    _bind_crypto(monkeypatch, s)
    wrapped = crypto_mod.wrap_secret_key(MASTER, WRAP)
    token = crypto_mod.encrypt_token_with_key("plex-plain", MASTER)

    s.load_overrides({"secret_key": wrapped, "plex_token": token})

    assert s.secret_key == MASTER
    assert s.plex_token == "plex-plain"
    assert s.failed_decryptions == set()
    # Configured detection stays row-existence based, whatever the format.
    assert startup.overrides_indicate_configured({"secret_key": wrapped}) is True


def test_wrapped_without_wrap_key_fails_closed(monkeypatch):
    wrapped = crypto_mod.wrap_secret_key(MASTER, WRAP)
    s = _settings()  # no wrap key configured
    _bind_crypto(monkeypatch, s)
    s.secret_key = ""

    s.load_overrides({"secret_key": wrapped})

    # Never fall back to using the ciphertext as the key.
    assert s.secret_key == ""
    assert s.secret_key != wrapped
    assert s.failed_decryptions == {"secret_key"}
    with pytest.raises(RuntimeError, match="AMPY3_SECRET_WRAP_KEY"):
        enforce_startup_gate(s, allow_unconfigured=False)
    with pytest.raises(RuntimeError, match="AMPY3_SECRET_WRAP_KEY"):
        validate_worker_startup(True, s)


def test_wrapped_with_wrong_wrap_key_fails_closed(monkeypatch):
    wrapped = crypto_mod.wrap_secret_key(MASTER, WRAP)
    s = _settings(ampy3_secret_wrap_key=WRONG_WRAP)
    _bind_crypto(monkeypatch, s)
    s.secret_key = ""

    s.load_overrides({"secret_key": wrapped})

    assert s.secret_key == ""
    assert s.failed_decryptions == {"secret_key"}
    with pytest.raises(RuntimeError, match="wrapped"):
        validate_worker_startup(True, s)


def test_wrap_key_is_env_only_never_db_overridable(monkeypatch):
    assert "ampy3_secret_wrap_key" in ENV_ONLY_CONFIG_KEYS
    s = _settings(ampy3_secret_wrap_key=WRAP)
    _bind_crypto(monkeypatch, s)

    s.load_overrides({"secret_key": MASTER, "ampy3_secret_wrap_key": "db-supplied"})

    assert s.ampy3_secret_wrap_key == WRAP


# ── Fakes for SettingsService tests ───────────────────────────────────────


class _FakeResult:
    def __init__(self, scalar=None, rows=None):
        self._scalar = scalar
        self._rows = rows or []

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._scalar


class _QueueSession:
    """Queue-driven async session matching the service's execute order."""

    def __init__(self, results):
        self._results = list(results)
        self.added = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        return self._results.pop(0)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass


class _FakeValkey:
    async def set(self, *args, **kwargs):
        return None

    async def publish(self, *args, **kwargs):
        return None


def _config_row(key, value):
    return SimpleNamespace(key=key, value=value, updated_at=None)


def _bind_global_settings(monkeypatch, *, secret_key, wrap_key):
    monkeypatch.setattr(settings, "secret_key", secret_key)
    monkeypatch.setattr(settings, "ampy3_secret_wrap_key", wrap_key)
    monkeypatch.setattr(crypto_mod, "_MULTIFERNET", None)
    monkeypatch.setattr(crypto_mod, "_SESSION_KEY", None)


async def test_setup_stores_wrapped_master_key(monkeypatch):
    _bind_global_settings(monkeypatch, secret_key="", wrap_key=WRAP)
    # secret-exists check, then one row lookup per stored key.
    fake = _QueueSession([_FakeResult(scalar=None)] * 3)
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake)
    monkeypatch.setattr(svc_module, "_align_local_stub", AsyncMock())
    monkeypatch.setattr("src.app.services.get_valkey_client", lambda: _FakeValkey())

    success, _message = await SettingsService().setup_initial_config(MASTER, False)

    assert success
    assert fake.committed
    stored = {row.key: row.value for row in fake.added}
    assert stored["secret_key"].startswith("wrapped:v1:")
    assert crypto_mod.unwrap_secret_key(stored["secret_key"], WRAP) == MASTER
    # The working key is always the unwrapped plaintext.
    assert settings.secret_key == MASTER


async def test_rotation_rewraps_and_reencrypts_config_and_sessions(monkeypatch):
    _bind_global_settings(monkeypatch, secret_key=MASTER, wrap_key=WRAP)
    plex_row = _config_row("plex_token", crypto_mod.encrypt_token_with_key("plex-secret", MASTER))
    secret_row = _config_row("secret_key", MASTER)  # legacy plaintext row
    session_row = SimpleNamespace(
        id="sess-1",
        plex_user_id="user-1",
        plex_token=crypto_mod.encrypt_token_with_key("session-plex-token", MASTER),
    )
    stub_row = SimpleNamespace(id="sess-stub", plex_user_id="local", plex_token="")
    # execute order: sensitive config, user_sessions, integration connections,
    # secret_key row.
    fake = _QueueSession(
        [
            _FakeResult(rows=[plex_row]),
            _FakeResult(rows=[session_row, stub_row]),
            _FakeResult(rows=[]),
            _FakeResult(scalar=secret_row),
        ]
    )
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake)

    success, message, new_key = await SettingsService().rotate_secret_key(NEW_MASTER)

    assert success, message
    assert new_key is None  # explicit key: not echoed back (existing behaviour)
    assert fake.committed
    # Master rewrapped under the current wrap key in the same transaction.
    assert secret_row.value.startswith("wrapped:v1:")
    assert crypto_mod.unwrap_secret_key(secret_row.value, WRAP) == NEW_MASTER
    # Config and session tokens re-encrypted under the new master key.
    assert (
        crypto_mod._fernet_for(NEW_MASTER).decrypt(plex_row.value.encode()).decode()
        == "plex-secret"
    )
    assert (
        crypto_mod._fernet_for(NEW_MASTER).decrypt(session_row.plex_token.encode()).decode()
        == "session-plex-token"
    )
    assert stub_row.plex_token == ""  # empty stub token untouched
    assert settings.secret_key == NEW_MASTER


async def test_rotation_aborts_on_undecryptable_session_token(monkeypatch):
    _bind_global_settings(monkeypatch, secret_key=MASTER, wrap_key=WRAP)
    plex_row = _config_row("plex_token", crypto_mod.encrypt_token_with_key("plex-secret", MASTER))
    secret_row = _config_row("secret_key", MASTER)
    session_row = SimpleNamespace(
        id="sess-1",
        plex_user_id="user-1",
        plex_token=crypto_mod.encrypt_token_with_key("foreign", WRONG_WRAP),
    )
    fake = _QueueSession(
        [
            _FakeResult(rows=[plex_row]),
            _FakeResult(rows=[session_row]),
            _FakeResult(scalar=secret_row),
        ]
    )
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake)
    original_plex = plex_row.value

    success, message, new_key = await SettingsService().rotate_secret_key(NEW_MASTER)

    assert not success
    assert "user_sessions.plex_token" in message
    assert new_key is None
    assert not fake.committed
    assert plex_row.value == original_plex
    assert secret_row.value == MASTER
    assert settings.secret_key == MASTER


async def test_update_settings_rewraps_legacy_on_next_write_without_churn(monkeypatch):
    _bind_global_settings(monkeypatch, secret_key=MASTER, wrap_key=WRAP)
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(svc_module, "_align_local_stub", AsyncMock())
    secret_row = _config_row("secret_key", MASTER)  # legacy plaintext
    host_row = _config_row("plex_host", "plex.example")
    overrides_rows = [secret_row, host_row]

    # First write: plex_host row lookup (no row), secret rewrap lookup,
    # then the post-commit overrides read.
    fake1 = _QueueSession(
        [
            _FakeResult(scalar=None),
            _FakeResult(scalar=secret_row),
            _FakeResult(rows=overrides_rows),
        ]
    )
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake1)
    await SettingsService().update_settings({"plex_host": "plex.example"})

    assert secret_row.value.startswith("wrapped:v1:")
    assert crypto_mod.unwrap_secret_key(secret_row.value, WRAP) == MASTER
    # Round-trip through load_overrides: working key stays the plaintext.
    assert settings.secret_key == MASTER
    wrapped_once = secret_row.value

    # Second identical write: already wrapped -> no churn on the secret row.
    fake2 = _QueueSession(
        [
            _FakeResult(scalar=host_row),
            _FakeResult(scalar=secret_row),
            _FakeResult(rows=overrides_rows),
        ]
    )
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake2)
    await SettingsService().update_settings({"plex_host": "plex.example"})

    assert secret_row.value == wrapped_once
    assert settings.secret_key == MASTER


# ── Worker reload ─────────────────────────────────────────────────────────


def test_worker_reload_on_fingerprint_change(monkeypatch):
    from src.app.core import startup as startup_mod
    from src.app.services import ytauth
    from src.app.services.target import TargetService
    from src.app.worker import tasks

    events: list[str] = []
    _bind_global_settings(monkeypatch, secret_key=MASTER, wrap_key=WRAP)
    token_under_new = crypto_mod.encrypt_token_with_key("plex-plain", NEW_MASTER)
    wrapped_new = crypto_mod.wrap_secret_key(NEW_MASTER, WRAP)

    def fake_loader():
        events.append("load")
        settings.load_overrides({"secret_key": wrapped_new, "plex_token": token_under_new})
        return {"secret_key": wrapped_new}

    orig_reset_crypto = crypto_mod.reset_crypto_caches

    def recording_reset_crypto():
        events.append("crypto")
        orig_reset_crypto()

    def fake_target_reset(cls):
        events.append("targets")
        cls._processed_fp = None

    monkeypatch.setattr(startup_mod, "load_settings_overrides_sync", fake_loader)
    monkeypatch.setattr(crypto_mod, "reset_crypto_caches", recording_reset_crypto)
    monkeypatch.setattr(ytauth, "invalidate_ytmusic_auth_cache", lambda: events.append("ytauth"))
    monkeypatch.setattr(TargetService, "reset", classmethod(fake_target_reset))
    monkeypatch.setattr(TargetService, "_processed_fp", "fp-old")
    monkeypatch.setattr(tasks, "_config_fingerprint", lambda: "fp-new")

    tasks._refresh_config_if_changed()

    # Reload (incl. crypto reset) happens BEFORE targets are reset.
    assert events.index("load") < events.index("ytauth") < events.index("targets")
    assert "crypto" in events
    assert settings.secret_key == NEW_MASTER
    assert TargetService._processed_fp == "fp-new"
    # Crypto caches were reset, so tokens under the rotated key decrypt.
    assert crypto_mod.decrypt_token(token_under_new) == "plex-plain"

    # Unchanged fingerprint: no reload, no resets.
    events.clear()
    tasks._refresh_config_if_changed()
    assert events == []


def test_match_track_task_refreshes_config(monkeypatch):
    from src.app.worker import tasks

    events: list[str] = []

    @dataclass
    class _Result:
        matched: bool = True

    class _FakeContext:
        def __init__(self, **kwargs):
            pass

    class _FakeMatcher:
        def __init__(self, ctx):
            pass

        def match(self, item_id):
            return _Result()

    @contextmanager
    def _scope(**kwargs):
        yield

    monkeypatch.setattr(tasks, "_refresh_config_if_changed", lambda: events.append("refresh"))
    monkeypatch.setattr(tasks, "register_sync_task", lambda *a: events.append("register"))
    monkeypatch.setattr(tasks, "unregister_sync_task", lambda *a: None)
    monkeypatch.setattr(tasks, "SyncContext", _FakeContext)
    monkeypatch.setattr(tasks, "TrackMatcher", _FakeMatcher)
    monkeypatch.setattr(tasks, "task_scope", _scope)

    result = tasks.match_track_task.run(7, "Plex", "item-1")

    assert result == {"matched": True}
    assert events == ["refresh", "register"]
    # The Celery app module must stay importable through the package facade.
    assert worker_pkg.celery_app.main == "ampy3"


def _patch_parent_fetch(monkeypatch, tasks, fetch_source):
    """Stub everything around the parent fetch except the refresh helper."""

    @contextmanager
    def _scope(**kwargs):
        yield

    class _FakePipeline:
        @staticmethod
        def fetch_source(*args, **kwargs):
            return fetch_source(*args, **kwargs)

    monkeypatch.setattr(tasks, "SyncPipeline", _FakePipeline)
    monkeypatch.setattr(tasks, "log_event_sync", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "set_fetch_phase", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "register_sync_task", lambda *a: None)
    monkeypatch.setattr(tasks, "unregister_sync_task", lambda *a: None)
    monkeypatch.setattr(tasks, "task_scope", _scope)


def test_parent_fetch_refreshes_config_before_decrypting_source_auth(monkeypatch):
    """Rotation regression: the parent fetch decrypts ytmusic_auth in-process
    before dispatching children, so it must reload settings/crypto first."""
    from src.app.core import startup as startup_mod
    from src.app.services import ytauth
    from src.app.services.target import TargetService
    from src.app.worker import tasks

    events: list[str] = []
    _bind_global_settings(monkeypatch, secret_key=MASTER, wrap_key=WRAP)
    yt_ciphertext = crypto_mod.encrypt_token_with_key("yt-auth-plain", NEW_MASTER)
    wrapped_new = crypto_mod.wrap_secret_key(NEW_MASTER, WRAP)

    def fake_loader():
        events.append("load")
        settings.load_overrides({"secret_key": wrapped_new, "ytmusic_auth": yt_ciphertext})
        return {"secret_key": wrapped_new}

    def fake_fetch(*args, **kwargs):
        events.append("fetch")
        # The real fetch path decrypts the stored ytmusic_auth under the
        # working key; under the stale MASTER key this raises DecryptionError.
        events.append(crypto_mod.decrypt_token(yt_ciphertext))
        return {"sync_id": 99, "track_items": [], "playlist_title": "Mix"}

    def fake_target_reset(cls):
        events.append("targets")
        cls._processed_fp = None

    _patch_parent_fetch(monkeypatch, tasks, fake_fetch)
    monkeypatch.setattr(startup_mod, "load_settings_overrides_sync", fake_loader)
    monkeypatch.setattr(ytauth, "invalidate_ytmusic_auth_cache", lambda: events.append("ytauth"))
    monkeypatch.setattr(TargetService, "reset", classmethod(fake_target_reset))
    monkeypatch.setattr(TargetService, "_processed_fp", "fp-old")
    monkeypatch.setattr(tasks, "_config_fingerprint", lambda: "fp-new")

    result = tasks.sync_playlists_task.run("https://youtube.example/playlist?list=x")

    assert result == {"status": "SUCCESS", "stats": {"matched": 0, "failed": 0}}
    # Refresh happens at parent entry, before the fetch decrypts anything.
    assert events.index("load") < events.index("fetch")
    assert events.index("fetch") < events.index("yt-auth-plain")
    assert settings.secret_key == NEW_MASTER


def test_parent_fetch_noop_when_fingerprint_unchanged(monkeypatch):
    from src.app.core import startup as startup_mod
    from src.app.services.target import TargetService
    from src.app.worker import tasks

    events: list[str] = []
    _bind_global_settings(monkeypatch, secret_key=MASTER, wrap_key=WRAP)

    def fake_fetch(*args, **kwargs):
        events.append("fetch")
        return {"sync_id": 99, "track_items": [], "playlist_title": "Mix"}

    def fake_target_reset(cls):
        events.append("targets")
        cls._processed_fp = None

    _patch_parent_fetch(monkeypatch, tasks, fake_fetch)
    monkeypatch.setattr(startup_mod, "load_settings_overrides_sync", lambda: events.append("load"))
    monkeypatch.setattr(TargetService, "reset", classmethod(fake_target_reset))
    monkeypatch.setattr(TargetService, "_processed_fp", "fp-same")
    monkeypatch.setattr(tasks, "_config_fingerprint", lambda: "fp-same")

    result = tasks.sync_playlists_task.run("https://youtube.example/playlist?list=x")

    assert result == {"status": "SUCCESS", "stats": {"matched": 0, "failed": 0}}
    assert events == ["fetch"]  # no reload, no target reset
    assert settings.secret_key == MASTER


# ── Compose forwarding ────────────────────────────────────────────────────


def test_compose_forwards_wrap_key_to_web_and_worker_not_setup_token():
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert compose.count("AMPY3_SECRET_WRAP_KEY=${AMPY3_SECRET_WRAP_KEY:-}") == 2
    # The setup token is per-boot only; compose must not forward an env value.
    assert "AMPY3_SETUP_TOKEN" not in compose
