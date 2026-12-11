"""Shared startup logic for API and worker.

Centralizes config loading and startup validation so both entry points
(API lifespan, Celery worker) stay in sync without duplicating the
environment/DB merge and SECRET_KEY gate.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any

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
# once setup completes. Setting the deployment env var AMPY3_SETUP_TOKEN
# replaces the generated token with a stable, operator-chosen one.

_GENERATED_SETUP_TOKEN: str | None = None
_SETUP_TOKEN_INVALIDATED = False


def get_or_create_setup_token(settings_obj: Any | None = None) -> str | None:
    """Return the active setup token, generating (and logging) one if needed.

    Returns None once the token has been invalidated by a completed setup.
    An AMPY3_SETUP_TOKEN env override takes precedence over the generated
    token.
    """
    global _GENERATED_SETUP_TOKEN
    if _SETUP_TOKEN_INVALIDATED:
        return None
    s = settings_obj or default_settings
    env_token = getattr(s, "ampy3_setup_token", "") or ""
    if env_token:
        return env_token
    if _GENERATED_SETUP_TOKEN is None:
        _GENERATED_SETUP_TOKEN = secrets.token_urlsafe(32)
        logger.warning(
            "Ampy3 setup token for this boot: %s "
            "(valid until setup completes or the process restarts; keep it secret)",
            _GENERATED_SETUP_TOKEN,
        )
    return _GENERATED_SETUP_TOKEN


def verify_setup_token(candidate: Any, settings_obj: Any | None = None) -> bool:
    """Constant-time check of a presented setup token (header or body field)."""
    if _SETUP_TOKEN_INVALIDATED or not candidate:
        return False
    expected = get_or_create_setup_token(settings_obj)
    if not expected:
        return False
    try:
        candidate_bytes = candidate if isinstance(candidate, bytes) else candidate.encode()
        return secrets.compare_digest(candidate_bytes, expected.encode())
    except AttributeError, TypeError, UnicodeEncodeError, ValueError:
        return False


def invalidate_setup_token() -> None:
    """Burn the setup token once the instance is configured."""
    global _GENERATED_SETUP_TOKEN, _SETUP_TOKEN_INVALIDATED
    _GENERATED_SETUP_TOKEN = None
    _SETUP_TOKEN_INVALIDATED = True


def reset_setup_token_state() -> None:
    """Restore a fresh token state (tests only)."""
    global _GENERATED_SETUP_TOKEN, _SETUP_TOKEN_INVALIDATED
    _GENERATED_SETUP_TOKEN = None
    _SETUP_TOKEN_INVALIDATED = False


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
