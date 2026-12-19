"""Settings parity ratchet: registry, Settings, schemas and the service read model.

Every expectation derives from one of the declarations (the static key tuple
plus factory metadata, the Settings model, the SettingsUpdate/SettingsOut
schemas or the SettingsService snapshot), never from a copied literal, so
drift on either side fails here instead of silently diverging the UI
metadata from the request-time contract.
"""

from __future__ import annotations

import pytest

import src.app.core.targets  # noqa: F401 - trigger factory registration
from src.app.constants import (
    ENV_ONLY_CONFIG_KEYS,
    STATIC_USER_CONFIG_KEYS,
    sensitive_config_keys,
    ui_owned_config_keys,
)
from src.app.core.targets.registry import TargetRegistry
from src.app.schemas.settings import SettingsOut, SettingsUpdate
from src.app.services.settings_service import SettingsService, user_config_keys
from src.app.settings import Settings

#: Settings fields that are deliberately neither UI-owned nor deployment-only:
#: the fail-closed marker populated by load_overrides(), excluded from
#: serialization and read only by the startup gate.
_INTERNAL_SETTINGS_FIELDS = frozenset({"failed_decryptions"})

#: Registry keys with a dedicated write path instead of the generic update:
#: the master key is changed only through the rotate-secret-key endpoint.
_DEDICATED_WRITE_PATHS = frozenset({"secret_key"})

_CONSTRAINT_ATTRS = ("ge", "gt", "le", "lt")


def _env_names(key: str) -> set[str]:
    """Every env spelling pydantic-settings may accept for *key*.

    Derived from the field metadata instead of assuming key.upper():
    validation aliases (for example DATABASE_USERNAME) and AliasChoices
    are real env names, and a runtime key leaking through one of them
    must fail the filter ratchet too.
    """
    field = Settings.model_fields[key]
    names = {key, key.upper()}
    for alias in (field.alias, field.validation_alias):
        if isinstance(alias, str):
            names.update((alias, alias.upper()))
        elif alias is not None:
            for choice in getattr(alias, "choices", ()):
                if isinstance(choice, str):
                    names.update((choice, choice.upper()))
    return names


def _factory_keys() -> set[str]:
    keys: set[str] = set()
    for target in TargetRegistry.list_target_metadata():
        keys.update(target["required_keys"])
        keys.update(field["key"] for field in target["config_fields"])
    return keys


def _bounds(info: object) -> dict[str, int]:
    found: dict[str, int] = {}
    for metadata in getattr(info, "metadata", ()):
        for name in _CONSTRAINT_ATTRS:
            value = getattr(metadata, name, None)
            if value is not None:
                found[name] = value
    return found


def test_registry_is_static_keys_plus_factory_keys() -> None:
    assert set(user_config_keys()) == set(STATIC_USER_CONFIG_KEYS) | _factory_keys()
    assert set(user_config_keys()) == set(ui_owned_config_keys())


def test_registry_keys_are_settings_fields() -> None:
    for key in user_config_keys():
        assert key in Settings.model_fields, key


def test_settings_fields_are_registry_env_only_or_internal() -> None:
    documented = (
        set(user_config_keys()) | set(ENV_ONLY_CONFIG_KEYS) | set(_INTERNAL_SETTINGS_FIELDS)
    )
    assert set(Settings.model_fields) - documented == set()


def test_env_only_keys_are_never_runtime_writable() -> None:
    assert set(ENV_ONLY_CONFIG_KEYS).isdisjoint(user_config_keys())


def test_update_schema_covers_the_registry_except_dedicated_paths() -> None:
    missing = set(user_config_keys()) - set(SettingsUpdate.model_fields)
    assert missing == set(_DEDICATED_WRITE_PATHS)


def test_out_schema_projects_sensitive_keys_as_set_booleans() -> None:
    sensitive = sensitive_config_keys()
    for key in user_config_keys():
        if key in _DEDICATED_WRITE_PATHS:
            # The master key is never returned, only its presence marker.
            assert key not in SettingsOut.model_fields, key
            assert f"{key}_set" in SettingsOut.model_fields, key
        elif key in sensitive:
            assert key not in SettingsOut.model_fields, key
            assert f"{key}_set" in SettingsOut.model_fields, key
        else:
            assert key in SettingsOut.model_fields, key


def test_update_bounds_match_settings_constraints() -> None:
    for key in set(Settings.model_fields) & set(SettingsUpdate.model_fields):
        assert _bounds(SettingsUpdate.model_fields[key]) == _bounds(Settings.model_fields[key]), key


def test_service_snapshot_defaults_match_settings_defaults() -> None:
    fresh = Settings()
    snapshot = SettingsService(fresh)._build_settings_snapshot({})
    assert snapshot.values["restart_required"] == []
    for key, value in snapshot.values.items():
        if key == "restart_required":
            continue
        if key.endswith("_set") and key[:-4] in type(fresh).model_fields:
            assert value == bool(getattr(fresh, key[:-4])), key
        elif key in type(fresh).model_fields:
            assert value == getattr(fresh, key), key
        else:  # pragma: no cover - a snapshot key with no Settings field is drift
            raise AssertionError(f"snapshot key {key!r} has no Settings field")


def test_runtime_env_is_filtered_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = Settings()
    for key in user_config_keys():
        for name in _env_names(key):
            monkeypatch.setenv(name, "sentinel")
    fresh = Settings()
    for key in user_config_keys():
        if key in type(fresh).model_fields:
            assert getattr(fresh, key) == getattr(defaults, key), key


def test_failed_decryptions_stays_internal() -> None:
    assert set(Settings.model_fields) >= _INTERNAL_SETTINGS_FIELDS
    assert Settings.model_fields["failed_decryptions"].exclude is True
