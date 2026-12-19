"""SettingsService — business logic for runtime configuration management.

Centralizes all settings-related operations including encryption/decryption,
config persistence, and config fingerprint management.
"""

import json
import logging
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.constants import STATIC_USER_CONFIG_KEYS, sensitive_config_keys
from src.app.core.errors import BadRequestError
from src.app.core.targets.registry import TargetRegistry
from src.app.core.urls import InvalidServerUrlError, validate_app_url
from src.app.db import ensure_local_stub_session, revoke_local_stub_session, session_scope
from src.app.models import Config, IntegrationConnection, UserSession
from src.app.services.crypto import (
    DecryptionError,
    decrypt_token,
    encrypt_token,
    encrypt_token_with_key,
    is_wrapped_secret_key,
    reset_crypto_caches,
    unwrap_secret_key,
    wrap_secret_key,
)
from src.app.services.settings_domain import SettingsSnapshot
from src.app.settings import Settings
from src.app.settings_context import current_settings, settings_source
from src.app.startup import invalidate_setup_token

logger = logging.getLogger(__name__)


def _wrap_key(settings_obj: Settings | None = None) -> str:
    """The deployment wrap key from the environment-backed settings field."""
    return getattr(settings_obj or current_settings(), "ampy3_secret_wrap_key", "") or ""


def _stored_secret_value(secret_key: str, settings_obj: Settings | None = None) -> str:
    """Stored form of the master key: wrapped when a wrap key is configured,
    legacy plaintext otherwise (``wrap_secret_key`` handles both)."""
    return wrap_secret_key(secret_key, _wrap_key(settings_obj))


def _truthy(value: Any) -> bool:
    """Parse a persisted/API boolean that may arrive as a string."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


async def _align_local_stub(require_auth: bool) -> None:
    """Ensure/revoke the local stub session for the given auth mode.

    Best-effort: the settings change is already committed, so a stub sync
    failure is logged rather than failing the request.
    """
    try:
        if require_auth:
            await revoke_local_stub_session()
        else:
            await ensure_local_stub_session()
    except Exception:
        logger.warning("Failed to sync local stub session after auth change", exc_info=True)


async def _sync_local_stub_after_auth_change(
    was_require_auth: bool, now_require_auth: bool
) -> None:
    """Align the local stub session row only when the auth mode changed."""
    if was_require_auth != now_require_auth:
        await _align_local_stub(now_require_auth)


# Non-target user-editable config keys (stored in DB config table).
# Target credential keys are derived from the registered factories'
# REQUIRED_KEYS (see user_config_keys) — persisted names unchanged. The static
# tuple lives in constants so Settings' env filter and the one-time legacy
# import share the exact same canonical UI-owned key set.
_STATIC_USER_CONFIG_KEYS = list(STATIC_USER_CONFIG_KEYS)


def user_config_keys() -> list[str]:
    """All user-editable config keys, derived at call time.

    Target keys come from the factories' ``REQUIRED_KEYS`` in registry
    order; the remaining keys are the static non-target set. Derived per
    call so a factory registered after import (e.g. a test double) gains
    a settings surface with no code edit.
    """
    import src.app.core.targets  # noqa: F401 — trigger factory registration

    target_keys: list[str] = []
    for target in TargetRegistry.list_target_metadata():
        target_keys.extend(target["required_keys"])
    return target_keys + [k for k in _STATIC_USER_CONFIG_KEYS if k not in target_keys]


def _sensitive_user_keys() -> frozenset[str]:
    """Sensitive keys among the user-editable set, derived at call time.

    Values must never be sent to the frontend; deriving from the canonical
    sensitive-key set keeps the two lists from drifting apart.
    """
    return sensitive_config_keys().intersection(user_config_keys())


# Import-time snapshot for compatibility; runtime paths call the
# deriving functions above.
USER_CONFIG_KEYS = user_config_keys()

# Keys that require a process restart to take effect. They are persisted
# immediately (and never rejected), and the save response reports them in
# `restart_required` so the UI can show an accurate notice.
# - Retention knobs apply live in the API/scheduler process, but the Celery
#   worker reads its own settings copy at worker startup
#   (load_settings_overrides_sync), so worker sweeps need a worker restart.
# - celery_worker_concurrency is consumed when the Celery worker process starts.
# - celery_log_level/log_format configure startup logging in the API and worker.
# - db_pool_timeout_seconds/db_statement_timeout_ms configure SQLAlchemy
#   engines; startup rebuilds the engines in the API and worker processes.
# secret_key is handled separately via rotate_secret_key().
RESTART_REQUIRED_KEYS = {
    "history_retention_enabled",
    "sync_run_retention_days",
    "audit_log_retention_days",
    "retention_batch_size",
    "celery_worker_concurrency",
    "celery_log_level",
    "log_format",
    "db_pool_timeout_seconds",
    "db_statement_timeout_ms",
}

# Keys that can be changed at runtime without restart.
RUNTIME_CONFIG_KEYS = [
    k for k in USER_CONFIG_KEYS if k not in RESTART_REQUIRED_KEYS and k != "secret_key"
]


def _validate_updates_before_commit(
    incoming: dict[str, Any], settings_obj: Settings | None = None
) -> None:
    """Validate *incoming* against a throwaway Settings copy (no DB writes).

    Mutates ``incoming["app_url"]`` to its origin-normalized form when
    present. Raises ``BadRequestError`` for unknown keys or any value the
    live ``Settings`` model would reject on assignment (invalid app_url,
    out-of-range ints, bad enum values, ...), so a rejected update can
    never partially commit.
    """
    from src.app.constants import ENV_ONLY_CONFIG_KEYS

    allowed = user_config_keys()
    env_only = [k for k in incoming if k in ENV_ONLY_CONFIG_KEYS]
    if env_only:
        key = sorted(env_only)[0]
        raise BadRequestError(
            f"Setting '{key}' is deployment-only (environment/bootstrap) and cannot "
            "be updated in Settings; set it in the deployment environment and restart."
        )
    unknown = [k for k in incoming if k not in allowed]
    if unknown:
        raise BadRequestError(f"Unknown setting: {unknown[0]}")

    if "app_url" in incoming:
        try:
            incoming["app_url"] = validate_app_url(str(incoming["app_url"]))
        except InvalidServerUrlError as exc:
            raise BadRequestError(str(exc)) from exc

    sensitive_keys = _sensitive_user_keys()
    candidate = (settings_obj or settings_source()).model_copy(deep=True)
    try:
        for key, value in incoming.items():
            # Explicit null clears a sensitive key; validate as empty.
            if value is None and key in sensitive_keys:
                value = ""
            # Keys of factories registered after the Settings class was
            # built have no model field to validate against; the schema
            # layer passes them through as extras, so bounds-check them
            # here (string values only, same ceiling as sensitive fields).
            if key in type(candidate).model_fields:
                setattr(candidate, key, value)
            elif not isinstance(value, str) or len(value) > 4096:
                raise BadRequestError(f"Invalid settings value for '{key}'")
    except ValidationError as exc:
        errors = exc.errors()
        detail = errors[0].get("msg", "Invalid settings value") if errors else str(exc)
        raise BadRequestError(f"Invalid settings value: {detail}") from exc

    # Cross-field validation: enabling OIDC requires the three core values.
    if candidate.oidc_enabled and not (
        candidate.oidc_issuer_url and candidate.oidc_client_id and candidate.oidc_redirect_uri
    ):
        raise BadRequestError(
            "OIDC requires an issuer URL, client ID, and redirect URI when enabled"
        )

    # Store/return the validated, normalized values (e.g. stripped OIDC
    # strings, coerced booleans/ints) rather than the raw request values.
    for key, value in list(incoming.items()):
        if value is not None and key in type(candidate).model_fields:
            incoming[key] = getattr(candidate, key)


class SettingsService:
    """Service layer for settings management.

    Encapsulates all business logic for reading, writing, and encrypting
    configuration values. The API layer should only handle HTTP concerns.
    """

    def __init__(self, settings_obj: Settings | None = None) -> None:
        """Bind the service to the settings snapshot it reads and mutates.

        The composition root (``get_settings_service``) passes nothing and
        keeps the process-wide instance; tests and embedded callers pass an
        isolated ``Settings()`` so nothing leaks into the singleton.
        """
        self._settings: Settings = settings_obj if settings_obj is not None else settings_source()

    # ── Internal Helpers ──────────────────────────────────────────

    def _decrypt_plaintext(self, value: str) -> str:
        """Decrypt a stored sensitive config value to its plaintext.

        Returns an empty string when the value cannot be decrypted (foreign key
        material, migration leftovers) so the caller falls back to re-encrypting.
        """
        try:
            return decrypt_token(value)
        except DecryptionError:
            return ""

    def _parse_trusted_proxies(self, value: str) -> list[str]:
        """Parse comma-separated CIDR list or JSON array from config table."""
        from src.app.core.trusted_proxies import parse_trusted_proxies

        return parse_trusted_proxies(value)

    def _build_settings_snapshot(
        self, overrides: dict[str, str], *, restart_required: list[str] | None = None
    ) -> SettingsSnapshot:
        """Build the settings read model from DB overrides + code defaults."""
        behind_proxy_str = overrides.get("behind_proxy", str(self._settings.behind_proxy).lower())
        behind_proxy = behind_proxy_str.lower() in ("true", "1", "yes")

        trusted_proxies_str = overrides.get("trusted_proxies", "")
        trusted_proxies = self._parse_trusted_proxies(trusted_proxies_str)

        sp_cache_default = str(self._settings.source_playlist_cache_ttl_seconds)
        ex_cache_default = str(self._settings.explore_cache_ttl_seconds)
        req_auth_default = str(self._settings.require_auth)
        req_auth_val = overrides.get("require_auth", req_auth_default).lower()

        payload: dict[str, Any] = {
            "ytmusic_auth_set": bool(overrides.get("ytmusic_auth", self._settings.ytmusic_auth)),
            "yt_dlp_timeout": int(
                overrides.get("yt_dlp_timeout", str(self._settings.yt_dlp_timeout))
            ),
            "ytmusic_explore_timeout_seconds": int(
                overrides.get(
                    "ytmusic_explore_timeout_seconds",
                    str(self._settings.ytmusic_explore_timeout_seconds),
                )
            ),
            "celery_log_level": str(
                overrides.get("celery_log_level", self._settings.celery_log_level)
            ).lower(),
            "log_format": str(overrides.get("log_format", self._settings.log_format)).lower(),
            "celery_worker_concurrency": int(
                overrides.get(
                    "celery_worker_concurrency", str(self._settings.celery_worker_concurrency)
                )
            ),
            "db_pool_timeout_seconds": int(
                overrides.get(
                    "db_pool_timeout_seconds", str(self._settings.db_pool_timeout_seconds)
                )
            ),
            "db_statement_timeout_ms": int(
                overrides.get(
                    "db_statement_timeout_ms", str(self._settings.db_statement_timeout_ms)
                )
            ),
            "source_playlist_cache_ttl_seconds": int(
                overrides.get("source_playlist_cache_ttl_seconds", sp_cache_default)
            ),
            "explore_cache_ttl_seconds": int(
                overrides.get("explore_cache_ttl_seconds", ex_cache_default)
            ),
            "session_ttl_hours": int(
                overrides.get("session_ttl_hours", str(self._settings.session_ttl_hours))
            ),
            "max_bulk_operations": int(
                overrides.get("max_bulk_operations", str(self._settings.max_bulk_operations))
            ),
            "history_retention_enabled": _truthy(
                overrides.get("history_retention_enabled", self._settings.history_retention_enabled)
            ),
            "sync_run_retention_days": int(
                overrides.get(
                    "sync_run_retention_days", str(self._settings.sync_run_retention_days)
                )
            ),
            "audit_log_retention_days": int(
                overrides.get(
                    "audit_log_retention_days", str(self._settings.audit_log_retention_days)
                )
            ),
            "retention_batch_size": int(
                overrides.get("retention_batch_size", str(self._settings.retention_batch_size))
            ),
            "behind_proxy": behind_proxy,
            "trusted_proxies": trusted_proxies,
            "require_auth": req_auth_val in ("true", "1", "yes"),
            "app_url": overrides.get("app_url", self._settings.app_url),
            "plex_client_id": overrides.get("plex_client_id", self._settings.plex_client_id),
            "secret_key_set": bool(overrides.get("secret_key", self._settings.secret_key)),
            "oidc_enabled": _truthy(overrides.get("oidc_enabled", self._settings.oidc_enabled)),
            "oidc_issuer_url": overrides.get("oidc_issuer_url", self._settings.oidc_issuer_url),
            "oidc_client_id": overrides.get("oidc_client_id", self._settings.oidc_client_id),
            "oidc_client_secret_set": bool(
                overrides.get("oidc_client_secret", self._settings.oidc_client_secret)
            ),
            "oidc_redirect_uri": overrides.get(
                "oidc_redirect_uri", self._settings.oidc_redirect_uri
            ),
            "oidc_allowed_groups": overrides.get(
                "oidc_allowed_groups", self._settings.oidc_allowed_groups
            ),
            "restart_required": list(restart_required or []),
        }
        # Target credential fields, projected from factory metadata:
        # sensitive keys surface only as ``<key>_set`` booleans (their
        # values never leave the server), others as plain strings.
        metadata = TargetRegistry.list_target_metadata()
        for target in metadata:
            for field in target["config_fields"]:
                key = field["key"]
                current = overrides.get(key, getattr(self._settings, key, "") or "")
                if field["sensitive"]:
                    payload[f"{key}_set"] = bool(current)
                else:
                    payload[key] = current
        return SettingsSnapshot(values=payload, target_metadata=metadata)

    # ── Public API ────────────────────────────────────────────────

    async def is_configured(self, *, session: AsyncSession | None = None) -> bool:
        """Whether a secret_key config row already exists (setup completed).

        Row-presence detection only -- the stored value is not decrypted or
        format-checked, so wrapping stored secrets later cannot break this.
        """
        async with session_scope(session) as session:
            stmt = select(Config).where(Config.key == "secret_key")
            result = await session.execute(stmt)
            existing = result.scalar_one_or_none()
            return bool(existing and existing.value)

    async def setup_initial_config(
        self, secret_key: str, require_auth: bool, *, session: AsyncSession | None = None
    ) -> tuple[bool, str]:
        """Configure initial system settings (first boot only).

        Returns (success, message).
        """
        # Validate secret_key length
        if len(secret_key) < 32:
            return False, "Secret key must be at least 32 characters"

        async with session_scope(session) as session:
            # Check if already configured
            stmt = select(Config).where(Config.key == "secret_key")
            result = await session.execute(stmt)
            existing = result.scalar_one_or_none()

            if existing and existing.value:
                return False, "Setup already completed"

            # Store initial config. The master key is stored wrapped
            # (wrapped:v1) when AMPY3_SECRET_WRAP_KEY is configured, and as
            # legacy plaintext otherwise.
            config_keys = {
                "secret_key": _stored_secret_value(secret_key, self._settings),
                "require_auth": str(require_auth).lower(),
            }

            for key, value in config_keys.items():
                stmt = select(Config).where(Config.key == key)
                result = await session.execute(stmt)
                row = result.scalar_one_or_none()

                if row:
                    row.value = value
                    row.updated_at = datetime.now(UTC)
                else:
                    session.add(Config(key=key, value=value, updated_at=datetime.now(UTC)))

            try:
                await session.commit()
            except IntegrityError:
                # A concurrent setup POST won the race to the secret_key row.
                await session.rollback()
                return False, "Setup already completed"

        # Update in-memory settings object so subsequent requests see the new values
        self._settings.secret_key = secret_key
        self._settings.require_auth = require_auth
        self._settings.note_overrides_applied()
        reset_crypto_caches()

        # Setup completes the configured transition: burn the bootstrap token
        # and align the local stub session with the persisted auth choice.
        invalidate_setup_token()
        await _align_local_stub(require_auth)

        # Persist the configured flag before publishing, so a worker starting
        # later doesn't miss the signal.
        from src.app.services import get_valkey_client

        valkey = get_valkey_client()
        await valkey.set("app:configured", "1")
        await valkey.publish("app:configured", "1")

        return True, "Setup completed. Please log in."

    async def get_settings(self, *, session: AsyncSession | None = None) -> SettingsSnapshot:
        """Return current settings (env defaults merged with DB overrides)."""
        async with session_scope(session) as session:
            stmt = select(Config).where(Config.key.in_(user_config_keys()))
            result = await session.execute(stmt)
            rows = result.scalars().all()
            overrides = {row.key: row.value for row in rows}
        return self._build_settings_snapshot(overrides)

    async def update_settings(
        self, updates: dict[str, Any], *, session: AsyncSession | None = None
    ) -> SettingsSnapshot:
        """Update settings and persist to database.

        Returns the new settings state (with additive ``restart_required``
        metadata naming saved keys that apply after a worker restart).
        """
        from src.app.constants import ENV_ONLY_CONFIG_KEYS

        submitted_env_only = sorted(k for k in updates if k in ENV_ONLY_CONFIG_KEYS)
        if submitted_env_only:
            key = submitted_env_only[0]
            raise BadRequestError(
                f"Setting '{key}' is deployment-only (environment/bootstrap) and cannot "
                "be updated in Settings; set it in the deployment environment and restart."
            )

        sensitive_user_keys = _sensitive_user_keys()
        incoming: dict[str, Any] = {}
        for key, value in updates.items():
            if value is None:
                # Explicit null clears a sensitive key; for other fields null
                # keeps the existing value (legacy omitted-like behavior).
                if key in sensitive_user_keys:
                    incoming[key] = None
                continue
            if key in sensitive_user_keys and isinstance(value, str) and value.strip() == "":
                # Blank/omitted keeps the existing sensitive value.
                continue
            incoming[key] = value
        if not incoming:
            # Blank sensitive values and non-sensitive nulls mean "keep": an
            # otherwise-empty request is a no-op rather than an error.
            if updates and all(
                (value is None and key not in sensitive_user_keys)
                or (key in sensitive_user_keys and isinstance(value, str) and value.strip() == "")
                for key, value in updates.items()
            ):
                return await self.get_settings(session=session)
            raise BadRequestError("No settings provided")

        # The secret key must not be changed in place: every other sensitive value
        # is encrypted with it, so a plain write would make them undecryptable.
        if "secret_key" in incoming:
            raise BadRequestError("Use rotate_secret_key() to change the secret key")

        # Enabling auth requires a usable secret key to sign sessions with;
        # without one the app would derive a well-known signing key.
        if _truthy(incoming.get("require_auth")) and len(self._settings.secret_key or "") < 32:
            raise BadRequestError(
                "Cannot enable require_auth without a usable secret key (at least "
                "32 characters). Complete setup or rotate the secret key first."
            )

        was_require_auth = self._settings.require_auth

        # Validate the merged update BEFORE any DB write/commit.
        _validate_updates_before_commit(incoming, self._settings)

        # Persisted restart-required keys are allowed (never rejected): the
        # response reports which saved keys need a worker restart to apply.
        restart_keys = sorted(k for k in incoming if k in RESTART_REQUIRED_KEYS)

        # Encrypt sensitive tokens before storage
        async with session_scope(session) as session:
            for key, value in incoming.items():
                if key not in user_config_keys():
                    raise BadRequestError(f"Unknown setting: {key}")

                stmt = select(Config).where(Config.key == key)
                result = await session.execute(stmt)
                row = result.scalar_one_or_none()

                is_sensitive = key in sensitive_config_keys()
                is_clear = value is None and is_sensitive
                if is_clear:
                    str_value = ""
                elif isinstance(value, list):
                    # Convert lists to comma-separated strings for storage
                    str_value = ",".join(str(v).strip() for v in value if v)
                else:
                    str_value = str(value)

                if is_sensitive:
                    if is_clear:
                        # Explicit null clears the stored secret by storing an
                        # empty (never plaintext) value; keep the row so a
                        # legacy env import cannot resurrect it.
                        pass
                    elif str_value:
                        # Fernet is non-deterministic: re-encrypting an unchanged token
                        # would produce a new ciphertext, churning the config
                        # fingerprint and resetting sync targets. Keep the stored
                        # ciphertext when the plaintext is unchanged.
                        if row and row.value and str_value == self._decrypt_plaintext(row.value):
                            continue
                        str_value = encrypt_token(str_value) or str_value
                    else:
                        continue
                else:
                    # For non-sensitive keys, skip write if value is unchanged
                    # to avoid churning the config fingerprint and resetting targets.
                    if row and row.value == str_value:
                        continue

                if row:
                    row.value = str_value
                    row.updated_at = datetime.now(UTC)
                else:
                    session.add(Config(key=key, value=str_value, updated_at=datetime.now(UTC)))

            # Rewrap-on-next-write: a legacy plaintext master key is stored
            # wrapped once a wrap key is configured. Compared on plaintext
            # and skipped when already wrapped, so repeat settings writes
            # do not churn the row (or the config fingerprint) -- Fernet
            # ciphertext is non-deterministic and must never be compared
            # directly. Only runs when a wrap key is present.
            wrap_key = _wrap_key()
            if wrap_key:
                stmt = select(Config).where(Config.key == "secret_key")
                secret_result = await session.execute(stmt)
                secret_row = secret_result.scalar_one_or_none()
                if secret_row and secret_row.value and not is_wrapped_secret_key(secret_row.value):
                    plaintext = unwrap_secret_key(secret_row.value, wrap_key)
                    if plaintext:
                        secret_row.value = wrap_secret_key(plaintext, wrap_key)
                        secret_row.updated_at = datetime.now(UTC)

            await session.commit()

            stmt = select(Config).where(Config.key.in_(user_config_keys()))
            result = await session.execute(stmt)
            rows = result.scalars().all()
            overrides = {row.key: row.value for row in rows}

        self._settings.load_overrides(overrides)

        await _sync_local_stub_after_auth_change(was_require_auth, self._settings.require_auth)

        return self._build_settings_snapshot(overrides, restart_required=restart_keys)

    async def rotate_secret_key(
        self, new_secret_key: str | None = None, *, session: AsyncSession | None = None
    ) -> tuple[bool, str, str | None]:
        """Rotate the secret key and re-encrypt all sensitive config values.

        Returns (success, message, new_secret_key_if_auto_generated).

        Every sensitive value must decrypt under the current key before anything
        is changed. Values, ``user_sessions.plex_token`` rows, and the master
        key (rewrapped under the current wrap key when one is configured) are
        committed in one transaction, and only then does the working key
        switch. Old keys are not stored.
        """
        # Generate or validate new secret key
        if new_secret_key is not None:
            if len(new_secret_key) < 32:
                return False, "Secret key must be at least 32 characters", None
            auto_generated = False
        else:
            # Generate a 64-character hex string (32 random bytes)
            new_secret_key = secrets.token_hex(32)
            auto_generated = True

        async with session_scope(session) as session:
            # Get all sensitive config keys that need re-encryption
            stmt = select(Config).where(Config.key.in_(sensitive_config_keys()))
            result = await session.execute(stmt)
            rows = result.scalars().all()

            # Decrypt every value with the OLD key first. A single undecryptable
            # value aborts the whole rotation: replacing the master key while
            # leaving old ciphertext in place would permanently strand credentials.
            decrypted_values: dict[str, str] = {}
            undecryptable: list[str] = []
            for row in rows:
                if not row.value:
                    continue
                try:
                    decrypted_values[row.key] = decrypt_token(row.value)
                except DecryptionError:
                    undecryptable.append(row.key)

            if undecryptable:
                keys_str = ", ".join(sorted(undecryptable))
                return (
                    False,
                    f"Cannot rotate the secret key: failed to decrypt {keys_str}. "
                    "Re-enter these credentials in Settings and retry.",
                    None,
                )

            # Session rows carry Plex tokens encrypted under the current
            # master key too (user_sessions.plex_token). Decrypt every one
            # up front -- like the config values above, a single
            # undecryptable session token aborts the rotation rather than
            # stranding live sessions -- then re-encrypt them under the new
            # key in this same transaction, so existing logins survive
            # rotation instead of being force-revoked.
            stmt = select(UserSession)
            session_result = await session.execute(stmt)
            session_rows = session_result.scalars().all()
            decrypted_session_tokens: dict[str, str] = {}
            undecryptable_sessions = 0
            for srow in session_rows:
                stored_token = getattr(srow, "plex_token", "") or ""
                if not stored_token:
                    continue
                try:
                    decrypted_session_tokens[srow.id] = decrypt_token(stored_token)
                except DecryptionError:
                    undecryptable_sessions += 1

            if undecryptable_sessions:
                return (
                    False,
                    "Cannot rotate the secret key: failed to decrypt "
                    "user_sessions.plex_token. Re-enter these credentials in "
                    "Settings (or log in again) and retry.",
                    None,
                )

            # Integration connections hold write-only secrets as a JSON map of
            # declared key -> Fernet ciphertext. Decrypt every value up front
            # for the same abort-rather-than-strand reason: replacing the master
            # key while leaving old ciphertext would permanently lose the
            # Dispatch token.
            stmt = select(IntegrationConnection)
            integration_result = await session.execute(stmt)
            integration_rows = integration_result.scalars().all()
            decrypted_integration_secrets: dict[int, dict[str, str]] = {}
            undecryptable_integration_ids: list[int] = []
            for irow in integration_rows:
                stored = dict(irow.secrets or {})
                decrypted: dict[str, str] = {}
                for secret_name, secret_value in stored.items():
                    if not secret_value:
                        continue
                    try:
                        decrypted[secret_name] = decrypt_token(secret_value)
                    except DecryptionError:
                        undecryptable_integration_ids.append(irow.id)
                        break
                else:
                    if decrypted:
                        decrypted_integration_secrets[irow.id] = decrypted

            if undecryptable_integration_ids:
                ids_str = ", ".join(
                    str(connection_id)
                    for connection_id in sorted(set(undecryptable_integration_ids))
                )
                return (
                    False,
                    "Cannot rotate the secret key: failed to decrypt "
                    f"integration_connection.secrets for connection(s) {ids_str}. "
                    "Re-enter these credentials in Settings and retry.",
                    None,
                )

            # Encrypt with an explicit key so the working key stays unchanged
            # until the new ciphertext and the master key are committed together.
            for row in rows:
                plaintext = decrypted_values.get(row.key)
                if plaintext is None:
                    continue
                row.value = encrypt_token_with_key(plaintext, new_secret_key)
                row.updated_at = datetime.now(UTC)

            for srow in session_rows:
                plaintext = decrypted_session_tokens.get(srow.id)
                if plaintext is None:
                    continue
                srow.plex_token = encrypt_token_with_key(plaintext, new_secret_key)

            for irow in integration_rows:
                decrypted = decrypted_integration_secrets.get(irow.id)
                if not decrypted:
                    continue
                # Reassign the whole map: in-place JSON mutation is not tracked.
                irow.secrets = {
                    secret_name: encrypt_token_with_key(plaintext, new_secret_key) or ""
                    for secret_name, plaintext in decrypted.items()
                }

            # Update the secret_key row itself in the same transaction as
            # the re-encrypted values, rewrapped under the current wrap key
            # when one is configured (wrapped:v1 form).
            stmt = select(Config).where(Config.key == "secret_key")
            result = await session.execute(stmt)
            secret_row = result.scalar_one_or_none()
            stored_new_secret = _stored_secret_value(new_secret_key, self._settings)
            if secret_row:
                secret_row.value = stored_new_secret
                secret_row.updated_at = datetime.now(UTC)
            else:
                session.add(
                    Config(
                        key="secret_key",
                        value=stored_new_secret,
                        updated_at=datetime.now(UTC),
                    )
                )

            await session.commit()

        # Only after a successful commit switch the working key.
        self._settings.secret_key = new_secret_key
        self._settings.note_overrides_applied()
        reset_crypto_caches()

        return (
            True,
            "Secret key rotated successfully. All sensitive config re-encrypted.",
            (new_secret_key if auto_generated else None),
        )

    async def get_overrides(self, *, session: AsyncSession | None = None) -> dict[str, str]:
        """Get all config overrides from the database."""
        async with session_scope(session) as session:
            stmt = select(Config).where(Config.key.in_(user_config_keys()))
            result = await session.execute(stmt)
            rows = result.scalars().all()
            return {row.key: row.value for row in rows}


# Module-level singleton
_settings_service: SettingsService | None = None


def get_settings_service() -> SettingsService:
    """Get the global SettingsService instance."""
    global _settings_service
    if _settings_service is None:
        _settings_service = SettingsService()
    return _settings_service


def reset_settings_service() -> None:
    """Reset the SettingsService instance (for testing)."""
    global _settings_service
    _settings_service = None
