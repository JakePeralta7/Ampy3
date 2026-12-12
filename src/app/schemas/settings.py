"""Settings request/response schemas."""

from typing import Annotated

from pydantic import BaseModel, Field, field_validator

from src.app.core.urls import InvalidServerUrlError, validate_app_url


class SettingsUpdate(BaseModel):
    # Credentials (Sources & Targets). Bounds are generous versus real
    # credential sizes (tokens/keys are well under 1 KB; the ytmusic_auth
    # JSON blob is the largest legitimate value) but keep a single
    # settings write from becoming a multi-megabyte DB row via the
    # schema layer -- oversized fields are a 422, never a 500.
    plex_host: str | None = Field(default=None, max_length=2048)
    plex_token: str | None = Field(default=None, max_length=4096)
    jellyfin_server_url: str | None = Field(default=None, max_length=2048)
    jellyfin_api_key: str | None = Field(default=None, max_length=4096)
    jellyfin_user_id: str | None = Field(default=None, max_length=512)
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


class SettingsOut(BaseModel):
    # Credentials
    plex_host: str
    plex_token_set: bool
    jellyfin_server_url: str
    jellyfin_api_key_set: bool
    jellyfin_user_id: str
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
