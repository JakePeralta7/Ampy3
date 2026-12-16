"""Task 4: UI-owned runtime settings, env-only cleanup, restart metadata."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import delete, select

from src.app.api import settings as settings_api
from src.app.api.error_handlers import register_exception_handlers
from src.app.auth import router as auth_router
from src.app.constants import (
    ENV_ONLY_CONFIG_KEYS,
    LEGACY_ENV_IMPORT_KEYS,
    sensitive_config_keys,
)
from src.app.core import startup as startup_mod
from src.app.core.errors import BadRequestError
from src.app.models import Config
from src.app.schemas.settings import SettingsOut, SettingsUpdate
from src.app.services import crypto
from src.app.services.settings_service import (
    RESTART_REQUIRED_KEYS,
    SettingsService,
    _validate_updates_before_commit,
    user_config_keys,
)
from src.app.settings import Settings, settings

ISSUER = "https://issuer.example.test"
CLIENT_ID = "ampy3-web"
CLIENT_SECRET = "fake-client-secret-for-tests"
REDIRECT_URI = "https://ampy3.example.test/api/auth/oidc/callback"
MASTER = "m" * 32

_RUNTIME_FIELDS = (
    "secret_key",
    "oidc_enabled",
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_redirect_uri",
    "oidc_allowed_groups",
    "history_retention_enabled",
    "sync_run_retention_days",
    "audit_log_retention_days",
    "retention_batch_size",
    "ytmusic_explore_timeout_seconds",
    "plex_client_id",
    "app_url",
    "ytmusic_auth",
)


@pytest.fixture(autouse=True)
def _isolate_runtime_settings(monkeypatch: pytest.MonkeyPatch):
    for key in LEGACY_ENV_IMPORT_KEYS:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.upper(), raising=False)
    snapshot = {name: getattr(settings, name) for name in _RUNTIME_FIELDS}
    crypto.reset_crypto_caches()
    yield
    for name, value in snapshot.items():
        setattr(settings, name, value)
    crypto.reset_crypto_caches()


async def _config_row(session, key: str):
    return (await session.execute(select(Config).where(Config.key == key))).scalar_one_or_none()


async def _config_rows(session) -> dict[str, str]:
    rows = (await session.execute(select(Config))).scalars().all()
    return {row.key: row.value for row in rows}


# ── OIDC secret: write-only, encrypted, keep/clear semantics ────────────


async def test_oidc_secret_write_only_encrypted_keep_and_clear(session):
    service = SettingsService()
    out = await service.update_settings(
        {
            "oidc_enabled": True,
            "oidc_issuer_url": ISSUER,
            "oidc_client_id": CLIENT_ID,
            "oidc_client_secret": CLIENT_SECRET,
            "oidc_redirect_uri": REDIRECT_URI,
            "oidc_allowed_groups": "owners",
        },
        session=session,
    )
    assert out.oidc_enabled is True
    assert out.oidc_client_secret_set is True
    assert "oidc_client_secret" not in out.model_dump()
    assert "oidc_client_secret_set" in out.model_dump()
    assert CLIENT_SECRET not in out.model_dump_json()
    assert settings.oidc_configured is True

    row = await _config_row(session, "oidc_client_secret")
    assert row is not None
    assert row.value != CLIENT_SECRET
    assert CLIENT_SECRET not in row.value
    assert crypto.decrypt_token(row.value) == CLIENT_SECRET

    got = await service.get_settings(session=session)
    assert got.oidc_client_secret_set is True
    assert "oidc_client_secret" not in got.model_dump()
    assert CLIENT_SECRET not in got.model_dump_json()
    assert "oidc_client_secret" not in SettingsOut.model_fields

    # Blank string and omission keep the stored secret unchanged.
    original_ciphertext = row.value
    kept_blank = await service.update_settings({"oidc_client_secret": ""}, session=session)
    assert kept_blank.oidc_client_secret_set is True
    row_blank = await _config_row(session, "oidc_client_secret")
    assert row_blank.value == original_ciphertext

    kept_omitted = await service.update_settings(
        {"oidc_allowed_groups": "owners,admins"}, session=session
    )
    assert kept_omitted.oidc_client_secret_set is True
    assert (await _config_row(session, "oidc_client_secret")).value == original_ciphertext

    # Explicit null clears the secret (and never echoes it).
    cleared = await service.update_settings({"oidc_client_secret": None}, session=session)
    assert cleared.oidc_client_secret_set is False
    assert settings.oidc_client_secret == ""
    assert CLIENT_SECRET not in cleared.model_dump_json()
    row_cleared = await _config_row(session, "oidc_client_secret")
    assert row_cleared is not None
    assert row_cleared.value == ""
    got_cleared = await service.get_settings(session=session)
    assert got_cleared.oidc_client_secret_set is False
    assert CLIENT_SECRET not in got_cleared.model_dump_json()


async def test_oidc_secret_rotation_reencrypts_stored_secret(session):
    service = SettingsService()
    await service.update_settings(
        {
            "oidc_enabled": True,
            "oidc_issuer_url": ISSUER,
            "oidc_client_id": CLIENT_ID,
            "oidc_client_secret": CLIENT_SECRET,
            "oidc_redirect_uri": REDIRECT_URI,
        },
        session=session,
    )
    before = await _config_row(session, "oidc_client_secret")
    before_value = before.value
    assert crypto.decrypt_token(before_value) == CLIENT_SECRET

    new_key = "n" * 32
    success, _message, generated = await service.rotate_secret_key(new_key, session=session)
    assert success is True
    assert generated is None
    assert settings.secret_key == new_key
    after = await _config_row(session, "oidc_client_secret")
    assert after.value != before_value
    assert crypto.decrypt_token(after.value) == CLIENT_SECRET


# ── OIDC / runtime validation + fail-closed ─────────────────────────────


async def test_oidc_enabled_requires_core_fields_and_valid_urls(session):
    service = SettingsService()
    with pytest.raises(BadRequestError, match="OIDC requires"):
        await service.update_settings({"oidc_enabled": True}, session=session)
    with pytest.raises(BadRequestError):
        await service.update_settings(
            {
                "oidc_enabled": True,
                "oidc_issuer_url": "not-a-url",
                "oidc_client_id": CLIENT_ID,
                "oidc_redirect_uri": REDIRECT_URI,
            },
            session=session,
        )
    with pytest.raises(BadRequestError):
        await service.update_settings(
            {
                "oidc_enabled": True,
                "oidc_issuer_url": ISSUER,
                "oidc_client_id": CLIENT_ID,
                "oidc_redirect_uri": "ftp://bad.example.test/cb",
            },
            session=session,
        )
    # Failed validations happen before any DB write.
    assert await _config_rows(session) == {}


def test_settings_update_schema_bounds_and_bootstrap_removal():
    for payload in (
        {"sync_run_retention_days": 0},
        {"audit_log_retention_days": 0},
        {"retention_batch_size": 0},
        {"retention_batch_size": 10_001},
        {"ytmusic_explore_timeout_seconds": 0},
    ):
        with pytest.raises(ValidationError):
            SettingsUpdate(**payload)
    # Bootstrap logging keys are not in the update schema at all.
    assert "celery_log_level" not in SettingsUpdate.model_fields
    assert "log_format" not in SettingsUpdate.model_fields


async def test_oidc_partial_db_configuration_fails_closed(session):
    rows = [
        Config(key="oidc_enabled", value="true"),
        Config(key="oidc_issuer_url", value=ISSUER),
        # oidc_client_id / oidc_redirect_uri intentionally missing
    ]
    session.add_all(rows)
    await session.commit()
    fresh = Settings()
    fresh.load_overrides(await _config_rows(session))
    assert fresh.oidc_enabled is True
    assert fresh.oidc_configured is False


# ── Retention / timeout / plex: editable, persisted, restart metadata ──


async def test_runtime_settings_editable_persisted_with_restart_metadata(session):
    service = SettingsService()
    user_keys = set(user_config_keys())
    for key in (
        "history_retention_enabled",
        "sync_run_retention_days",
        "audit_log_retention_days",
        "retention_batch_size",
        "ytmusic_explore_timeout_seconds",
        "plex_client_id",
    ):
        assert key in user_keys
        assert key not in ENV_ONLY_CONFIG_KEYS

    out = await service.update_settings(
        {
            "history_retention_enabled": False,
            "sync_run_retention_days": 45,
            "audit_log_retention_days": 60,
            "retention_batch_size": 250,
            "ytmusic_explore_timeout_seconds": 12,
            "plex_client_id": "custom-plex-client",
        },
        session=session,
    )
    assert out.history_retention_enabled is False
    assert out.sync_run_retention_days == 45
    assert out.audit_log_retention_days == 60
    assert out.retention_batch_size == 250
    assert out.ytmusic_explore_timeout_seconds == 12
    assert out.plex_client_id == "custom-plex-client"
    assert out.restart_required == sorted(RESTART_REQUIRED_KEYS)
    assert set(out.restart_required) == {
        "history_retention_enabled",
        "sync_run_retention_days",
        "audit_log_retention_days",
        "retention_batch_size",
    }

    live_only = await service.update_settings(
        {"ytmusic_explore_timeout_seconds": 9, "plex_client_id": "plex-live-2"},
        session=session,
    )
    assert live_only.restart_required == []
    assert live_only.ytmusic_explore_timeout_seconds == 9
    assert live_only.plex_client_id == "plex-live-2"

    got = await service.get_settings(session=session)
    assert got.restart_required == []

    # Simulate a fresh process loading the persisted values from the DB.
    fresh = Settings()
    fresh.load_overrides(await service.get_overrides(session=session))
    assert fresh.history_retention_enabled is False
    assert fresh.sync_run_retention_days == 45
    assert fresh.audit_log_retention_days == 60
    assert fresh.retention_batch_size == 250
    assert fresh.ytmusic_explore_timeout_seconds == 9
    assert fresh.plex_client_id == "plex-live-2"


def test_worker_restart_loads_retention_settings_from_db(
    sync_db_factory, monkeypatch: pytest.MonkeyPatch
):
    with sync_db_factory() as db:
        db.add_all(
            [
                Config(key="history_retention_enabled", value="false"),
                Config(key="sync_run_retention_days", value="45"),
                Config(key="audit_log_retention_days", value="60"),
                Config(key="retention_batch_size", value="250"),
            ]
        )
        db.commit()
    monkeypatch.setattr("src.app.db.SessionLocal", sync_db_factory)

    fresh = Settings(secret_key="k" * 32)
    overrides = startup_mod.load_settings_overrides_sync(fresh)

    assert overrides is not None
    assert fresh.history_retention_enabled is False
    assert fresh.sync_run_retention_days == 45
    assert fresh.audit_log_retention_days == 60
    assert fresh.retention_batch_size == 250


async def test_plex_client_id_applies_live_from_config_row(
    session_factory, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(auth_router, "AsyncSessionLocal", session_factory)
    service = SettingsService()

    async with session_factory() as db:
        await service.update_settings({"plex_client_id": "client-first"}, session=db)
    assert await auth_router._get_client_id() == "client-first"

    async with session_factory() as db:
        await service.update_settings({"plex_client_id": "client-second"}, session=db)
    assert await auth_router._get_client_id() == "client-second"


# ── Env-only cleanup + one-time legacy env import ───────────────────────


def test_env_only_config_keys_are_bootstrap_only():
    assert (
        frozenset(
            {
                "celery_broker_url",
                "celery_result_backend",
                "celery_worker_concurrency",
                "db_pool_timeout_seconds",
                "db_statement_timeout_ms",
                "celery_log_level",
                "log_format",
                "ampy3_secret_wrap_key",
            }
        )
        == ENV_ONLY_CONFIG_KEYS
    )


async def test_bootstrap_keys_rejected_clearly():
    service = SettingsService()
    for key in sorted(ENV_ONLY_CONFIG_KEYS):
        with pytest.raises(BadRequestError, match="deployment-only"):
            await service.update_settings({key: "x"})


async def test_legacy_env_import_once_then_env_ignored(
    session_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.app.db as db_module

    monkeypatch.setattr(db_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(settings, "secret_key", MASTER)
    crypto.reset_crypto_caches()

    async with session_factory() as db:
        db.add_all(
            [
                Config(key="secret_key", value=MASTER),
                # Existing row must win over the legacy env value.
                Config(key="oidc_client_id", value="db-client-id"),
            ]
        )
        await db.commit()

    legacy_secret = "legacy-oidc-client-secret"
    monkeypatch.setenv("OIDC_ENABLED", "true")
    monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
    monkeypatch.setenv("OIDC_CLIENT_ID", "env-client-id")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", legacy_secret)
    monkeypatch.setenv("OIDC_REDIRECT_URI", REDIRECT_URI)
    monkeypatch.setenv("OIDC_ALLOWED_GROUPS", "owners,admins")
    monkeypatch.setenv("HISTORY_RETENTION_ENABLED", "false")
    monkeypatch.setenv("SYNC_RUN_RETENTION_DAYS", "45")
    monkeypatch.setenv("AUDIT_LOG_RETENTION_DAYS", "60")
    monkeypatch.setenv("RETENTION_BATCH_SIZE", "250")
    monkeypatch.setenv("YTMUSIC_EXPLORE_TIMEOUT_SECONDS", "17")
    monkeypatch.setenv("PLEX_CLIENT_ID", "env-plex-client")

    # Settings itself never reads the moved env keys live.
    assert Settings().history_retention_enabled is True
    assert Settings().oidc_enabled is False
    assert Settings().sync_run_retention_days == 365

    caplog.set_level(logging.WARNING)
    fresh = Settings()
    overrides = await startup_mod.load_settings_overrides_async(fresh)

    assert fresh.oidc_enabled is True
    assert fresh.oidc_configured is True
    assert fresh.oidc_client_id == "db-client-id"
    assert fresh.oidc_issuer_url == ISSUER
    assert fresh.oidc_redirect_uri == REDIRECT_URI
    assert fresh.oidc_allowed_groups == "owners,admins"
    assert fresh.oidc_client_secret == legacy_secret
    assert fresh.history_retention_enabled is False
    assert fresh.sync_run_retention_days == 45
    assert fresh.audit_log_retention_days == 60
    assert fresh.retention_batch_size == 250
    assert fresh.ytmusic_explore_timeout_seconds == 17
    assert fresh.plex_client_id == "env-plex-client"

    async with session_factory() as db:
        stored = await _config_rows(db)
    assert stored["oidc_client_id"] == "db-client-id"
    assert stored["oidc_client_secret"] != legacy_secret
    assert legacy_secret not in stored["oidc_client_secret"]
    assert crypto.decrypt_token(stored["oidc_client_secret"]) == legacy_secret
    assert stored["history_retention_enabled"] == "false"
    assert stored["sync_run_retention_days"] == "45"
    assert overrides["oidc_client_id"] == "db-client-id"
    assert overrides["oidc_client_secret"] == stored["oidc_client_secret"]

    # Startup warning names-only (never values/secrets).
    assert "OIDC_CLIENT_SECRET" in caplog.text
    assert legacy_secret not in caplog.text

    # Env changes after the one-time import are ignored.
    monkeypatch.setenv("SYNC_RUN_RETENTION_DAYS", "999")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "changed-env-secret")
    monkeypatch.setenv("PLEX_CLIENT_ID", "changed-env-client")
    fresh2 = Settings()
    assert fresh2.sync_run_retention_days == 365
    await startup_mod.load_settings_overrides_async(fresh2)
    async with session_factory() as db:
        stored_again = await _config_rows(db)
    assert stored_again["sync_run_retention_days"] == "45"
    assert stored_again["plex_client_id"] == "env-plex-client"
    assert stored_again["oidc_client_secret"] == stored["oidc_client_secret"]
    assert fresh2.sync_run_retention_days == 45
    assert fresh2.oidc_client_secret == legacy_secret
    assert fresh2.plex_client_id == "env-plex-client"


# ── HTTP route semantics: null clear, restart metadata, secret redaction ─


async def test_app_url_legacy_env_imports_once_normalized_and_ignored_after(
    session_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.app.db as db_module

    monkeypatch.setattr(db_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(settings, "secret_key", MASTER)
    crypto.reset_crypto_caches()

    # The live Settings env source never applies APP_URL; code default only.
    monkeypatch.setenv("APP_URL", "https://env.example.test/app/")
    assert Settings().app_url == "http://localhost:8000"

    caplog.set_level(logging.WARNING)
    fresh = Settings()
    await startup_mod.load_settings_overrides_async(fresh)

    # One-time import validates + origin-normalizes the legacy value.
    assert fresh.app_url == "https://env.example.test"
    async with session_factory() as db:
        stored = await _config_rows(db)
    assert stored["app_url"] == "https://env.example.test"

    # Warning names the deprecated variable only, never its value.
    assert "APP_URL" in caplog.text
    assert "env.example.test" not in caplog.text

    # Changing the environment later is ignored; the stored row wins.
    monkeypatch.setenv("APP_URL", "https://changed.example.test")
    fresh2 = Settings()
    assert fresh2.app_url == "http://localhost:8000"
    await startup_mod.load_settings_overrides_async(fresh2)
    assert fresh2.app_url == "https://env.example.test"
    async with session_factory() as db:
        assert (await _config_rows(db))["app_url"] == "https://env.example.test"


async def test_app_url_legacy_env_never_overrides_stored_row_and_invalid_is_skipped(
    session_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.app.db as db_module

    monkeypatch.setattr(db_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(settings, "secret_key", MASTER)
    crypto.reset_crypto_caches()

    async with session_factory() as db:
        db.add(Config(key="app_url", value="https://stored.example.test"))
        await db.commit()

    monkeypatch.setenv("APP_URL", "https://env.example.test")
    caplog.set_level(logging.WARNING)
    fresh = Settings()
    await startup_mod.load_settings_overrides_async(fresh)
    assert fresh.app_url == "https://stored.example.test"
    async with session_factory() as db:
        assert (await _config_rows(db))["app_url"] == "https://stored.example.test"

    # Invalid legacy env value is ignored with a names-only warning and does
    # not replace the stored row (validation matches the settings service).
    async with session_factory() as db:
        row = await _config_row(db, "app_url")
        assert row is not None
        await db.delete(row)
        await db.commit()
    caplog.clear()
    monkeypatch.setenv("APP_URL", "not-a-url")
    fresh_invalid = Settings()
    await startup_mod.load_settings_overrides_async(fresh_invalid)
    assert fresh_invalid.app_url == "http://localhost:8000"
    async with session_factory() as db:
        assert await _config_row(db, "app_url") is None
    assert "APP_URL" in caplog.text
    assert "not-a-url" not in caplog.text


async def test_put_settings_route_returns_restart_metadata_and_honors_null(
    session, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings_api, "log_event", AsyncMock())

    body = SettingsUpdate(
        oidc_enabled=True,
        oidc_issuer_url=ISSUER,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret=CLIENT_SECRET,
        oidc_redirect_uri=REDIRECT_URI,
    )
    out = await settings_api.put_settings(body, db=session, _user=None)
    assert out.oidc_client_secret_set is True
    assert CLIENT_SECRET not in out.model_dump_json()

    cleared = await settings_api.put_settings(
        SettingsUpdate(oidc_client_secret=None), db=session, _user=None
    )
    assert cleared.oidc_client_secret_set is False
    assert CLIENT_SECRET not in cleared.model_dump_json()

    retention = await settings_api.put_settings(
        SettingsUpdate(sync_run_retention_days=30), db=session, _user=None
    )
    assert retention.restart_required == ["sync_run_retention_days"]

    with pytest.raises(BadRequestError, match="deployment-only"):
        await settings_api.put_settings(
            SettingsUpdate(celery_log_level="debug"), db=session, _user=None
        )


def test_validation_errors_do_not_echo_secret_input():
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/settings")
    async def _settings(body: SettingsUpdate):
        return {"ok": True}

    secret = "s" * 5000  # exceeds oidc_client_secret max_length
    client = TestClient(app)
    response = client.post("/settings", json={"oidc_client_secret": secret})
    assert response.status_code == 422
    assert secret not in response.text
