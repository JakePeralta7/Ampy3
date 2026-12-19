"""Factory-metadata projections into settings (Task 2).

Settings key lists, sensitive-key handling, and the settings-out payload
are derived from the registered target factories instead of hand-kept
per-target lists. These tests pin that derivation for the shipped
targets and prove a newly registered (fake) factory gains a full
settings surface with zero settings/frontend edits.
"""

from contextlib import contextmanager

import pytest


def _real_metadata():
    import src.app.core.targets  # noqa: F401 — trigger registrations
    from src.app.core.targets.registry import TargetRegistry

    return TargetRegistry.list_target_metadata(), TargetRegistry


def test_metadata_payload_matches_factory_declarations():
    metadata, registry = _real_metadata()

    assert {entry["id"] for entry in metadata} == set(registry.ids())
    for entry in metadata:
        factory_class = registry.get_factory_class(entry["id"])
        assert factory_class is not None
        assert entry["required_keys"] == factory_class.REQUIRED_KEYS
        assert entry["sensitive_keys"] == [
            key for key in factory_class.REQUIRED_KEYS if key in factory_class.SENSITIVE_KEYS
        ]
        fields = entry["config_fields"]
        assert [field["key"] for field in fields] == factory_class.REQUIRED_KEYS
        for field in fields:
            assert field["sensitive"] is (field["key"] in factory_class.SENSITIVE_KEYS)
            if field["sensitive"]:
                assert field["type"] == "password"
            assert field["label"]


async def test_list_sync_targets_serves_metadata_payload():
    from src.app.services import list_sync_targets

    targets = await list_sync_targets()
    by_id = {target["id"]: target for target in targets}

    assert set(by_id) == {"Plex", "Jellyfin"}
    assert by_id["Plex"]["display_name"] == "Plex Media Server"
    assert by_id["Plex"]["required_keys"] == ["plex_host", "plex_token"]
    assert by_id["Jellyfin"]["sensitive_keys"] == ["jellyfin_api_key"]
    # Payload carries key names/metadata only — never config values.
    for target in targets:
        assert set(target["config_fields"][0]) == {
            "key",
            "label",
            "type",
            "placeholder",
            "hint",
            "sensitive",
            "required",
        }


def test_user_config_keys_equal_factory_metadata_plus_static():
    from src.app.services.settings_service import _STATIC_USER_CONFIG_KEYS, user_config_keys

    metadata, _registry = _real_metadata()
    factory_keys = {key for entry in metadata for key in entry["required_keys"]}

    assert set(user_config_keys()) == factory_keys | set(_STATIC_USER_CONFIG_KEYS)


def test_sensitive_keys_include_factory_sensitive_keys():
    from src.app.constants import SENSITIVE_CONFIG_KEYS, sensitive_config_keys

    metadata, _registry = _real_metadata()
    factory_sensitive = {key for entry in metadata for key in entry["sensitive_keys"]}

    assert factory_sensitive
    assert factory_sensitive <= sensitive_config_keys()
    assert factory_sensitive <= SENSITIVE_CONFIG_KEYS


def test_build_settings_out_projects_target_fields_without_secrets():
    from src.app.api.presenters.settings import settings_out
    from src.app.services.settings_service import SettingsService

    out = settings_out(
        SettingsService()._build_settings_snapshot(
            {
                "plex_host": "http://plex.example:32400",
                "plex_token": "ciphertext-at-rest",
                "jellyfin_server_url": "http://jellyfin.example:8096",
                "jellyfin_api_key": "ciphertext-at-rest",
                "jellyfin_user_id": "user-1",
            }
        )
    )
    dumped = out.model_dump()

    assert out.plex_host == "http://plex.example:32400"
    assert out.plex_token_set is True
    assert out.jellyfin_server_url == "http://jellyfin.example:8096"
    assert out.jellyfin_api_key_set is True
    assert out.jellyfin_user_id == "user-1"
    # Sensitive values never leave the server: only <key>_set booleans.
    assert "plex_token" not in dumped
    assert "jellyfin_api_key" not in dumped
    assert "ciphertext-at-rest" not in dumped.values()


def test_fake_factory_gains_settings_surface_without_edits():
    """A registry-double factory flows through every settings projection.

    The fake target declares only REQUIRED_KEYS/SENSITIVE_KEYS (no
    CONFIG_FIELDS): labels/types are synthesized, its keys join the
    user-config and sensitive sets, the settings-out payload gains its
    fields, update validation accepts its keys, and a Settings instance
    carries its values — all with no settings/frontend code edits.
    """
    import src.app.core.targets  # noqa: F401
    from src.app.core.targets.base import BaseTarget
    from src.app.core.targets.factory import TargetFactory, target_factory
    from src.app.core.targets.registry import TargetRegistry
    from src.app.services.settings_service import SettingsService, _validate_updates_before_commit

    snapshot = (
        dict(TargetRegistry._items),
        dict(TargetRegistry._factories),
        dict(TargetRegistry._factory_classes),
    )

    class _FakeTarget(BaseTarget):
        target_id = "FakeTarget"
        display_name = "Fake Target"

    try:

        @target_factory("FakeTarget", "Fake Target")
        class _FakeFactory(TargetFactory):
            REQUIRED_KEYS = ["fake_host", "fake_token"]
            SENSITIVE_KEYS = {"fake_token"}
            target_class = _FakeTarget

        # Metadata payload: synthesized presentation metadata.
        entry = next(e for e in TargetRegistry.list_target_metadata() if e["id"] == "FakeTarget")
        assert entry["required_keys"] == ["fake_host", "fake_token"]
        assert entry["sensitive_keys"] == ["fake_token"]
        fields = {field["key"]: field for field in entry["config_fields"]}
        assert fields["fake_host"] == {
            "key": "fake_host",
            "label": "Fake Host",
            "type": "text",
            "placeholder": "",
            "hint": "",
            "sensitive": False,
            "required": True,
        }
        assert fields["fake_token"]["type"] == "password"
        assert fields["fake_token"]["sensitive"] is True

        # Settings-service key derivation picks the fake keys up.
        from src.app.constants import sensitive_config_keys
        from src.app.services.settings_service import user_config_keys

        assert {"fake_host", "fake_token"} <= set(user_config_keys())
        assert "fake_token" in sensitive_config_keys()
        _validate_updates_before_commit({"fake_host": "http://fake.example", "fake_token": "tok"})

        # Settings-out projection gains the fake fields, secret-free.
        from src.app.api.presenters.settings import settings_out

        out = settings_out(
            SettingsService()._build_settings_snapshot(
                {"fake_host": "http://fake.example", "fake_token": "ciphertext-at-rest"}
            )
        )
        assert out.fake_host == "http://fake.example"
        assert out.fake_token_set is True
        assert "fake_token" not in out.model_dump()

        # A Settings instance carries runtime-registered target values,
        # decrypting sensitive ones like first-class fields.
        from src.app.services.crypto import encrypt_token_with_key, reset_crypto_caches
        from src.app.settings import Settings
        from src.app.settings import settings as global_settings

        master = "m" * 32
        original_secret = global_settings.secret_key
        try:
            # decrypt_token reads the process-wide settings key (with a
            # cached Fernet); align it, then restore it afterwards.
            global_settings.secret_key = master
            reset_crypto_caches()
            instance = Settings()
            instance.load_overrides(
                {
                    "fake_host": "http://fake.example",
                    "fake_token": encrypt_token_with_key("fake-secret", master),
                }
            )
            assert instance.fake_host == "http://fake.example"
            assert instance.fake_token == "fake-secret"
        finally:
            global_settings.secret_key = original_secret
            reset_crypto_caches()
    finally:
        TargetRegistry._items.clear()
        TargetRegistry._items.update(snapshot[0])
        TargetRegistry._factories.clear()
        TargetRegistry._factories.update(snapshot[1])
        TargetRegistry._factory_classes.clear()
        TargetRegistry._factory_classes.update(snapshot[2])


@contextmanager
def _fake_factory():
    """Register the fake target factory, restoring the registry after."""
    import src.app.core.targets  # noqa: F401
    from src.app.core.targets.base import BaseTarget
    from src.app.core.targets.factory import TargetFactory, target_factory
    from src.app.core.targets.registry import TargetRegistry

    snapshot = (
        dict(TargetRegistry._items),
        dict(TargetRegistry._factories),
        dict(TargetRegistry._factory_classes),
    )

    class _FakeTarget(BaseTarget):
        target_id = "FakeTarget"
        display_name = "Fake Target"

    try:

        @target_factory("FakeTarget", "Fake Target")
        class _FakeFactory(TargetFactory):
            REQUIRED_KEYS = ["fake_host", "fake_token"]
            SENSITIVE_KEYS = {"fake_token"}
            target_class = _FakeTarget

        yield TargetRegistry
    finally:
        TargetRegistry._items.clear()
        TargetRegistry._items.update(snapshot[0])
        TargetRegistry._factories.clear()
        TargetRegistry._factories.update(snapshot[1])
        TargetRegistry._factory_classes.clear()
        TargetRegistry._factory_classes.update(snapshot[2])


def test_fingerprint_keys_derived_from_factories():
    from src.app.services.config_fingerprint import (
        TARGET_FINGERPRINT_KEYS,
        _fingerprint_for_rows,
        target_fingerprint_keys,
    )

    metadata, _registry = _real_metadata()
    expected = {key for entry in metadata for key in entry["required_keys"]} | {"secret_key"}

    assert set(TARGET_FINGERPRINT_KEYS) == expected
    assert set(target_fingerprint_keys()) == expected

    with _fake_factory():
        assert {"fake_host", "fake_token"} <= set(target_fingerprint_keys())
        # A fake target's config change churns the fingerprint end-to-end.
        assert _fingerprint_for_rows([("fake_host", "a")]) != _fingerprint_for_rows(
            [("fake_host", "b")]
        )
        assert _fingerprint_for_rows([("fake_host", "a")]) != _fingerprint_for_rows([])


def test_settings_update_schema_layer_accepts_runtime_factory_keys():
    """The HTTP schema layer must not drop runtime-registered factories.

    The route consumes the static SettingsUpdate class (built at import);
    its extra-allow passthrough carries fake keys to the service layer,
    while build_settings_update_model() gives them typed fields.
    """
    from pydantic import ValidationError

    from src.app.core.errors import BadRequestError
    from src.app.schemas.settings import SettingsUpdate, build_settings_update_model
    from src.app.services.settings_service import _validate_updates_before_commit

    with _fake_factory():
        body = SettingsUpdate(fake_host="http://fake.example", fake_token="tok")
        dumped = body.model_dump(exclude_none=True, exclude_unset=True)
        assert dumped["fake_host"] == "http://fake.example"
        assert dumped["fake_token"] == "tok"

        model = build_settings_update_model()
        assert {"fake_host", "fake_token"} <= set(model.model_fields)
        with pytest.raises(ValidationError):
            model(fake_token="x" * 4097)

        # Service layer accepts the extras and bounds-checks them.
        _validate_updates_before_commit(dumped)
        with pytest.raises(BadRequestError):
            _validate_updates_before_commit({"fake_token": "x" * 4097})


def test_settings_route_target_config_helper_is_metadata_driven():
    from src.app.api.settings import _touches_target_config

    assert _touches_target_config({"plex_host": "http://plex.example"}) is True
    assert _touches_target_config({"ytmusic_auth": "blob"}) is False

    with _fake_factory():
        assert _touches_target_config({"fake_token": "tok"}) is True
        assert _touches_target_config({"session_ttl_hours": 24}) is False


def test_sensitive_config_keys_fail_closed(monkeypatch):
    """Registration failure must raise, never degrade to the static set.

    A degraded set would let the settings service persist a factory
    secret in plaintext, so derivation errors propagate instead.
    """
    import src.app.constants as constants
    from src.app.services.settings_service import _sensitive_user_keys

    def _boom():
        raise RuntimeError("registration boom")

    monkeypatch.setattr(constants, "target_sensitive_keys", _boom)

    with pytest.raises(RuntimeError, match="registration boom"):
        constants.sensitive_config_keys()
    with pytest.raises(RuntimeError, match="registration boom"):
        _sensitive_user_keys()
    with pytest.raises(RuntimeError, match="registration boom"):
        _ = constants.SENSITIVE_CONFIG_KEYS
