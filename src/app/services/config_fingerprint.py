"""Config fingerprint utility for detecting target-setting changes."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping

from sqlalchemy import select

from src.app.db import SessionLocal
from src.app.models import Config

# Only these config keys change how a cached sync target is constructed
# (Plex/Jellyfin factories) or how its stored credentials decrypt
# (``secret_key``). Hashing the whole config table meant any unrelated
# settings write (session TTL, app URL, ...) invalidated every cached
# target instance; the targeted set keeps invalidation exact. A
# secret-key rotation rewrites these rows' ciphertext (and the wrapped
# ``secret_key`` row itself), so rotation still changes the fingerprint
# through this set.
TARGET_FINGERPRINT_KEYS: frozenset[str] = frozenset(
    {
        "plex_host",
        "plex_token",
        "jellyfin_server_url",
        "jellyfin_api_key",
        "jellyfin_user_id",
        "secret_key",
    }
)


def _frame(hasher: hashlib._Hash, key: str, value: str | None) -> None:
    """Length-prefixed framing for one key/value pair.

    Length prefixes make the encoding unambiguous (``a=bc`` + ``d`` can
    never collide with ``a=b`` + ``cd`` style splits across pairs), and a
    presence byte distinguishes an absent row from a present empty value.
    """
    key_bytes = key.encode("utf-8")
    hasher.update(len(key_bytes).to_bytes(8, "big"))
    hasher.update(key_bytes)
    if value is None:
        hasher.update(b"\x00")
        return
    hasher.update(b"\x01")
    value_bytes = value.encode("utf-8")
    hasher.update(len(value_bytes).to_bytes(8, "big"))
    hasher.update(value_bytes)


def _fingerprint_for_rows(rows: Iterable[tuple[str, str | None]]) -> str:
    """Fingerprint target-relevant config rows (pure; unit-testable)."""
    present: Mapping[str, str | None] = {
        key: value for key, value in rows if key in TARGET_FINGERPRINT_KEYS
    }
    hasher = hashlib.sha256()
    for key in sorted(TARGET_FINGERPRINT_KEYS):
        _frame(hasher, key, present.get(key))
    return hasher.hexdigest()


def _config_fingerprint() -> str:
    """Hash the target-relevant config keys to detect target-setting changes.

    Returns a SHA-256 hex digest over the length-prefixed framing of every
    key in :data:`TARGET_FINGERPRINT_KEYS` (present values from the
    ``config`` table, absent rows framed as missing). Used by
    ``TargetService`` to self-invalidate cached target instances and by
    sync tasks to detect when DB-backed settings/crypto must be reloaded.
    """
    with SessionLocal() as db:
        rows = db.execute(
            select(Config.key, Config.value)
            .where(Config.key.in_(sorted(TARGET_FINGERPRINT_KEYS)))
            .order_by(Config.key)
        ).all()
    return _fingerprint_for_rows([(key, value) for key, value in rows])


__all__ = ["TARGET_FINGERPRINT_KEYS", "_config_fingerprint", "_fingerprint_for_rows"]
