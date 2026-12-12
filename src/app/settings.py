import logging
from typing import Annotated, Any, Literal, Self

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode
from sqlalchemy.engine import URL

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    # Database — host/port hardcoded; user/pass from env vars
    database_host: str = "postgres"
    database_port: int = 5432
    database_name: str = "ampy3"
    database_username: str = Field(
        description="Database username (from DATABASE_USERNAME env var)",
        validation_alias="DATABASE_USERNAME",
    )
    database_password: str = Field(
        description="Database password (from DATABASE_PASSWORD env var)",
        validation_alias="DATABASE_PASSWORD",
    )

    @property
    def database_url(self) -> str:
        """Construct the database URL from hardcoded host/port + env credentials.

        Built with ``URL.create`` rather than string interpolation: a password
        containing ``@``, ``:``, ``/`` or ``#`` would otherwise be parsed as
        part of the host or path and silently break the connection.
        """
        return URL.create(
            drivername="postgresql",
            username=self.database_username,
            password=self.database_password,
            host=self.database_host,
            port=self.database_port,
            database=self.database_name,
        ).render_as_string(hide_password=False)

    @property
    def sync_database_url(self) -> str:
        """SQLAlchemy URL for the synchronous engine (psycopg v3).

        A bare ``postgresql://`` URL resolves to the psycopg2 dialect, which
        is not installed in the container. The image ships psycopg v3, so
        every synchronous connection must select that dialect explicitly.
        """
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.database_username,
            password=self.database_password,
            host=self.database_host,
            port=self.database_port,
            database=self.database_name,
        ).render_as_string(hide_password=False)

    # Celery / Valkey
    celery_broker_url: str = Field(default="redis://valkey:6379/0")
    celery_result_backend: str = Field(default="redis://valkey:6379/1")
    celery_worker_concurrency: int = Field(default=1, ge=1)
    celery_log_level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    log_format: Literal["json", "console"] = "json"
    source_playlist_cache_ttl_seconds: int = Field(default=300, ge=1)
    explore_cache_ttl_seconds: int = Field(default=900, ge=1)
    max_bulk_operations: int = Field(default=100, ge=1, le=1000)

    # Database pool budget (deployment-only; see constants.ENV_ONLY_CONFIG_KEYS
    # and docs/operations/monitoring.md for the connection math). A bounded
    # pool_timeout fails requests fast instead of queueing unboundedly when
    # Postgres is saturated; statement_timeout (ms, 0 = disabled) bounds a
    # single runaway query per connection.
    db_pool_timeout_seconds: int = Field(default=30, ge=1)
    db_statement_timeout_ms: int = Field(default=60_000, ge=0)

    # Retention sweep (worker maintenance task, disabled by default). When
    # enabled, terminal sync runs / audit rows older than these ages are
    # deleted in bounded batches; the newest run per (sync, target) is
    # always kept. See services/retention.py.
    history_retention_enabled: bool = False
    sync_run_retention_days: int = Field(default=180, ge=1)
    audit_log_retention_days: int = Field(default=365, ge=1)
    retention_batch_size: int = Field(default=500, ge=1, le=10_000)

    # YouTube Music
    ytmusic_auth: str = ""
    yt_dlp_timeout: int = 300
    # Separate, short timeout for Explore (interactive) calls so a hung
    # ytmusicapi request cannot block a page load for the 300s sync timeout.
    ytmusic_explore_timeout_seconds: int = Field(default=30, ge=1)

    # User-editable settings (persisted in config table, merged at startup)
    plex_host: str = ""
    plex_token: str = ""
    jellyfin_server_url: str = ""
    jellyfin_api_key: str = ""
    jellyfin_user_id: str = ""

    # Auth (Plex SSO) — configured via setup wizard, stored in DB
    require_auth: bool = False
    plex_client_id: str = ""
    app_url: str = "http://localhost:8000"
    # The encryption master key. Precedence (preserved): a DB-stored
    # secret_key row overrides any SECRET_KEY supplied via the environment
    # for the master value itself (see load_overrides). The stored row may
    # be wrapped under AMPY3_SECRET_WRAP_KEY (``wrapped:v1:...``); the
    # working value held here is always the unwrapped plaintext key.
    secret_key: str = ""
    session_ttl_hours: int = Field(default=168, ge=1, le=8760)

    # Network / Reverse proxy (editable via UI, stored in config table)
    behind_proxy: bool = False
    # NoDecode: pydantic-settings would otherwise JSON-decode the env value
    # before validators run, so the empty string compose forwards by default
    # (and any comma-separated value) would crash startup. The raw string is
    # handed to _parse_trusted_proxies instead.
    trusted_proxies: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # Populated by load_overrides(); startup validators use it to fail closed
    # when a configured instance has ciphertext under the wrong key.
    failed_decryptions: set[str] = Field(default_factory=set, exclude=True)

    @field_validator("celery_log_level", "log_format", "app_env", mode="before")
    @classmethod
    def _lower_on_reading(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.lower()
        return value

    @field_validator("app_url")
    @classmethod
    def _validate_app_url(cls, value: str) -> str:
        # Full origin validation (scheme+host, no credentials/query/fragment,
        # origin-normalized) mirroring validate_server_url; see core/urls.py.
        from src.app.core.urls import InvalidServerUrlError, validate_app_url

        try:
            return validate_app_url(value if isinstance(value, str) else "")
        except InvalidServerUrlError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_trusted_proxies(cls, value: Any) -> Any:
        """Accept a comma-separated list or a JSON array of CIDR ranges."""
        if not isinstance(value, str):
            return value
        from src.app.core.trusted_proxies import parse_trusted_proxies

        return parse_trusted_proxies(value)

    # App
    # Default to development mode unless explicitly set to production via env
    # This allows tests and local dev to run without SECRET_KEY requirements
    app_env: Annotated[Literal["production", "development"], Field(validation_alias="APP_ENV")] = (
        "development"
    )
    debug: bool = False

    # One-time setup bootstrap token (deployment-only env setting, like
    # DATABASE_*). When set, it replaces the per-process token generated and
    # logged on an unconfigured first boot. Never editable via the config
    # table or the settings API (see ENV_ONLY_CONFIG_KEYS).
    ampy3_setup_token: str = Field(
        default="", validation_alias=AliasChoices("AMPY3_SETUP_TOKEN", "ampy3_setup_token")
    )

    # Deployment-only env var that wraps the DB-stored master key at rest
    # (HKDF-derived Fernet, ``wrapped:v1:`` prefix; see services/crypto.py).
    # Env-only like DATABASE_* and AMPY3_SETUP_TOKEN: it is never read from
    # or written to the config table (see ENV_ONLY_CONFIG_KEYS), so a leaked
    # database backup alone cannot unwrap the master key.
    ampy3_secret_wrap_key: str = Field(
        default="",
        validation_alias=AliasChoices("AMPY3_SECRET_WRAP_KEY", "ampy3_secret_wrap_key"),
    )

    model_config = {
        "env_prefix": "",
        "validate_assignment": True,
        # Unknown keys are ignored rather than rejected: ``.env`` is
        # user-owned and shared with docker-compose, which may carry keys
        # this app does not consume. A stray key must never prevent the
        # service from starting.
        "extra": "ignore",
    }

    def load_overrides(self, overrides: dict[str, Any]) -> None:
        """Apply DB-stored overrides, coercing string values to field types.

        Values read back from the ``config`` table are strings; assignment
        validation (``validate_assignment``) coerces them to the declared
        field type (e.g. ``"300"`` → ``int``) so downstream code never sees a
        str where an int/bool is expected.

        Sensitive config keys are stored encrypted in the DB; they are
        decrypted here before being applied to the settings object.
        """
        from src.app.constants import ENV_ONLY_CONFIG_KEYS, SENSITIVE_CONFIG_KEYS
        from src.app.services.crypto import (
            DecryptionError,
            decrypt_token,
            reset_crypto_caches,
            unwrap_secret_key,
        )

        self.failed_decryptions = set()

        # Apply the secret key first so dependent values (and the startup
        # gate) see the working key; config row order is not guaranteed.
        # The stored value may be wrapped (``wrapped:v1:...``) under the
        # env-only AMPY3_SECRET_WRAP_KEY; unwrap it here so settings always
        # holds the plaintext master key. DB-over-env precedence for the
        # master value itself is preserved: a successfully unwrapped DB
        # value replaces any SECRET_KEY from the environment.
        items = sorted(overrides.items(), key=lambda item: item[0] != "secret_key")

        for key, value in items:
            if key in ENV_ONLY_CONFIG_KEYS:
                continue
            if key in type(self).model_fields:
                if key == "secret_key":
                    raw = "" if value is None else str(value)
                    try:
                        value = unwrap_secret_key(
                            raw, getattr(self, "ampy3_secret_wrap_key", "") or ""
                        )
                    except DecryptionError:
                        # Fail closed: never fall back to using the wrapped
                        # ciphertext as the master key. Record the failure so
                        # the startup gate refuses to run configured.
                        self.failed_decryptions.add("secret_key")
                        logger.error(
                            "Failed to unwrap stored secret_key (wrapped:v1) -- "
                            "AMPY3_SECRET_WRAP_KEY is missing or wrong. Refusing "
                            "to use the stored ciphertext as the SECRET_KEY."
                        )
                        continue
                    setattr(self, key, value)
                    continue
                if key in SENSITIVE_CONFIG_KEYS:
                    try:
                        value = decrypt_token(value)
                    except DecryptionError:
                        self.failed_decryptions.add(key)
                        logger.warning(
                            "Failed to decrypt config key '%s' — falling back to env default. "
                            "Re-enter the value in Settings if needed.",
                            key,
                        )
                        continue
                setattr(self, key, value)

        # Reset crypto caches now that secret_key (and potentially other keys)
        # have been updated from the database. This ensures Fernet ciphers
        # are re-derived with the current working key.
        reset_crypto_caches()


settings = Settings()
