"""SettingsService binds to an injected settings snapshot (EAB-43)."""

from __future__ import annotations

from src.app.services.settings_service import SettingsService, get_settings_service
from src.app.settings import Settings
from src.app.settings import settings as process_settings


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
