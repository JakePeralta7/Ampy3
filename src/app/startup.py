"""Shared startup logic for API and worker.

Centralizes config loading and startup validation so both entry points
(API lifespan, Celery worker) stay in sync without duplicating the
environment/DB merge and SECRET_KEY gate.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from quoin_auth import SetupTokenPolicy

# Bootstrap owner: the startup loader reads the config table and applies the
# overrides to this process Settings object. Request and worker code resolves
# settings through src.app.settings_context instead of importing it.
from src.app.settings import settings as default_settings

logger = logging.getLogger(__name__)


def overrides_indicate_configured(overrides: dict[str, str]) -> bool:
    """Whether raw config rows say the instance is configured.

    Detection is deliberately by row existence only: a secret_key row is
    present, whatever its stored value looks like. The value is not
    decrypted or inspected here, so this stays correct whatever wrapping
    later applies to stored secrets.
    """
    return "secret_key" in overrides


_UNSET = object()


def resolve_configured(state: Any = None, settings_obj: Any | None = None) -> bool:
    """Resolve configured-ness for a request, honoring recorded state.

    ``app.state.configured`` -- recorded by the lifespan from row existence
    (`overrides_indicate_configured`) -- is authoritative when present,
    *even when False*: a usable ``SECRET_KEY`` supplied via the environment
    must never override an explicit unconfigured verdict (no secret_key
    config row means no persisted setup, whatever the working key holds).
    The working-secret fallback applies only when no state was recorded
    (pre-lifespan direct calls in tests).
    """
    explicit = getattr(state, "configured", _UNSET) if state is not None else _UNSET
    if explicit is not _UNSET:
        return bool(explicit)
    s = settings_obj or default_settings
    return bool(getattr(s, "secret_key", ""))


# -- One-time setup bootstrap token --------------------------------------
#
# While unconfigured, the setup endpoint is the only writable API route and
# anyone who can reach the port could claim the instance. A per-process
# token generated at unconfigured startup (and printed to the server log
# only -- never returned by any API response) gates that first POST. It
# rotates on every process restart while unconfigured and is invalidated
# once setup completes. There is no environment override: the minted
# per-boot token is always the active token while unconfigured.
#
# Failed verification attempts are budgeted globally per token: the
# SETUP_TOKEN_MAX_FAILURES-th failure invalidates the token for this
# process (restart to mint a new one). The counter resets on mint, on a
# successful verification, and on invalidation. Attempts are warning-logged
# with counts only -- never the presented or expected token value.

SETUP_TOKEN_MAX_FAILURES = 10

_SETUP_TOKEN_LOCK = threading.RLock()
_SETUP_TOKEN_POLICY = SetupTokenPolicy(SETUP_TOKEN_MAX_FAILURES)

# Raw token (returned/logged once at mint time) and the policy's hashed
# state stay separate: the policy never sees or stores the raw value.
_GENERATED_SETUP_TOKEN: str | None = None
_SETUP_TOKEN_HASH: str | None = None
_SETUP_TOKEN_INVALIDATED = False
_FAILED_SETUP_ATTEMPTS = 0


class _SetupTokenState:
    """``SetupTokenState`` view over the module globals above.

    The policy mutates the hashed token, the global attempt budget and the
    completion stamp through this adapter, so the process-wide state (and
    the RLock that guards it) keeps its pre-package shape.
    """

    completed_at: datetime | None = None

    @property
    def token_hash(self) -> str | None:
        return _SETUP_TOKEN_HASH

    @token_hash.setter
    def token_hash(self, value: str | None) -> None:
        global _SETUP_TOKEN_HASH
        _SETUP_TOKEN_HASH = value

    @property
    def attempts(self) -> int:
        return _FAILED_SETUP_ATTEMPTS

    @attempts.setter
    def attempts(self, value: int) -> None:
        global _FAILED_SETUP_ATTEMPTS
        _FAILED_SETUP_ATTEMPTS = value


_SETUP_TOKEN_STATE = _SetupTokenState()


def get_or_create_setup_token() -> str | None:
    """Return the active setup token, generating (and logging) one if needed.

    The token is always the per-boot generated value: there is no
    environment override. Returns None once the token has been invalidated
    (by a completed setup or by exhausting the failed-attempt budget).
    Minting a new generated token resets the failed-attempt counter.
    """
    global _GENERATED_SETUP_TOKEN
    with _SETUP_TOKEN_LOCK:
        if _SETUP_TOKEN_INVALIDATED:
            return None
        if _GENERATED_SETUP_TOKEN is None:
            _GENERATED_SETUP_TOKEN = _SETUP_TOKEN_POLICY.mint(_SETUP_TOKEN_STATE)
            logger.warning(
                "Ampy3 setup token for this boot: %s "
                "(valid until setup completes, the attempt budget is exhausted, "
                "or the process restarts; keep it secret)",
                _GENERATED_SETUP_TOKEN,
            )
        return _GENERATED_SETUP_TOKEN


def verify_setup_token(candidate: Any) -> bool:
    """Constant-time check of a presented setup token (header or body field).

    A correct token resets the failure count. Each failed attempt against a
    live token is warning-logged with its count (no token value); the
    ``SETUP_TOKEN_MAX_FAILURES``-th failure invalidates the token for this
    process until restart. Attempts against an already-invalidated token
    simply fail without counting.
    """
    with _SETUP_TOKEN_LOCK:
        if _SETUP_TOKEN_INVALIDATED:
            return False
        expected = get_or_create_setup_token()
        if not expected:
            return False
        presented: Any = candidate
        if isinstance(candidate, bytes):
            try:
                presented = candidate.decode()
            except UnicodeDecodeError:
                presented = None
        if _SETUP_TOKEN_POLICY.verify(_SETUP_TOKEN_STATE, presented):
            _SETUP_TOKEN_STATE.attempts = 0
            return True
        _SETUP_TOKEN_POLICY.record_failure(_SETUP_TOKEN_STATE)
        logger.warning(
            "setup token attempt failed (%s/%s)",
            _FAILED_SETUP_ATTEMPTS,
            SETUP_TOKEN_MAX_FAILURES,
        )
        if _SETUP_TOKEN_HASH is None:
            invalidate_setup_token()
            logger.warning(
                "setup token invalidated after %s failed attempts; restart Ampy3 to mint a new one",
                SETUP_TOKEN_MAX_FAILURES,
            )
        return False


def invalidate_setup_token() -> None:
    """Burn the setup token once the instance is configured."""
    global \
        _GENERATED_SETUP_TOKEN, \
        _SETUP_TOKEN_HASH, \
        _SETUP_TOKEN_INVALIDATED, \
        _FAILED_SETUP_ATTEMPTS
    with _SETUP_TOKEN_LOCK:
        _GENERATED_SETUP_TOKEN = None
        _SETUP_TOKEN_HASH = None
        _SETUP_TOKEN_INVALIDATED = True
        _FAILED_SETUP_ATTEMPTS = 0


def reset_setup_token_state() -> None:
    """Restore a fresh token state, as a process restart would (tests only)."""
    global \
        _GENERATED_SETUP_TOKEN, \
        _SETUP_TOKEN_HASH, \
        _SETUP_TOKEN_INVALIDATED, \
        _FAILED_SETUP_ATTEMPTS
    with _SETUP_TOKEN_LOCK:
        _GENERATED_SETUP_TOKEN = None
        _SETUP_TOKEN_HASH = None
        _SETUP_TOKEN_INVALIDATED = False
        _FAILED_SETUP_ATTEMPTS = 0


def _legacy_env_entries(
    environ: Mapping[str, str] | None = None,
) -> list[tuple[str, str, str]]:
    """Return ``(setting_key, env_var_name, raw_value)`` for deprecated env vars present.

    The keys are ALL UI-owned runtime settings (static keys plus factory
    target keys, see constants.ui_owned_config_keys()): every one is filtered
    from the live Settings env source and is only eligible for the one-time
    startup import when its config row is absent. Names are matched
    case-insensitively like pydantic-settings; the uppercase spelling wins
    when both forms exist. Values are never logged.
    """
    import os

    from src.app.constants import ui_owned_config_keys

    env = os.environ if environ is None else environ
    ui_keys = ui_owned_config_keys()
    found: dict[str, tuple[str, str]] = {}
    for name, value in env.items():
        key = name.lower()
        if key in ui_keys and (key not in found or name == key.upper()):
            found[key] = (name, value)
    return [(key, found[key][0], found[key][1]) for key in sorted(found)]


def _warn_legacy_env_present(entries: list[tuple[str, str, str]]) -> None:
    """Warn (variable names only, never values) that deprecated env vars exist."""
    if not entries:
        return
    names = ", ".join(sorted({name for _, name, _ in entries}))
    logger.warning(
        "Deprecated environment variable(s) for UI-managed settings are present; "
        "each is imported once when no stored value exists and is ignored thereafter: %s",
        names,
    )


def _prepare_legacy_env_import(
    settings_obj: Any,
    existing_keys: set[str],
    entries: list[tuple[str, str, str]],
) -> tuple[dict[str, str], dict[str, Any]]:
    """Validate legacy env values and build stored/plaintext import maps.

    Only keys with no config row are imported. Sensitive values are encrypted
    with the working secret key (never stored plaintext); invalid values are
    skipped with a names-only warning. Returns ``(stored, plaintext)``.
    """
    from pydantic import ValidationError

    from src.app.constants import sensitive_config_keys

    sensitive = sensitive_config_keys()
    candidate = settings_obj.model_copy(deep=True)
    stored: dict[str, str] = {}
    plain: dict[str, Any] = {}
    for key, env_name, raw_value in entries:
        if key in existing_keys:
            continue
        if key == "secret_key":
            # Never auto-import the master key: a config row with secret_key
            # marks the instance configured and would bypass the first-run
            # setup wizard/token gate. The setup wizard owns the master key.
            logger.warning(
                "Ignoring deprecated environment variable %s: the master key is "
                "setup-owned (complete the setup wizard; SECRET_KEY env is not read)",
                env_name,
            )
            continue
        if raw_value == "":
            # Blank legacy env values equal unset for the moved settings.
            continue
        if key in type(candidate).model_fields:
            try:
                setattr(candidate, key, raw_value)
                validated = getattr(candidate, key)
            except ValidationError:
                logger.warning(
                    "Ignoring deprecated environment variable %s: invalid value for "
                    "UI-managed setting '%s'",
                    env_name,
                    key,
                )
                continue
        else:
            from src.app.settings import _runtime_target_keys

            if key not in _runtime_target_keys():
                logger.warning(
                    "Ignoring deprecated environment variable %s: invalid value for "
                    "UI-managed setting '%s'",
                    env_name,
                    key,
                )
                continue
            if len(raw_value) > 4096:
                logger.warning(
                    "Ignoring deprecated environment variable %s: invalid value for "
                    "UI-managed setting '%s'",
                    env_name,
                    key,
                )
                continue
            setattr(candidate, key, raw_value)
            validated = getattr(candidate, key)
        if (isinstance(validated, str) and validated == "") or (
            isinstance(validated, list) and not validated
        ):
            continue
        if key in sensitive:
            if not (getattr(settings_obj, "secret_key", "") or ""):
                logger.warning(
                    "Skipping one-time import of deprecated environment variable %s: "
                    "no usable secret_key to encrypt setting '%s'",
                    env_name,
                    key,
                )
                continue
            from src.app.services.crypto import encrypt_token_with_key

            try:
                stored_value = encrypt_token_with_key(str(validated), settings_obj.secret_key)
            except Exception:
                logger.warning(
                    "Skipping one-time import of deprecated environment variable %s: "
                    "encryption failed for setting '%s'",
                    env_name,
                    key,
                )
                continue
            if not stored_value:
                continue
            stored[key] = stored_value
            plain[key] = validated
        else:
            if isinstance(validated, list):
                # Match settings_service.update_settings storage encoding.
                value_str = ",".join(str(v).strip() for v in validated if v)
            elif isinstance(validated, bool):
                value_str = "true" if validated else "false"
            else:
                value_str = str(validated)
            stored[key] = value_str
            plain[key] = validated
    return stored, plain


async def _maybe_import_legacy_env_async(
    session: Any, settings_obj: Any, overrides: dict[str, str]
) -> tuple[dict[str, str], dict[str, Any]]:
    entries = _legacy_env_entries()
    if not entries:
        return {}, {}
    _warn_legacy_env_present(entries)
    stored, plain = _prepare_legacy_env_import(settings_obj, set(overrides), entries)
    if not stored:
        return {}, {}
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from src.app.models import Config

    now = datetime.now(UTC)
    for key, value in stored.items():
        session.add(Config(key=key, value=value, updated_at=now))
    try:
        await session.commit()
    except IntegrityError:
        # Another process imported first: roll back and use the stored rows.
        await session.rollback()
        rows = (await session.execute(select(Config))).scalars().all()
        imported_stored = {row.key: row.value for row in rows if row.key in stored}
        imported_plain = {k: v for k, v in plain.items() if k in imported_stored}
        return imported_stored, imported_plain
    return stored, plain


def _maybe_import_legacy_env_sync(
    session: Any, settings_obj: Any, overrides: dict[str, str]
) -> tuple[dict[str, str], dict[str, Any]]:
    entries = _legacy_env_entries()
    if not entries:
        return {}, {}
    _warn_legacy_env_present(entries)
    stored, plain = _prepare_legacy_env_import(settings_obj, set(overrides), entries)
    if not stored:
        return {}, {}
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from src.app.models import Config

    now = datetime.now(UTC)
    for key, value in stored.items():
        session.add(Config(key=key, value=value, updated_at=now))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        rows = session.execute(select(Config)).scalars().all()
        imported_stored = {row.key: row.value for row in rows if row.key in stored}
        imported_plain = {k: v for k, v in plain.items() if k in imported_stored}
        return imported_stored, imported_plain
    return stored, plain


async def load_settings_overrides_async(settings_obj: Any | None = None) -> dict[str, str]:
    """Load user-editable settings from the config table (async, for API lifespan).

    Merges DB-stored values over environment defaults. Sensitive keys are
    decrypted before being applied to the settings object. Returns the raw
    (still-encrypted) overrides so callers can tell whether the instance has
    already been set up.
    """
    s = settings_obj or default_settings
    from sqlalchemy import select

    from src.app.db import AsyncSessionLocal
    from src.app.models import Config

    async with AsyncSessionLocal() as session:
        stmt = select(Config)
        result = await session.execute(stmt)
        rows = result.scalars().all()
        overrides = {row.key: row.value for row in rows}
        if overrides:
            s.load_overrides(overrides)
        imported_stored, imported_plain = await _maybe_import_legacy_env_async(
            session, s, overrides
        )

    if imported_stored:
        overrides.update(imported_stored)
        for key, value in imported_plain.items():
            setattr(s, key, value)

    return overrides


def load_settings_overrides_sync(settings_obj: Any | None = None) -> dict[str, str] | None:
    """Load user-editable settings from the config table (sync, for worker bootstrap).

    Best-effort: returns None when the DB cannot be read (e.g. schema not migrated yet).
    Returns the raw overrides dict on success, or None on any exception.
    """
    s = settings_obj or default_settings
    try:
        from sqlalchemy import select

        from src.app.db import SessionLocal
        from src.app.models import Config

        with SessionLocal() as session:
            rows = session.execute(select(Config)).scalars().all()
            overrides = {row.key: row.value for row in rows}
            if overrides:
                s.load_overrides(overrides)
            imported_stored, imported_plain = _maybe_import_legacy_env_sync(session, s, overrides)
        if imported_stored:
            overrides.update(imported_stored)
            for key, value in imported_plain.items():
                setattr(s, key, value)
        return overrides
    except Exception as exc:  # pragma: no cover - startup best effort
        # Don't warn for expected "table doesn't exist" errors on fresh installs
        # (schema not migrated yet). Only log unexpected errors.
        error_msg = str(exc).lower()
        missing_table = "does not exist" in error_msg and (
            "relation" in error_msg or "table" in error_msg
        )
        if missing_table:
            logger.debug("Config table not yet created (schema not migrated): %s", exc)
        else:
            logger.warning("Could not load settings overrides: %s", exc)
        return None


def enforce_startup_gate(
    settings_obj: Any | None = None, *, allow_unconfigured: bool = False
) -> None:
    """Fail closed when the app is not configured with a usable SECRET_KEY.

    ``SECRET_KEY`` keys both the session signing and the at-rest token
    encryption, so an empty (or too short) key would silently encrypt
    credentials with a well-known value.

    The check runs *after* DB-stored settings are applied because the working
    key lives in the ``config`` table. A fresh install has no key yet: set
    ``allow_unconfigured=True`` so it can boot into the setup wizard. A
    configured instance with an unusable key still fails hard.
    """
    s = settings_obj or default_settings

    # A stored secret_key that could not be unwrapped (wrapped:v1 with a
    # missing/wrong AMPY3_SECRET_WRAP_KEY) fails closed even if an env
    # SECRET_KEY happens to be usable: the DB master is authoritative and
    # its ciphertext must never stand in for it.
    if "secret_key" in (getattr(s, "failed_decryptions", set()) or set()):
        raise RuntimeError(
            "Stored secret_key could not be unwrapped (wrapped:v1). "
            "AMPY3_SECRET_WRAP_KEY is missing or wrong for the stored value; "
            "set the original AMPY3_SECRET_WRAP_KEY in the environment."
        )

    has_key = bool(s.secret_key)
    has_usable_key = has_key and len(s.secret_key) >= 32

    if has_usable_key:
        return

    if has_key:
        raise RuntimeError(
            "SECRET_KEY must be at least 32 characters. "
            'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
        )

    # No key at all: if instance is configured (DB has secret_key row), fail hard.
    # allow_unconfigured=True only for fresh installs (no secret_key in DB).
    if not allow_unconfigured:
        raise RuntimeError(
            "APP_ENV=production requires SECRET_KEY (at least 32 characters). "
            'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
        )


def validate_worker_startup(configured: bool | None, settings_obj: Any | None = None) -> None:
    """Validate worker-specific startup requirements after loading config.

    Fresh install (configured=False) may boot to allow setup wizard.
    Unknown DB state (configured=None) allows boot for schema migration.
    Only configured instances (True) with missing keys in production fail closed.
    """
    s = settings_obj or default_settings

    # If the secret_key row existed in DB but couldn't be decrypted (e.g.
    # SECRET_KEY rotated without re-encryption), we cannot proceed safely.
    failed = getattr(s, "failed_decryptions", set()) or set()
    if "secret_key" in failed:
        raise RuntimeError(
            "Failed to decrypt the stored SECRET_KEY from the config table. "
            "This usually means the deployment SECRET_KEY changed, or the stored "
            "secret_key is wrapped (wrapped:v1) and AMPY3_SECRET_WRAP_KEY is "
            "missing or wrong. Set the original SECRET_KEY / AMPY3_SECRET_WRAP_KEY "
            "in the environment, or clear the 'secret_key' row from the "
            "config table and reconfigure via the setup wizard."
        )

    # Fresh install (False) and unknown state (None) may boot to allow setup wizard.
    # Only configured instances (True) require a usable secret_key.
    if configured is True and (not s.secret_key or len(s.secret_key) < 32):
        raise RuntimeError(
            "SECRET_KEY must be at least 32 characters. "
            'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
        )

    # If other sensitive values failed to decrypt while the instance is
    # configured, the worker cannot safely process syncs that need those tokens.
    if configured is True and failed:
        raise RuntimeError(
            "Failed to decrypt one or more sensitive config values: "
            f"{', '.join(sorted(failed))}. "
            "Restore the original SECRET_KEY or re-enter these values in Settings."
        )
