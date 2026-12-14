"""Settings request/response schemas.

Target credential fields are derived from the registered target factories'
metadata (see ``TargetRegistry.list_target_metadata``) instead of being
hand-listed per target: sensitive keys arrive as write-only values on
``SettingsUpdate`` and as ``<key>_set`` booleans on ``SettingsOut``;
non-sensitive keys round-trip as plain strings.
"""

from typing import Annotated, Any, cast

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator

import src.app.core.targets  # noqa: F401 — trigger factory registration
from src.app.core.targets.registry import TargetRegistry
from src.app.core.urls import InvalidServerUrlError, validate_app_url


def _target_metadata() -> list[dict[str, Any]]:
    return TargetRegistry.list_target_metadata()


class _SettingsUpdateStatic(BaseModel):
    # Extra keys are allowed (and carried through ``model_dump``) so a
    # factory registered after import reaches the service layer, whose
    # dynamic key derivation accepts its keys and rejects unknown ones.
    # Declared fields keep their bounds; undeclared runtime-target values
    # are bounds-checked in the settings service.
    model_config = ConfigDict(extra="allow")

    # Credentials (Sources). Bounds are generous versus real credential
    # sizes (the ytmusic_auth JSON blob is the largest legitimate value)
    # but keep a single settings write from becoming a multi-megabyte DB
    # row via the schema layer -- oversized fields are a 422, never a 500.
    ytmusic_auth: str | None = Field(default=None, max_length=1024 * 1024)

    # Infrastructure
    yt_dlp_timeout: int | None = Field(default=None, ge=1)
    celery_log_level: str | None = Field(
        default=None, pattern="^(debug|info|warning|error|critical)$"
    )
    log_format: str | None = Field(default=None, pattern="^(json|console)$")
    source_playlist_cache_ttl_seconds: int | None = Field(default=None, ge=1)
    explore_cache_ttl_seconds: int | None = Field(default=None, ge=1)
    session_ttl_hours: int | None = Field(default=None, ge=1, le=8760)

    # Network
    behind_proxy: bool | None = None
    trusted_proxies: list[Annotated[str, Field(max_length=128)]] | None = Field(
        default=None, max_length=100
    )

    # Security & Server
    require_auth: bool | None = None
    app_url: str | None = Field(default=None, max_length=2048)
    plex_client_id: str | None = Field(default=None, max_length=256)

    @field_validator("app_url")
    @classmethod
    def _validate_app_url(cls, value: str | None) -> str | None:
        # Full origin validation + normalization: scheme+host required,
        # no credentials/query/fragment. Invalid values are a 422 at the
        # API boundary, before anything is persisted.
        if value is None:
            return None
        try:
            return validate_app_url(value)
        except InvalidServerUrlError as exc:
            raise ValueError(str(exc)) from exc


def _target_update_fields(metadata: list[dict[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for target in metadata:
        for field in target["config_fields"]:
            max_length = 4096 if field["sensitive"] else 2048
            fields[field["key"]] = (str | None, Field(default=None, max_length=max_length))
    return fields


_SettingsUpdateWithTargets = create_model(
    "SettingsUpdate",
    __base__=_SettingsUpdateStatic,
    **_target_update_fields(_target_metadata()),
)


class SettingsUpdate(_SettingsUpdateWithTargets):  # type: ignore[misc]
    """Static settings fields plus per-target credential fields."""


_update_model_cache: dict[tuple[Any, ...], type[SettingsUpdate]] = {}


def build_settings_update_model(
    metadata: list[dict[str, Any]] | None = None,
) -> type[SettingsUpdate]:
    """Return the SettingsUpdate model for the *current* factory metadata.

    Symmetric with :func:`build_settings_out_model`: rebuilding when a
    factory registers after import gives its keys typed, bounds-checked
    fields. The HTTP route consumes the static ``SettingsUpdate`` class,
    which allows extras through to the service layer (see
    ``_SettingsUpdateStatic``), so runtime factories are not dropped
    there either.
    """
    metadata = _target_metadata() if metadata is None else metadata
    cache_key = _metadata_cache_key(metadata)
    model = _update_model_cache.get(cache_key)
    if model is None:
        created: type[BaseModel] = create_model(
            "SettingsUpdate", __base__=_SettingsUpdateStatic, **_target_update_fields(metadata)
        )
        model = cast(type[SettingsUpdate], created)
        _update_model_cache[cache_key] = model
    return model


class _SettingsOutStatic(BaseModel):
    # Credentials
    ytmusic_auth_set: bool

    # Infrastructure
    yt_dlp_timeout: int
    celery_log_level: str
    log_format: str
    source_playlist_cache_ttl_seconds: int
    explore_cache_ttl_seconds: int
    session_ttl_hours: int

    # Network
    behind_proxy: bool
    trusted_proxies: list[str]

    # Security & Server
    require_auth: bool
    app_url: str
    plex_client_id: str
    secret_key_set: bool


def _target_out_fields(metadata: list[dict[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for target in metadata:
        for field in target["config_fields"]:
            if field["sensitive"]:
                fields[f"{field['key']}_set"] = (bool, Field(default=False))
            else:
                fields[field["key"]] = (str, Field(default=""))
    return fields


def _metadata_cache_key(metadata: list[dict[str, Any]]) -> tuple[Any, ...]:
    return tuple(
        (
            target["id"],
            tuple(
                (field["key"], bool(field["sensitive"])) for field in target["config_fields"]
            ),
        )
        for target in metadata
    )


_SettingsOutWithTargets = create_model(
    "SettingsOut", __base__=_SettingsOutStatic, **_target_out_fields(_target_metadata())
)


class SettingsOut(_SettingsOutWithTargets):  # type: ignore[misc]
    """Static settings fields plus per-target credential projections."""


_out_model_cache: dict[tuple[Any, ...], type[SettingsOut]] = {}


def build_settings_out_model(
    metadata: list[dict[str, Any]] | None = None,
) -> type[SettingsOut]:
    """Return the SettingsOut model for the *current* factory metadata.

    Cached by metadata shape; rebuilding when a factory registers after
    import (e.g. a test double) is what lets it gain a settings surface
    with no schema edit.
    """
    metadata = _target_metadata() if metadata is None else metadata
    cache_key = _metadata_cache_key(metadata)
    model = _out_model_cache.get(cache_key)
    if model is None:
        created: type[BaseModel] = create_model(
            "SettingsOut", __base__=_SettingsOutStatic, **_target_out_fields(metadata)
        )
        model = cast(type[SettingsOut], created)
        _out_model_cache[cache_key] = model
    return model
