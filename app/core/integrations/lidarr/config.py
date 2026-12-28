"""Lidarr connection configuration: validated, persisted settings shape.

``api_key`` is write-only: it exists on the model so draft validation and the
client factory share one shape, but it is never persisted in
``integration_connection.config`` (the encrypted value lives in
``integration_connection.secrets``) and never returned by the API.

The connection is server-global; root folder and profile IDs are discovered by
a draft connection test (Lidarr assigns server-specific numeric IDs). The full
saved model requires them, while :class:`LidarrProbeConfig` accepts the subset
needed by the draft test so operators can test a URL/key before choosing
folders and profiles.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.core.integrations.network import ServiceUrlError, normalize_service_url

MonitorOption = Literal["all", "future", "missing", "existing", "latest", "first", "none"]


def _validate_base_url(base_url: str, *, allow_insecure_http: bool) -> str:
    try:
        normalize_service_url(base_url, allow_insecure_http=allow_insecure_http, strip_api_v1=True)
    except ServiceUrlError as exc:
        raise ValueError(str(exc)) from exc
    return base_url


class LidarrProbeConfig(BaseModel):
    """Testable subset of a Lidarr connection (URL, key and network flags)."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    base_url: str
    api_key: SecretStr | None = Field(default=None, max_length=4096)
    allow_private_network: bool = False
    allow_insecure_http: bool = False

    @model_validator(mode="after")
    def _validate_base_url(self) -> LidarrProbeConfig:
        _validate_base_url(self.base_url, allow_insecure_http=self.allow_insecure_http)
        return self


class LidarrConnectionConfig(BaseModel):
    """One global Lidarr connection's saved settings."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    base_url: str = Field(description="Lidarr base URL (https unless opted in)")
    api_key: SecretStr | None = Field(default=None, max_length=4096)
    root_folder_path: str = Field(min_length=1, max_length=4096)
    quality_profile_id: int = Field(gt=0)
    metadata_profile_id: int = Field(gt=0)
    monitor_option: MonitorOption = "future"
    search_for_missing_albums: bool = False
    # Always monitored (internal invariant, never a UI field): Lidarr creates
    # monitored artists so missing album monitoring works after an add.
    monitored: bool = True
    allow_private_network: bool = False
    allow_insecure_http: bool = False

    FIELD_METADATA: ClassVar[dict[str, dict[str, Any]]] = {
        "base_url": {
            "label": "Lidarr URL",
            "type": "url",
            "placeholder": "https://lidarr.example.com:8686",
            "hint": (
                "Base URL of your Lidarr instance, for example https://lidarr.example.com:8686."
            ),
            "confirm_on_change": True,
        },
        "api_key": {
            "label": "API key",
            "placeholder": "Lidarr API key",
            "hint": (
                "Write-only. Find it in Lidarr under Settings → General → Security → "
                "API Key. Stored encrypted and never shown again."
            ),
        },
        "root_folder_path": {
            "label": "Root folder",
            "type": "select",
            "options_source": "draft_test_root_folders",
            "hint": (
                "Folder where Lidarr creates artist folders. Run Test connection to load folders."
            ),
        },
        "quality_profile_id": {
            "label": "Quality profile",
            "type": "select",
            "options_source": "draft_test_quality_profiles",
            "hint": "Quality and upgrade rules Lidarr applies to added artists.",
        },
        "metadata_profile_id": {
            "label": "Metadata profile",
            "type": "select",
            "options_source": "draft_test_metadata_profiles",
            "hint": "Album types and release statuses Lidarr tracks for added artists.",
        },
        "monitor_option": {
            "label": "Monitor new artist albums",
            "hint": "One-time monitoring choice applied when the artist is added.",
            "option_labels": {
                "all": "All albums",
                "future": "Future albums only",
                "missing": "Missing albums",
                "existing": "Existing albums",
                "latest": "Latest album",
                "first": "First album",
                "none": "None",
            },
        },
        "search_for_missing_albums": {
            "label": "Start search for missing albums",
            "hint": (
                "Immediately search indexers for monitored missing albums after adding. "
                "Can trigger many downloads."
            ),
        },
        "monitored": {"internal": True},
        "allow_private_network": {
            "label": "Allow private network",
            "hint": "Warning: allows loopback/private addresses for a local Lidarr.",
        },
        "allow_insecure_http": {
            "label": "Allow plain HTTP",
            "hint": "Warning: sends the API key over unencrypted HTTP.",
        },
    }

    @field_validator("root_folder_path")
    @classmethod
    def _strip_root_folder(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("root folder must not be blank")
        return stripped

    @field_validator("monitored", mode="before")
    @classmethod
    def _force_monitored(cls, _value: object) -> bool:
        # Older/API-submitted configs cannot turn off the monitored invariant.
        return True

    @model_validator(mode="after")
    def _validate_base_url(self) -> LidarrConnectionConfig:
        _validate_base_url(self.base_url, allow_insecure_http=self.allow_insecure_http)
        return self
