"""Config fingerprint utility for detecting target-setting changes."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping

from sqlalchemy import select

from src.app.db import SessionLocal
from src.app.models import Config

# Only target config keys change how a cached sync target is constructed
# (the registered factories' REQUIRED_KEYS) or how its stored credentials
# decrypt (``secret_key``). Hashing the whole config table meant any
# unrelated settings write (session TTL, app URL, ...) invalidated every
# cached target instance; the targeted set keeps invalidation exact. A
# secret-key rotation rewrites these rows' ciphertext (and the wrapped
# ``secret_key`` row itself), so rotation still changes the fingerprint
# through this set. The set is derived from factory metadata at call
# time so a new target's keys churn the fingerprint with no edit here.


def target_fingerprint_keys() -> frozenset[str]:
    """Fingerprint-relevant config keys, derived from factory metadata."""
    import src.app.core.targets  # noqa: F401 — trigger factory registration
    from src.app.core.targets.registry import TargetRegistry

    keys: set[str] = {"secret_key"}
    for target in TargetRegistry.list_target_metadata():
        keys.update(target["required_keys"])
    return frozenset(keys)


def __getattr__(name: str) -> frozenset[str]:
    # PEP 562: TARGET_FINGERPRINT_KEYS derives at access time (see
    # target_fingerprint_keys); runtime code calls the function directly.
    if name == "TARGET_FINGERPRINT_KEYS":
        return target_fingerprint_keys()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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


def _fingerprint_for_rows(
    rows: Iterable[tuple[str, str | None]], keys: Iterable[str] | None = None
) -> str:
    """Fingerprint target-relevant config rows (pure; unit-testable)."""
    key_set = frozenset(keys) if keys is not None else target_fingerprint_keys()
    present: Mapping[str, str | None] = {key: value for key, value in rows if key in key_set}
    hasher = hashlib.sha256()
    for key in sorted(key_set):
        _frame(hasher, key, present.get(key))
    return hasher.hexdigest()


def _config_fingerprint() -> str:
    """Hash the target-relevant config keys to detect target-setting changes.

    Returns a SHA-256 hex digest over the length-prefixed framing of every
    key in :func:`target_fingerprint_keys` (present values from the
    ``config`` table, absent rows framed as missing). Used by
    ``TargetService`` to self-invalidate cached target instances and by
    sync tasks to detect when DB-backed settings/crypto must be reloaded.
    """
    keys = target_fingerprint_keys()
    with SessionLocal() as db:
        rows = db.execute(
            select(Config.key, Config.value)
            .where(Config.key.in_(sorted(keys)))
            .order_by(Config.key)
        ).all()
    return _fingerprint_for_rows([(key, value) for key, value in rows], keys)


__all__ = [
    "_config_fingerprint",
    "_fingerprint_for_rows",
    "target_fingerprint_keys",
]
