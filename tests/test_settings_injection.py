"""SettingsService binds to an injected settings snapshot (EAB-43)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.app.services.settings_service import SettingsService, get_settings_service
from src.app.settings import Settings, SettingsSnapshot, settings_snapshot
from src.app.settings import settings as process_settings
from src.app.settings_deps import get_settings


def test_service_defaults_to_the_process_singleton():
    assert SettingsService()._settings is process_settings


def test_composition_root_keeps_one_service():
    assert get_settings_service() is get_settings_service()


def test_snapshot_reads_the_injected_snapshot():
    fresh = Settings()
    fresh.yt_dlp_timeout = 42
    snapshot = SettingsService(fresh)._build_settings_snapshot({})
    assert snapshot.values["yt_dlp_timeout"] == 42
    assert snapshot.values["yt_dlp_timeout"] != process_settings.yt_dlp_timeout


async def test_update_settings_mutates_only_the_injected_snapshot(session):
    fresh = Settings()
    service = SettingsService(fresh)
    before = process_settings.max_bulk_operations
    new_value = before + 1

    await service.update_settings({"max_bulk_operations": new_value}, session=session)

    assert fresh.max_bulk_operations == new_value
    assert process_settings.max_bulk_operations == before


async def test_get_settings_reads_persisted_rows_into_the_injected_snapshot(session):
    fresh = Settings()
    service = SettingsService(fresh)
    await service.update_settings({"session_ttl_hours": 24}, session=session)

    other = Settings()
    snapshot = await SettingsService(other).get_settings(session=session)
    assert snapshot.values["session_ttl_hours"] == 24
    # The read model does not leak into the process singleton.
    assert process_settings.session_ttl_hours != 24


def test_app_state_snapshot_is_immutable_and_versioned() -> None:
    snapshot = settings_snapshot()
    assert isinstance(snapshot, SettingsSnapshot)
    assert snapshot.version == process_settings.settings_version
    assert snapshot.secret_key == process_settings.secret_key
    with pytest.raises(AttributeError, match="immutable"):
        snapshot.secret_key = "mutated"  # type: ignore[misc]


def test_load_overrides_bumps_the_snapshot_version() -> None:
    fresh = Settings()
    before = fresh.settings_version
    fresh.load_overrides({})
    assert fresh.settings_version == before + 1
    assert SettingsSnapshot(fresh).version == before + 1


def test_get_settings_dependency_reads_app_state() -> None:
    snapshot = SettingsSnapshot(process_settings, version=7)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=snapshot)))
    assert get_settings(request) is snapshot  # type: ignore[arg-type]


def test_get_settings_falls_back_without_app_state() -> None:
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    snapshot = get_settings(request)  # type: ignore[arg-type]
    assert isinstance(snapshot, SettingsSnapshot)
    assert snapshot.database_host == process_settings.database_host


def test_bare_app_route_before_lifespan_uses_fallback() -> None:
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/probe")
    def probe(settings=Depends(get_settings)):  # noqa: B008 - mirrors real routers
        return {"host": settings.database_host, "version": settings.version}

    response = TestClient(app).get("/probe")
    assert response.status_code == 200
    assert response.json()["host"] == process_settings.database_host


def test_snapshot_refresh_re_captures_the_override_revision() -> None:
    fresh = Settings()
    snapshot = SettingsSnapshot(fresh)
    assert snapshot.version == fresh.settings_version
    fresh.note_overrides_applied()
    # Reads are live, but the captured version lags until refresh().
    assert snapshot.version != fresh.settings_version
    assert snapshot.refresh().version == fresh.settings_version


def test_current_settings_defaults_to_the_process_view() -> None:
    from src.app.settings_context import current_settings

    assert current_settings().database_host == process_settings.database_host


def test_settings_scope_isolates_and_restores() -> None:
    from src.app.settings_context import current_settings, settings_scope, settings_source

    fresh = Settings()
    fresh.yt_dlp_timeout = 4321
    with settings_scope(fresh):
        assert current_settings().yt_dlp_timeout == 4321
        assert settings_source() is fresh
    assert current_settings().yt_dlp_timeout == process_settings.yt_dlp_timeout


def test_nested_settings_scopes_restore_the_outer_view() -> None:
    from src.app.settings_context import current_settings, settings_scope

    outer = Settings()
    outer.yt_dlp_timeout = 10
    inner = Settings()
    inner.yt_dlp_timeout = 20
    with settings_scope(outer):
        with settings_scope(inner):
            assert current_settings().yt_dlp_timeout == 20
        assert current_settings().yt_dlp_timeout == 10


async def test_settings_scope_is_task_local() -> None:
    import asyncio

    from src.app.settings_context import current_settings, settings_scope

    fresh = Settings()
    fresh.yt_dlp_timeout = 111
    with settings_scope(fresh):

        async def child() -> None:
            assert current_settings().yt_dlp_timeout == 111
            other = Settings()
            other.yt_dlp_timeout = 222
            with settings_scope(other):
                assert current_settings().yt_dlp_timeout == 222
            assert current_settings().yt_dlp_timeout == 111

        await asyncio.create_task(child())
        assert current_settings().yt_dlp_timeout == 111


def test_request_middleware_binds_the_app_settings() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.app.core.http_middleware import SettingsContextMiddleware
    from src.app.settings_context import current_settings

    app = FastAPI()
    app.add_middleware(SettingsContextMiddleware)
    fresh = Settings()
    fresh.yt_dlp_timeout = 777
    app.state.settings = SettingsSnapshot(fresh)

    @app.get("/probe")
    def probe() -> dict[str, int]:
        return {"timeout": current_settings().yt_dlp_timeout}

    response = TestClient(app).get("/probe")
    assert response.status_code == 200
    assert response.json()["timeout"] == 777


def test_celery_tasks_run_inside_a_settings_scope(monkeypatch) -> None:
    from src.app import settings_context
    from src.app.worker.app import SettingsScopedTask, celery_app

    assert issubclass(celery_app.Task, SettingsScopedTask)

    @celery_app.task(name="tests.settings_scope_probe")
    def probe() -> int:
        return settings_context.current_settings().yt_dlp_timeout

    binds: list[int] = []
    original_bind = settings_context.bind_settings

    def recording_bind(source=None):
        token = original_bind(source)
        binds.append(settings_context.current_settings().yt_dlp_timeout)
        return token

    monkeypatch.setattr(settings_context, "bind_settings", recording_bind)

    fresh = Settings()
    fresh.yt_dlp_timeout = 999
    with settings_context.settings_scope(fresh):
        before = len(binds)
        assert probe() == 999
        # The task opened its own scope: an implementation that only read the
        # caller's scope would leave the bind count unchanged.
        assert len(binds) == before + 1

    other = Settings()
    other.yt_dlp_timeout = 888
    with settings_context.settings_scope(other):
        before = len(binds)
        assert probe() == 888
        assert len(binds) == before + 1
    # The task scope never leaks into the surrounding context.
    assert settings_context.current_settings().yt_dlp_timeout == process_settings.yt_dlp_timeout


def test_settings_service_defaults_to_the_scoped_source() -> None:
    from src.app.settings_context import settings_scope

    fresh = Settings()
    with settings_scope(fresh):
        assert SettingsService()._settings is fresh


def test_settings_source_follows_a_replaced_process_settings(monkeypatch) -> None:
    from src.app.settings_context import current_settings, settings_source

    fresh = Settings()
    fresh.yt_dlp_timeout = 5555
    monkeypatch.setattr("src.app.settings.settings", fresh)

    assert settings_source() is fresh
    assert current_settings().yt_dlp_timeout == 5555
