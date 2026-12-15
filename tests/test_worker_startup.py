"""Tests for the Celery worker's fail-closed startup validation.

The worker does not run the FastAPI lifespan, so it re-implements the
secret-key gate after loading DB-backed settings. These tests pin the
tri-state contract: ``configured=True`` blocks without a usable key, while
``False``/``None`` (fresh install or unknown DB state) allow boot.
"""

import pytest

from src.app.core.startup import validate_worker_startup
from src.app.settings import Settings


def _settings(**overrides):
    values = {
        "_env_file": None,
        "app_env": "production",
        "require_auth": False,
        "secret_key": "",
        "database_username": "test",
        "database_password": "test",
    }
    values.update(overrides)
    return Settings(**values)


def test_configured_worker_without_secret_key_fails():
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        validate_worker_startup(True, _settings())


def test_unconfigured_or_unknown_state_may_boot():
    validate_worker_startup(False, _settings())
    validate_worker_startup(None, _settings())


def test_configured_worker_with_usable_secret_key_passes():
    validate_worker_startup(True, _settings(secret_key="k" * 32))


def test_configured_worker_rejects_short_secret_key():
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        validate_worker_startup(True, _settings(secret_key="short"))


def _patch_worker_init(monkeypatch, *, configured, upgrade):
    """Stub the DB/logging/reap seams of ``_on_worker_init``; return events."""
    from src.app.worker import app as worker_app
    from src.app.worker import recovery

    events: list[str] = []
    monkeypatch.setattr(worker_app, "_load_db_settings_overrides", lambda: configured)
    monkeypatch.setattr(worker_app, "_validate_startup", lambda cfg: events.append("validate"))
    monkeypatch.setattr(worker_app, "setup_logging", lambda **kw: events.append("logging"))
    monkeypatch.setattr(recovery, "reap_orphaned_runs_safely", lambda: events.append("reap"))
    monkeypatch.setattr("src.app.db.upgrade_to_head", upgrade)
    return worker_app, events


def test_worker_init_upgrades_configured_instance_under_lock(monkeypatch):
    async def _upgrade():
        events.append("upgrade")

    worker_app, events = _patch_worker_init(monkeypatch, configured=True, upgrade=_upgrade)
    worker_app._on_worker_init()
    assert events == ["validate", "upgrade", "logging", "reap"]


@pytest.mark.parametrize("configured", [False, None])
def test_worker_init_skips_upgrade_when_not_configured(monkeypatch, configured):
    async def _upgrade():
        events.append("upgrade")

    worker_app, events = _patch_worker_init(monkeypatch, configured=configured, upgrade=_upgrade)
    worker_app._on_worker_init()
    assert events == ["validate", "logging", "reap"]


def test_worker_init_fails_closed_when_upgrade_fails(monkeypatch):
    async def _upgrade():
        raise RuntimeError("synthetic migration failure")

    worker_app, events = _patch_worker_init(monkeypatch, configured=True, upgrade=_upgrade)
    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        worker_app._on_worker_init()
    assert events == ["validate"]
