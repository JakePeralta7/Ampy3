"""Platform identifiers and shared constants."""

from datetime import timedelta

# Target platform IDs (case-sensitive — must match @register_target values)
TARGET_PLEX = "Plex"
TARGET_JELLYFIN = "Jellyfin"

# Source platform IDs
SOURCE_YOUTUBE_MUSIC = "youtube_music"
SOURCE_YOUTUBE_MUSIC_DISPLAY = "YouTube Music"
SOURCE_DEEZER = "deezer"
SOURCE_DEEZER_DISPLAY = "Deezer"

# Defaults
DEFAULT_TARGET = TARGET_PLEX
DEFAULT_SOURCE = SOURCE_YOUTUBE_MUSIC

# Schedule interval → timedelta mapping (shared by scheduler + pipeline)
INTERVAL_DELTAS: dict[str, timedelta] = {
    "every_6h": timedelta(hours=6),
    "every_12h": timedelta(hours=12),
    "every_24h": timedelta(hours=24),
    "daily": timedelta(days=1),
    "weekly": timedelta(weeks=1),
}

# Marker used for one-off (ad-hoc) syncs. It is deliberately not a member of
# ScheduleIntervalEnum: recurring schedules can never carry it. The idempotency
# unique index is scoped to rows with this marker so a client key stays scoped
# to the request that created it.
AD_HOC_INTERVAL = "once"

# Config keys that contain sensitive credentials and should be encrypted at rest
# NOTE: secret_key is intentionally NOT encrypted under itself - it's the key
# used to encrypt everything else. It may additionally be *wrapped* under the
# deployment-only AMPY3_SECRET_WRAP_KEY env var (``wrapped:v1:...`` at rest)
# so a database dump alone does not reveal the master key.
_STATIC_SENSITIVE_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "owner_plex_token",
        "ytmusic_auth",
        "oidc_client_secret",
        "database_username",
        "database_password",
    }
)
"""Sensitive keys that are not owned by a sync-target factory."""


def target_sensitive_keys() -> frozenset[str]:
    """Sensitive config keys declared by registered target factories."""
    import src.app.core.targets  # noqa: F401 — trigger factory registration
    from src.app.core.targets.registry import TargetRegistry

    keys: set[str] = set()
    for factory_class in TargetRegistry.factory_classes().values():
        keys.update(getattr(factory_class, "SENSITIVE_KEYS", set()) or set())
    return frozenset(keys)


def sensitive_config_keys() -> frozenset[str]:
    """All sensitive config keys, derived at call time.

    Target-owned keys come from the factories' ``SENSITIVE_KEYS`` so a new
    target's secrets are encrypted at rest with no constants edit.

    Fail-closed: if factory registration raises, the exception propagates
    rather than degrading to the static set — a degraded set would let
    the settings service persist a factory secret in plaintext.
    """
    return _STATIC_SENSITIVE_CONFIG_KEYS | target_sensitive_keys()


def __getattr__(name: str) -> frozenset[str]:
    # PEP 562: SENSITIVE_CONFIG_KEYS is derived at access time, not frozen
    # at import. This module can be imported while target registration is
    # still in flight (a target module importing TARGET_* constants), so
    # an import-time snapshot could miss factory-owned keys. Runtime code
    # should prefer sensitive_config_keys() directly.
    if name == "SENSITIVE_CONFIG_KEYS":
        return sensitive_config_keys()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Bootstrap/deployment-only settings: read from the environment at process
# start and used to reach the database/broker or wrap the master key. They are
# never stored in or read from the config table; stale rows are ignored.
# Everything else (including logging, worker concurrency, DB pool/statement
# timeouts, and all user/target settings) is UI-owned runtime configuration.
ENV_ONLY_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        # Database connection bootstrap.
        "database_host",
        "database_port",
        "database_name",
        "database_username",
        "database_password",
        # Broker result backend bootstrap (also used by the Valkey client).
        "celery_broker_url",
        "celery_result_backend",
        # Valkey connection wiring (compose/worker bootstrap; not Settings fields).
        "valkey_host",
        "valkey_port",
        # Process/environment bootstrap.
        "app_env",
        "debug",
        # The master-key wrap key is deployment-only: a config-table row must
        # never be able to override (or supply) it.
        "ampy3_secret_wrap_key",
    }
)

# Static UI-owned config-table keys (target keys are derived from the registered
# target factories via ``ui_owned_config_keys()``). Every key here is filtered
# out of the Settings env/dotenv sources: legacy environment variables are
# imported ONCE at startup only when the corresponding config row is absent;
# afterwards the environment is ignored and never acts as live config.
STATIC_USER_CONFIG_KEYS: tuple[str, ...] = (
    "ytmusic_auth",
    # Infrastructure
    "yt_dlp_timeout",
    "ytmusic_explore_timeout_seconds",
    "source_playlist_cache_ttl_seconds",
    "explore_cache_ttl_seconds",
    "session_ttl_hours",
    "max_bulk_operations",
    "celery_log_level",
    "log_format",
    "celery_worker_concurrency",
    "db_pool_timeout_seconds",
    "db_statement_timeout_ms",
    # Retention (worker restart required to take effect in the worker process)
    "history_retention_enabled",
    "sync_run_retention_days",
    "audit_log_retention_days",
    "retention_batch_size",
    # Network
    "behind_proxy",
    "trusted_proxies",
    # Security & Server
    "require_auth",
    "app_url",
    "plex_client_id",
    "secret_key",
    # Optional OIDC sign-in (oidc_client_secret is sensitive/write-only)
    "oidc_enabled",
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_redirect_uri",
    "oidc_allowed_groups",
)


def ui_owned_config_keys() -> frozenset[str]:
    """All UI-owned runtime config keys, derived at call time.

    Static keys plus every registered target factory's config/required keys.
    Used to filter legacy env vars out of the live Settings source and to
    decide which legacy env vars are eligible for the one-time startup import.
    """
    import src.app.core.targets  # noqa: F401 — trigger factory registration
    from src.app.core.targets.registry import TargetRegistry

    keys: set[str] = set(STATIC_USER_CONFIG_KEYS)
    for target in TargetRegistry.list_target_metadata():
        keys.update(target["required_keys"])
        for field in target["config_fields"]:
            keys.add(field["key"])
    return frozenset(keys)


# Legacy environment variable names eligible for the one-time startup import.
# Kept as the static UI-owned key set; target-owned keys are discovered from
# factory metadata at runtime via ui_owned_config_keys(). secret_key is
# setup-owned and never auto-imported (the setup wizard owns the master key).
LEGACY_ENV_IMPORT_KEYS: frozenset[str] = frozenset(STATIC_USER_CONFIG_KEYS)
