import logging
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    PrivateAttr,
    ValidationInfo,
    create_model,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode
from sqlalchemy.engine import URL

logger = logging.getLogger(__name__)


def _derived_target_fields() -> dict[str, tuple[type[str], str]]:
    """Settings fields for every registered target factory's config keys.

    Derived from factory metadata instead of a hand-kept field list, so a
    new target gains persisted settings fields (with the same key names)
    without editing this module. Importing the targets package registers
    all factories; none of them import the settings singleton at module
    scope, so this is safe at import time.
    """
    import src.app.core.targets  # noqa: F401 — trigger factory registration
    from src.app.core.targets.registry import TargetRegistry

    fields: dict[str, tuple[type[str], str]] = {}
    for target in TargetRegistry.list_target_metadata():
        for field in target["config_fields"]:
            fields[field["key"]] = (str, "")
    return fields


def _runtime_target_keys() -> frozenset[str]:
    """Target config keys from factories registered *now* (test doubles)."""
    import src.app.core.targets  # noqa: F401
    from src.app.core.targets.registry import TargetRegistry

    keys: set[str] = set()
    for target in TargetRegistry.list_target_metadata():
        keys.update(target["required_keys"])
    return frozenset(keys)


_TargetConfigBase: type[BaseSettings] = create_model(  # type: ignore[call-overload]
    "_TargetConfigBase", __base__=BaseSettings, **_derived_target_fields()
)


class SettingsSnapshot:
    """Read-only, versioned view of the process settings (EAB-43).

    Request handlers resolve this from ``app.state`` instead of importing the
    mutable singleton.

    Guarantees and limits:
    * Field assignment through the view is rejected.
    * Reads are live: they reflect the underlying object, which
      ``load_overrides`` updates in place. Use ``refresh()`` after an
      override load to re-capture ``version``.
    * ``version`` is the override revision at capture time, not a live
      property; it can lag the underlying object until refreshed.
    * Delegated methods (for example ``load_overrides``) still mutate the
      underlying object; every such mutation bumps the revision through
      ``Settings.note_overrides_applied``.
    """

    __slots__ = ("_settings", "_version")

    def __init__(self, source: Settings, version: int | None = None) -> None:
        object.__setattr__(self, "_settings", source)
        object.__setattr__(
            self,
            "_version",
            getattr(source, "settings_version", 0) if version is None else version,
        )

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("SettingsSnapshot is immutable")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._settings, name)

    @property
    def version(self) -> int:
        """Override revision this snapshot was taken at."""
        return self._version

    @property
    def source(self) -> Settings:
        """The mutable object behind this view.

        Reserved for the settings owner (``SettingsService``) that applies
        updates; every other consumer reads through the immutable view.
        """
        return self._settings

    def refresh(self) -> SettingsSnapshot:
        """A new snapshot at the current override revision."""
        return SettingsSnapshot(self._settings)


class DbPoolSettings(BaseModel):
    """Database pool knobs shared by every engine-owning process (EAB-7).

    This is the app-local DbPoolSettings mixin: the field set, defaults and
    bounds stay Dossier-style local to Ampy3, but the pool contract lives in
    one class so settings modules across apps follow the same shape.
    """

    # UI-owned, startup-bound: engines are rebuilt with the stored values
    # during API/worker startup (see docs/operations/monitoring.md for the
    # connection math). A bounded pool_timeout fails requests fast instead of
    # queueing unboundedly when Postgres is saturated; statement_timeout
    # (ms, 0 = disabled) bounds a single runaway query per connection.
    db_pool_timeout_seconds: int = Field(default=30, ge=1)
    db_statement_timeout_ms: int = Field(default=60_000, ge=0)


class Settings(_TargetConfigBase, DbPoolSettings):  # type: ignore[misc]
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

    def _database_url(self, drivername: str) -> str:
        """The one URL construction site, shared by every engine dialect.

        Built with ``URL.create`` rather than string interpolation: a password
        containing ``@``, ``:``, ``/`` or ``#`` would otherwise be parsed as
        part of the host or path and silently break the connection.
        """
        return URL.create(
            drivername=drivername,
            username=self.database_username,
            password=self.database_password,
            host=self.database_host,
            port=self.database_port,
            database=self.database_name,
        ).render_as_string(hide_password=False)

    @property
    def database_url(self) -> str:
        """Bare PostgreSQL URL (host/tooling default dialect)."""
        return self._database_url("postgresql")

    @property
    def sync_database_url(self) -> str:
        """SQLAlchemy URL for the synchronous engine (psycopg v3).

        A bare ``postgresql://`` URL resolves to the psycopg2 dialect, which
        is not installed in the container. The image ships psycopg v3, so
        every synchronous connection must select that dialect explicitly.
        """
        return self._database_url("postgresql+psycopg")

    @property
    def async_database_url(self) -> str:
        """SQLAlchemy URL for the asynchronous engine (asyncpg).

        The single source for the async dialect: the API engine, the
        scheduler datastore engine and tests all derive from this instead
        of string-replacing the bare URL.
        """
        return self._database_url("postgresql+asyncpg")

    # Celery / Valkey
    celery_broker_url: str = Field(default="redis://valkey:6379/0")
    celery_result_backend: str = Field(default="redis://valkey:6379/1")
    # Worker concurrency is UI-owned but process-start bound: the Celery
    # worker applies the stored value on restart (see worker/app.py).
    celery_worker_concurrency: int = Field(default=1, ge=1)
    # Log level/format are UI-owned startup logging configuration; the API
    # and Celery worker apply stored values when they start/restart.
    celery_log_level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    log_format: Literal["json", "console"] = "json"
    source_playlist_cache_ttl_seconds: int = Field(default=300, ge=1)
    explore_cache_ttl_seconds: int = Field(default=900, ge=1)
    # Maximum schedule IDs accepted per bulk action (live-read by the API
    # request schemas through this settings object).
    max_bulk_operations: int = Field(default=100, ge=1, le=1000)

    # Retention sweep (worker maintenance task, enabled by default).
    # UI-owned runtime settings stored in the config table (legacy env vars
    # are imported once at startup when absent). Scheduled daily by the web
    # process APScheduler (SchedulerService), which enqueues prune_history_task;
    # the worker reads its own settings copy on restart (restart required to
    # change an existing worker's sweep). Terminal sync runs / audit rows older
    # than these ages are deleted in bounded batches; the newest run per
    # (sync, target) is always kept. See services/retention.py.
    history_retention_enabled: bool = True
    sync_run_retention_days: int = Field(default=365, ge=1)
    audit_log_retention_days: int = Field(default=365, ge=1)
    retention_batch_size: int = Field(default=500, ge=1, le=10_000)

    # YouTube Music
    ytmusic_auth: str = ""
    yt_dlp_timeout: int = Field(default=300, ge=1)
    # Separate, short timeout for Explore (interactive) calls so a hung
    # ytmusicapi request cannot block a page load for the 300s sync timeout.
    ytmusic_explore_timeout_seconds: int = Field(default=30, ge=1)

    # Target config fields are derived from the registered target
    # factories (see _TargetConfigBase above) — persisted key names are
    # exactly the factories' REQUIRED_KEYS, so no storage migration.

    # Auth (Plex SSO) — UI-owned runtime settings stored in the config
    # table (legacy env vars are imported once when absent). app_url's
    # legacy APP_URL env var is imported once and then ignored; the code
    # default below applies only until a stored row exists.
    require_auth: bool = False
    plex_client_id: str = ""
    app_url: str = "http://localhost:8000"
    # The encryption master key (setup-owned, stored in the config table and
    # rotated from Settings). The legacy SECRET_KEY environment variable is
    # no longer live configuration: it is filtered from the env/dotenv source
    # and never auto-imported (importing it would bypass the setup wizard).
    # The stored row may be wrapped under AMPY3_SECRET_WRAP_KEY
    # (``wrapped:v1:...``); the working value held here is always the
    # unwrapped plaintext key.
    secret_key: str = ""
    session_ttl_hours: int = Field(default=168, ge=1, le=8760)

    # Optional OIDC single sign-on (UI-owned runtime settings stored in the
    # config table; legacy env vars are imported once when absent). Blank
    # equals unset. OIDC is a second sign-in for the single-owner account;
    # the client secret is optional for public PKCE clients.
    oidc_enabled: bool = False
    oidc_issuer_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = ""
    oidc_allowed_groups: str = ""

    @property
    def oidc_configured(self) -> bool:
        """Whether OIDC is enabled and has its required endpoints/client set."""
        return bool(
            self.oidc_enabled
            and self.oidc_issuer_url
            and self.oidc_client_id
            and self.oidc_redirect_uri
        )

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

    # Monotonic revision of DB-stored overrides applied to this object; the
    # version carried by SettingsSnapshot (EAB-43). Sunder name because
    # pydantic reserves non-underscore private attribute names.
    _settings_revision: int = PrivateAttr(default=0)

    @property
    def settings_version(self) -> int:
        """Monotonic revision of DB overrides applied to this object."""
        return self._settings_revision

    def note_overrides_applied(self) -> None:
        """Record an in-place override mutation so snapshots can re-version."""
        self._settings_revision += 1

    # Values for target keys whose factory registered after this class was
    # built (e.g. a test double): exposed via __getattr__/__setattr__ so
    # they behave like ordinary settings fields without a class rebuild.
    _target_values: dict[str, str] = PrivateAttr(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        private = self.__pydantic_private__ or {}
        values = private.get("_target_values") or {}
        if name in values:
            return values[name]
        return super().__getattr__(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name not in type(self).model_fields and name in _runtime_target_keys():
            self._target_values[name] = value
            return
        super().__setattr__(name, value)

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

    @field_validator("oidc_issuer_url", "oidc_redirect_uri", mode="after")
    @classmethod
    def _validate_oidc_urls(cls, value: str, info: ValidationInfo) -> str:
        # Blank/whitespace-only equals unset. Otherwise require an absolute
        # http(s) URL with a hostname and no embedded credentials, query, or
        # fragment (same rules as other configured URLs; see core/urls.py).
        field_name = info.field_name or "OIDC URL"
        stripped = value.strip() if isinstance(value, str) else ""
        if not stripped:
            return ""
        from src.app.core.urls import InvalidServerUrlError, validate_server_url

        try:
            return validate_server_url(stripped, field=field_name)
        except InvalidServerUrlError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator(
        "oidc_client_id",
        "oidc_client_secret",
        "oidc_allowed_groups",
        mode="after",
    )
    @classmethod
    def _strip_oidc_strings(cls, value: str) -> str:
        # Blank/whitespace-only equals unset for OIDC settings.
        return value.strip()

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

    # Deployment-only env var that wraps the DB-stored master key at rest
    # (HKDF-derived Fernet, ``wrapped:v1:`` prefix; see services/crypto.py).
    # Env-only like DATABASE_*: it is never read from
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

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: Any,
        env_settings: Any,
        dotenv_settings: Any,
        file_secret_settings: Any,
    ) -> tuple[Any, ...]:
        """Keep legacy env vars out of the live settings source for ALL UI keys.

        Every UI-owned runtime setting (static keys, target config keys,
        secret_key setup-owned, and moved logging/concurrency/DB timeout keys)
        lives in the config table and is edited through the Settings UI/setup
        wizard. Legacy env vars are imported once at startup only when the
        corresponding row is absent (see startup.py); the Settings
        env/dotenv sources must never apply them live again after a row is
        cleared or absent.
        """
        from src.app.constants import ui_owned_config_keys

        def _filtered(source: Any) -> Any:
            def _call() -> dict[str, Any]:
                data = source()
                ui_keys = ui_owned_config_keys()
                return {key: value for key, value in data.items() if key not in ui_keys}

            _call.__name__ = f"filtered_{type(source).__name__}"
            return _call

        return (
            init_settings,
            _filtered(env_settings),
            _filtered(dotenv_settings),
            file_secret_settings,
        )

    def load_overrides(self, overrides: dict[str, Any]) -> None:
        """Apply DB-stored overrides, coercing string values to field types.

        Values read back from the ``config`` table are strings; assignment
        validation (``validate_assignment``) coerces them to the declared
        field type (e.g. ``"300"`` → ``int``) so downstream code never sees a
        str where an int/bool is expected.

        Sensitive config keys are stored encrypted in the DB; they are
        decrypted here before being applied to the settings object.
        """
        from src.app.constants import ENV_ONLY_CONFIG_KEYS, sensitive_config_keys

        sensitive_keys = sensitive_config_keys()
        runtime_target_keys = _runtime_target_keys()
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
            if key in type(self).model_fields or key in runtime_target_keys:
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
                if key in sensitive_keys:
                    try:
                        value = decrypt_token(value)
                    except DecryptionError:
                        self.failed_decryptions.add(key)
                        logger.warning(
                            "Failed to decrypt config key '%s' — falling back to code default. "
                            "Re-enter the value in Settings if needed.",
                            key,
                        )
                        continue
                setattr(self, key, value)

        # Reset crypto caches now that secret_key (and potentially other keys)
        # have been updated from the database. This ensures Fernet ciphers
        # are re-derived with the current working key.
        reset_crypto_caches()
        self.note_overrides_applied()


settings = Settings()


def settings_snapshot() -> SettingsSnapshot:
    """Immutable versioned view of the process settings (EAB-43)."""
    return SettingsSnapshot(settings)
