"""Task 4: UI-owned runtime settings, env-only cleanup, restart metadata."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import delete, select

from src.app import startup as startup_mod
from src.app.api import settings as settings_api
from src.app.api.error_handlers import register_exception_handlers
from src.app.auth import router as auth_router
from src.app.constants import (
    ENV_ONLY_CONFIG_KEYS,
    LEGACY_ENV_IMPORT_KEYS,
    sensitive_config_keys,
)
from src.app.core.errors import BadRequestError
from src.app.models import Config
from src.app.schemas.settings import SettingsOut, SettingsUpdate
from src.app.services import crypto
from src.app.services import owner as owner_module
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
    "celery_log_level",
    "log_format",
    "celery_worker_concurrency",
    "db_pool_timeout_seconds",
    "db_statement_timeout_ms",
    "max_bulk_operations",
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
    assert out.values["oidc_enabled"] is True
    assert out.values["oidc_client_secret_set"] is True
    assert "oidc_client_secret" not in out.values
    assert "oidc_client_secret_set" in out.values
    assert CLIENT_SECRET not in repr(out.values)
    assert settings.oidc_configured is True

    row = await _config_row(session, "oidc_client_secret")
    assert row is not None
    assert row.value != CLIENT_SECRET
    assert CLIENT_SECRET not in row.value
    assert crypto.decrypt_token(row.value) == CLIENT_SECRET

    got = await service.get_settings(session=session)
    assert got.values["oidc_client_secret_set"] is True
    assert "oidc_client_secret" not in got.values
    assert CLIENT_SECRET not in repr(got.values)
    assert "oidc_client_secret" not in SettingsOut.model_fields

    # Blank string and omission keep the stored secret unchanged.
    original_ciphertext = row.value
    kept_blank = await service.update_settings({"oidc_client_secret": ""}, session=session)
    assert kept_blank.values["oidc_client_secret_set"] is True
    row_blank = await _config_row(session, "oidc_client_secret")
    assert row_blank.value == original_ciphertext

    kept_omitted = await service.update_settings(
        {"oidc_allowed_groups": "owners,admins"}, session=session
    )
    assert kept_omitted.values["oidc_client_secret_set"] is True
    assert (await _config_row(session, "oidc_client_secret")).value == original_ciphertext

    # Explicit null clears the secret (and never echoes it).
    cleared = await service.update_settings({"oidc_client_secret": None}, session=session)
    assert cleared.values["oidc_client_secret_set"] is False
    assert settings.oidc_client_secret == ""
    assert CLIENT_SECRET not in repr(cleared.values)
    row_cleared = await _config_row(session, "oidc_client_secret")
    assert row_cleared is not None
    assert row_cleared.value == ""
    got_cleared = await service.get_settings(session=session)
    assert got_cleared.values["oidc_client_secret_set"] is False
    assert CLIENT_SECRET not in repr(got_cleared.values)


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
        {"celery_worker_concurrency": 0},
        {"db_pool_timeout_seconds": 0},
        {"db_statement_timeout_ms": -1},
        {"max_bulk_operations": 0},
        {"max_bulk_operations": 1001},
        {"celery_log_level": "verbose"},
        {"log_format": "xml"},
    ):
        with pytest.raises(ValidationError):
            SettingsUpdate(**payload)
    # Moved startup-bound runtime keys are editable through the schema now,
    # with normalized lower-case log enums.
    assert "celery_log_level" in SettingsUpdate.model_fields
    assert "log_format" in SettingsUpdate.model_fields
    assert "celery_worker_concurrency" in SettingsUpdate.model_fields
    assert "db_pool_timeout_seconds" in SettingsUpdate.model_fields
    assert "db_statement_timeout_ms" in SettingsUpdate.model_fields
    normalized = SettingsUpdate(celery_log_level="WARNING", log_format="Console")
    assert normalized.celery_log_level == "warning"
    assert normalized.log_format == "console"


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
    assert out.values["history_retention_enabled"] is False
    assert out.values["sync_run_retention_days"] == 45
    assert out.values["audit_log_retention_days"] == 60
    assert out.values["retention_batch_size"] == 250
    assert out.values["ytmusic_explore_timeout_seconds"] == 12
    assert out.values["plex_client_id"] == "custom-plex-client"
    # Only submitted restart-bound keys are reported (not every key in the set).
    assert out.values["restart_required"] == sorted(
        {
            "history_retention_enabled",
            "sync_run_retention_days",
            "audit_log_retention_days",
            "retention_batch_size",
        }
    )
    assert set(out.values["restart_required"]) <= RESTART_REQUIRED_KEYS
    assert {
        "history_retention_enabled",
        "sync_run_retention_days",
        "audit_log_retention_days",
        "retention_batch_size",
    } <= RESTART_REQUIRED_KEYS

    live_only = await service.update_settings(
        {"ytmusic_explore_timeout_seconds": 9, "plex_client_id": "plex-live-2"},
        session=session,
    )
    assert live_only.values["restart_required"] == []
    assert live_only.values["ytmusic_explore_timeout_seconds"] == 9
    assert live_only.values["plex_client_id"] == "plex-live-2"

    got = await service.get_settings(session=session)
    assert got.values["restart_required"] == []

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
    monkeypatch.setattr(owner_module, "AsyncSessionLocal", session_factory)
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
                "database_host",
                "database_port",
                "database_name",
                "database_username",
                "database_password",
                "celery_broker_url",
                "celery_result_backend",
                "valkey_host",
                "valkey_port",
                "app_env",
                "debug",
                "ampy3_secret_wrap_key",
            }
        )
        == ENV_ONLY_CONFIG_KEYS
    )
    # Logging, concurrency, DB pool/statement timeouts are UI-owned now.
    assert not (
        {
            "celery_log_level",
            "log_format",
            "celery_worker_concurrency",
            "db_pool_timeout_seconds",
            "db_statement_timeout_ms",
            "max_bulk_operations",
        }
        & ENV_ONLY_CONFIG_KEYS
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
            SettingsUpdate(celery_broker_url="redis://db-broker:6379/0"),
            db=session,
            _user=None,
        )
    moved = await settings_api.put_settings(
        SettingsUpdate(celery_log_level="debug", celery_worker_concurrency=2),
        db=session,
        _user=None,
    )
    assert moved.celery_log_level == "debug"
    assert moved.celery_worker_concurrency == 2
    assert moved.restart_required == ["celery_log_level", "celery_worker_concurrency"]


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


# ── Task 13: all UI-owned keys filtered from env + one-time import ──────


async def test_moved_startup_bound_keys_ui_owned_persist_and_restart_metadata(session):
    service = SettingsService()
    user_keys = set(user_config_keys())
    for key in (
        "celery_log_level",
        "log_format",
        "celery_worker_concurrency",
        "db_pool_timeout_seconds",
        "db_statement_timeout_ms",
        "max_bulk_operations",
    ):
        assert key in user_keys
        assert key not in ENV_ONLY_CONFIG_KEYS

    out = await service.update_settings(
        {
            "celery_log_level": "WARNING",
            "log_format": "Console",
            "celery_worker_concurrency": 3,
            "db_pool_timeout_seconds": 12,
            "db_statement_timeout_ms": 0,
            "max_bulk_operations": 250,
        },
        session=session,
    )
    assert out.values["celery_log_level"] == "warning"
    assert out.values["log_format"] == "console"
    assert out.values["celery_worker_concurrency"] == 3
    assert out.values["db_pool_timeout_seconds"] == 12
    assert out.values["db_statement_timeout_ms"] == 0
    assert out.values["max_bulk_operations"] == 250
    assert out.values["restart_required"] == sorted(
        {
            "celery_log_level",
            "log_format",
            "celery_worker_concurrency",
            "db_pool_timeout_seconds",
            "db_statement_timeout_ms",
        }
    )

    fresh = Settings()
    fresh.load_overrides(await service.get_overrides(session=session))
    assert fresh.celery_log_level == "warning"
    assert fresh.log_format == "console"
    assert fresh.celery_worker_concurrency == 3
    assert fresh.db_pool_timeout_seconds == 12
    assert fresh.db_statement_timeout_ms == 0
    assert fresh.max_bulk_operations == 250


def test_all_ui_owned_env_vars_are_filtered_from_live_settings(monkeypatch):
    # Previously env-readable pre-existing keys must no longer be live config.
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("BEHIND_PROXY", "true")
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8")
    monkeypatch.setenv("SESSION_TTL_HOURS", "1")
    monkeypatch.setenv("SOURCE_PLAYLIST_CACHE_TTL_SECONDS", "1")
    monkeypatch.setenv("EXPLORE_CACHE_TTL_SECONDS", "1")
    monkeypatch.setenv("MAX_BULK_OPERATIONS", "1")
    monkeypatch.setenv("YT_DLP_TIMEOUT", "1")
    monkeypatch.setenv("YTMUSIC_AUTH", "env-ytmusic-auth")
    monkeypatch.setenv("PLEX_HOST", "http://env.example.test")
    monkeypatch.setenv("PLEX_TOKEN", "env-plex-token")
    monkeypatch.setenv("CELERY_LOG_LEVEL", "debug")
    monkeypatch.setenv("LOG_FORMAT", "console")
    monkeypatch.setenv("CELERY_WORKER_CONCURRENCY", "9")
    monkeypatch.setenv("DB_POOL_TIMEOUT_SECONDS", "7")
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "1234")
    monkeypatch.setenv("SECRET_KEY", "e" * 32)

    fresh = Settings()
    assert fresh.require_auth is False
    assert fresh.behind_proxy is False
    assert fresh.trusted_proxies == []
    assert fresh.session_ttl_hours == 168
    assert fresh.source_playlist_cache_ttl_seconds == 300
    assert fresh.explore_cache_ttl_seconds == 900
    assert fresh.max_bulk_operations == 100
    assert fresh.yt_dlp_timeout == 300
    assert fresh.ytmusic_auth == ""
    assert fresh.plex_host == ""
    assert fresh.plex_token == ""
    assert fresh.celery_log_level == "info"
    assert fresh.log_format == "json"
    assert fresh.celery_worker_concurrency == 1
    assert fresh.db_pool_timeout_seconds == 30
    assert fresh.db_statement_timeout_ms == 60_000
    assert fresh.secret_key == ""


async def test_pre_existing_ui_keys_legacy_env_import_once_and_ignored_after(
    session_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.app.db as db_module

    monkeypatch.setattr(db_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(settings, "secret_key", MASTER)
    crypto.reset_crypto_caches()

    async with session_factory() as db:
        db.add(Config(key="secret_key", value=MASTER))
        # Existing stored row wins over env.
        db.add(Config(key="session_ttl_hours", value="24"))
        await db.commit()

    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("BEHIND_PROXY", "true")
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8,192.168.1.1")
    monkeypatch.setenv("SESSION_TTL_HOURS", "48")
    monkeypatch.setenv("SOURCE_PLAYLIST_CACHE_TTL_SECONDS", "123")
    monkeypatch.setenv("EXPLORE_CACHE_TTL_SECONDS", "456")
    monkeypatch.setenv("MAX_BULK_OPERATIONS", "42")
    monkeypatch.setenv("YT_DLP_TIMEOUT", "77")
    monkeypatch.setenv("YTMUSIC_AUTH", "env-ytmusic-auth")
    monkeypatch.setenv("PLEX_HOST", "http://plex.example.test")
    monkeypatch.setenv("PLEX_TOKEN", "env-plex-token")
    monkeypatch.setenv("CELERY_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_FORMAT", "CONSOLE")
    monkeypatch.setenv("CELERY_WORKER_CONCURRENCY", "4")
    monkeypatch.setenv("DB_POOL_TIMEOUT_SECONDS", "11")
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "2222")

    caplog.set_level(logging.WARNING)
    fresh = Settings()
    overrides = await startup_mod.load_settings_overrides_async(fresh)

    assert fresh.require_auth is True
    assert fresh.behind_proxy is True
    assert fresh.trusted_proxies == ["10.0.0.0/8", "192.168.1.1"]
    assert fresh.session_ttl_hours == 24  # existing row wins
    assert fresh.source_playlist_cache_ttl_seconds == 123
    assert fresh.explore_cache_ttl_seconds == 456
    assert fresh.max_bulk_operations == 42
    assert fresh.yt_dlp_timeout == 77
    assert fresh.ytmusic_auth == "env-ytmusic-auth"
    assert fresh.plex_host == "http://plex.example.test"
    assert fresh.plex_token == "env-plex-token"
    assert fresh.celery_log_level == "debug"
    assert fresh.log_format == "console"
    assert fresh.celery_worker_concurrency == 4
    assert fresh.db_pool_timeout_seconds == 11
    assert fresh.db_statement_timeout_ms == 2222
    assert overrides["trusted_proxies"] == "10.0.0.0/8,192.168.1.1"

    async with session_factory() as db:
        stored = await _config_rows(db)
    assert stored["session_ttl_hours"] == "24"
    assert stored["trusted_proxies"] == "10.0.0.0/8,192.168.1.1"
    assert stored["require_auth"] == "true"
    assert stored["max_bulk_operations"] == "42"
    assert stored["celery_log_level"] == "debug"
    # Sensitive values are encrypted at rest, never plaintext.
    assert stored["ytmusic_auth"] != "env-ytmusic-auth"
    assert "env-ytmusic-auth" not in stored["ytmusic_auth"]
    assert crypto.decrypt_token(stored["ytmusic_auth"]) == "env-ytmusic-auth"
    assert stored["plex_token"] != "env-plex-token"
    assert crypto.decrypt_token(stored["plex_token"]) == "env-plex-token"

    # Names-only warning: variable names present, values absent.
    assert "PLEX_TOKEN" in caplog.text
    assert "env-plex-token" not in caplog.text
    assert "env-ytmusic-auth" not in caplog.text

    # Later env changes are ignored; stored rows remain authoritative.
    monkeypatch.setenv("REQUIRE_AUTH", "false")
    monkeypatch.setenv("PLEX_HOST", "http://changed.example.test")
    monkeypatch.setenv("CELERY_WORKER_CONCURRENCY", "99")
    fresh2 = Settings()
    assert fresh2.require_auth is False
    await startup_mod.load_settings_overrides_async(fresh2)
    async with session_factory() as db:
        stored2 = await _config_rows(db)
    assert stored2["require_auth"] == "true"
    assert stored2["plex_host"] == "http://plex.example.test"
    assert stored2["celery_worker_concurrency"] == "4"
    assert fresh2.require_auth is True
    assert fresh2.plex_host == "http://plex.example.test"
    assert fresh2.celery_worker_concurrency == 4


async def test_secret_key_env_is_ignored_and_never_auto_imported(
    session_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.app.db as db_module

    monkeypatch.setattr(db_module, "AsyncSessionLocal", session_factory)
    secret_env = "z" * 40
    monkeypatch.setenv("SECRET_KEY", secret_env)
    assert Settings().secret_key == ""

    caplog.set_level(logging.WARNING)
    fresh = Settings()
    overrides = await startup_mod.load_settings_overrides_async(fresh)
    # No config row was auto-created (setup wizard/token gate unchanged).
    assert "secret_key" not in overrides
    assert fresh.secret_key == ""
    async with session_factory() as db:
        assert await _config_row(db, "secret_key") is None
    assert "SECRET_KEY" in caplog.text
    assert secret_env not in caplog.text


async def test_invalid_legacy_env_value_is_skipped_with_names_only_warning(
    session_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.app.db as db_module

    monkeypatch.setattr(db_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setenv("TRUSTED_PROXIES", "not-a-cidr")
    monkeypatch.setenv("SESSION_TTL_HOURS", "not-a-number")
    caplog.set_level(logging.WARNING)
    fresh = Settings()
    await startup_mod.load_settings_overrides_async(fresh)
    assert fresh.trusted_proxies == []
    assert fresh.session_ttl_hours == 168
    async with session_factory() as db:
        assert await _config_row(db, "trusted_proxies") is None
        assert await _config_row(db, "session_ttl_hours") is None
    assert "TRUSTED_PROXIES" in caplog.text
    assert "SESSION_TTL_HOURS" in caplog.text
    assert "not-a-number" not in caplog.text


async def test_max_bulk_operations_applies_live_to_bulk_schedules_route(session):
    import httpx
    from fastapi import FastAPI

    from src.app.api import schedules as schedules_api
    from src.app.auth.dependencies import CurrentUser, get_current_user
    from src.app.db import get_async_session

    service = SettingsService()
    await service.update_settings({"max_bulk_operations": 2}, session=session)

    # Exercise the real /schedules bulk router: the router-level
    # apply_bulk_limit dependency must bind the live limit before the body is
    # validated. Without that dependency the 3-id body would reach the handler.
    app = FastAPI()
    app.include_router(schedules_api.router, prefix="/api/v1")

    async def _session_override():
        yield session

    app.dependency_overrides[get_async_session] = _session_override
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(plex_user_id="local")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post("/api/v1/schedules/bulk/delete", json={"ids": [1, 2, 3]})

    assert response.status_code == 422
    assert "At most 2 schedule IDs" in response.text


async def test_reconfigure_engines_async_rebuilds_with_stored_db_timeouts(monkeypatch):
    from types import SimpleNamespace

    import src.app.db as dbmod

    class FakeAsyncEngine:
        def __init__(self) -> None:
            self.disposed = False
            self.sync_engine = SimpleNamespace(dispose=lambda: None)

        async def dispose(self) -> None:
            self.disposed = True

    class FakeSyncEngine:
        def __init__(self) -> None:
            self.disposed = False

        def dispose(self) -> None:
            self.disposed = True

    old_async = FakeAsyncEngine()
    old_sync = FakeSyncEngine()
    new_async = FakeAsyncEngine()
    new_sync = FakeSyncEngine()
    new_async_factory = object()
    new_sync_factory = object()
    # The engines and session factories are lazy proxies swapped in place, so
    # resolve the old inner objects first: those are what reconfigure disposes.
    async_engine = dbmod._Lazy(lambda: old_async)
    sync_engine = dbmod._Lazy(lambda: old_sync)
    async_factory = dbmod._Lazy(object)
    sync_factory = dbmod._Lazy(object)
    async_engine._resolve()
    sync_engine._resolve()
    monkeypatch.setattr(dbmod, "async_engine", async_engine)
    monkeypatch.setattr(dbmod, "sync_engine", sync_engine)
    monkeypatch.setattr(dbmod, "AsyncSessionLocal", async_factory)
    monkeypatch.setattr(dbmod, "SessionLocal", sync_factory)
    monkeypatch.setattr(dbmod, "_build_async_engine", lambda: new_async)
    monkeypatch.setattr(dbmod, "_build_sync_engine", lambda: new_sync)
    monkeypatch.setattr(dbmod, "_async_session_factory", lambda: new_async_factory)
    monkeypatch.setattr(dbmod, "_sync_session_factory", lambda: new_sync_factory)
    monkeypatch.setattr(dbmod, "_ENGINE_SETTINGS", (30, 60_000))
    monkeypatch.setattr(settings, "db_pool_timeout_seconds", 7)
    monkeypatch.setattr(settings, "db_statement_timeout_ms", 1234)

    assert await dbmod.reconfigure_engines_async() is True
    assert old_async.disposed is True
    assert old_sync.disposed is True
    assert async_engine._resolve() is new_async
    assert sync_engine._resolve() is new_sync
    assert async_factory._resolve() is new_async_factory
    assert sync_factory._resolve() is new_sync_factory
    assert dbmod._ENGINE_SETTINGS == (7, 1234)
    assert dbmod._ENGINE_SETTINGS == (7, 1234)

    # Unchanged settings are a no-op (no fresh engines built).
    assert await dbmod.reconfigure_engines_async() is False


def test_worker_init_applies_ui_owned_logging_and_concurrency(monkeypatch):
    from types import SimpleNamespace

    from src.app.worker import app as worker_app
    from src.app.worker import recovery

    events: list[dict[str, object]] = []
    monkeypatch.setattr(worker_app, "_load_db_settings_overrides", lambda: False)
    monkeypatch.setattr(worker_app, "_validate_startup", lambda cfg: None)
    monkeypatch.setattr(worker_app, "setup_logging", lambda **kw: events.append(kw))
    monkeypatch.setattr(recovery, "reap_orphaned_runs_safely", lambda: None)
    monkeypatch.setattr(settings, "celery_log_level", "warning")
    monkeypatch.setattr(settings, "log_format", "console")
    monkeypatch.setattr(settings, "celery_worker_concurrency", 4)
    monkeypatch.setattr(worker_app, "_BOOTSTRAP_WORKER_CONCURRENCY", 1)
    original_conf = worker_app.celery_app.conf.worker_concurrency
    try:
        sender = SimpleNamespace(concurrency=1)
        worker_app._on_worker_init(sender=sender)
        assert sender.concurrency == 4
        assert worker_app.celery_app.conf.worker_concurrency == 4
        assert events == [{"level": "warning", "log_format": "console"}]

        # An explicit CLI --concurrency override is not clobbered.
        cli_sender = SimpleNamespace(concurrency=2)
        worker_app._on_worker_init(sender=cli_sender)
        assert cli_sender.concurrency == 2
    finally:
        worker_app.celery_app.conf.worker_concurrency = original_conf
