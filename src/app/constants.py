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


# Deployment-only settings: read from the environment at process start and used
# to construct clients before the DB overrides are available. Writing these to
# the config table would create the illusion of a live change while the running
# Celery app/Valkey client keeps the startup value. Stale rows are ignored.
# Log level/format are startup logging configuration, read-only in the UI.
ENV_ONLY_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "celery_broker_url",
        "celery_result_backend",
        "celery_worker_concurrency",
        # Pool/statement timeouts are applied when engines are constructed
        # (process-start bound).
        "db_pool_timeout_seconds",
        "db_statement_timeout_ms",
        "celery_log_level",
        "log_format",
        # The master-key wrap key is deployment-only: a config-table row must
        # never be able to override (or supply) it.
        "ampy3_secret_wrap_key",
    }
)

# Runtime settings migrated from environment-only configuration to UI-owned
# config-table rows. Legacy environment variables for these keys are imported
# ONCE at startup only when the corresponding config row is absent; afterwards
# the environment is ignored (Settings filters these keys from its env source).
LEGACY_ENV_IMPORT_KEYS: frozenset[str] = frozenset(
    {
        "oidc_enabled",
        "oidc_issuer_url",
        "oidc_client_id",
        "oidc_client_secret",
        "oidc_redirect_uri",
        "oidc_allowed_groups",
        "history_retention_enabled",
        "sync_run_retention_days",
        "audit_log_retention_days",
        "retention_batch_size",
        "ytmusic_explore_timeout_seconds",
        "plex_client_id",
        "app_url",
    }
)
