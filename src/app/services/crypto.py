"""Token encryption at rest using MultiFernet (AES-128-CBC + HMAC).

Key rotation is supported via MultiFernet:
- Encryption always uses the PRIMARY (first) key
- Decryption tries all keys in order (newest to oldest)
- Key rotation: add new key to front, call rotate() on existing tokens

The secret_key IS the encryption master key. It derives the Fernet key via
HKDF (domain-separated per purpose). At rest in the config table it may be
*wrapped* under the deployment-only ``AMPY3_SECRET_WRAP_KEY`` env var: the
stored form is ``wrapped:v1:<fernet-ciphertext>`` where the wrapping Fernet
key is itself HKDF-derived from the wrap key with its own domain-separated
purpose, so it shares no key material with token encryption or session
signing. Legacy plaintext stored values keep working (with a loud
``secret_key stored unwrapped`` warning on each settings load) and are
rewrapped on the next write when a wrap key is configured.
A wrapped value with a missing or wrong wrap key fails closed with
``DecryptionError`` -- the ciphertext is never used as the master key.
"""

import base64
import logging
import sys

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.app.settings_context import current_settings

logger = logging.getLogger(__name__)

# Caches are keyed by the master secret they were derived from: a settings
# scope with a different secret_key (tests, a rotated key) never reuses
# another context's cipher material. None means "nothing cached".
_MULTIFERNET: tuple[str, MultiFernet] | None = None
_SESSION_KEY: tuple[str, bytes] | None = None
_OIDC_STATE_KEY: tuple[str, bytes] | None = None

# Stored master-key format when a wrap key is configured.
WRAPPED_SECRET_PREFIX = "wrapped:v1:"
WRAP_KEY_PURPOSE = b"secret-key-wrap-v1"


def reset_crypto_caches() -> None:
    """Clear cached MultiFernet and session signing keys so they are re-derived
    when the SECRET_KEY changes (e.g., after rotation).

    Also drops the cached YouTube Music auth payload when that module is
    already loaded: it was decrypted under the previous master key, so the
    next caller must re-read it under the current key.
    """
    global _MULTIFERNET, _SESSION_KEY, _OIDC_STATE_KEY
    _MULTIFERNET = None
    _SESSION_KEY = None
    _OIDC_STATE_KEY = None
    ytauth = sys.modules.get("src.app.services.ytauth")
    if ytauth is not None:
        try:
            ytauth.invalidate_ytmusic_auth_cache()
        except Exception:  # noqa: BLE001 - cache drop must never break a reset
            logger.debug(
                "Could not invalidate ytmusic auth cache during crypto reset", exc_info=True
            )


def _derive_key(purpose: bytes, secret_key: str | None = None) -> bytes:
    """Derive a 32-byte key from SECRET_KEY using HKDF with domain separation.

    Pass ``secret_key`` to derive from an explicit key instead of the
    current working key.
    """
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=purpose,
    )
    key_material = current_settings().secret_key if secret_key is None else secret_key
    return hkdf.derive(key_material.encode())


def _fernet_for(secret_key: str) -> Fernet:
    """Build a Fernet cipher for an explicit secret key."""
    key = _derive_key(b"fernet-token-encryption", secret_key)
    return Fernet(base64.urlsafe_b64encode(key))


def _resolve_wrap_key(wrap_key: str | None) -> str:
    """Resolve a wrap key argument: ``None`` means the settings/env value
    (``AMPY3_SECRET_WRAP_KEY``); an explicit ``""`` means no wrap key."""
    if wrap_key is None:
        return getattr(current_settings(), "ampy3_secret_wrap_key", "") or ""
    return wrap_key or ""


def _fernet_for_wrap_key(wrap_key: str) -> Fernet:
    """Build the wrapping Fernet from the deployment wrap key.

    HKDF domain separation (``WRAP_KEY_PURPOSE``) keeps the wrapping key
    independent of the token-encryption and session-signing keys derived
    from the same or related material.
    """
    key = _derive_key(WRAP_KEY_PURPOSE, wrap_key)
    return Fernet(base64.urlsafe_b64encode(key))


def is_wrapped_secret_key(value: str | None) -> bool:
    """Whether a stored ``secret_key`` value uses the ``wrapped:v1:`` form."""
    if not value:
        return False
    return value.startswith(WRAPPED_SECRET_PREFIX)


def _warn_unwrapped_secret() -> None:
    logger.warning(
        "secret_key stored unwrapped: the master key is stored in plaintext "
        "in the config table. Set AMPY3_SECRET_WRAP_KEY in the environment "
        "and save settings (or rotate the secret key) so it is rewrapped "
        "(wrapped:v1) at rest."
    )


def wrap_secret_key(secret_key: str, wrap_key: str | None = None) -> str:
    """Return the stored form of the master key.

    With a wrap key configured this is ``wrapped:v1:<fernet-ciphertext>``;
    without one the legacy plaintext form is returned unchanged (existing
    deployments keep working until a wrap key is introduced).
    """
    if not secret_key:
        return secret_key
    resolved = _resolve_wrap_key(wrap_key)
    if not resolved:
        return secret_key
    ciphertext = _fernet_for_wrap_key(resolved).encrypt(secret_key.encode()).decode()
    return f"{WRAPPED_SECRET_PREFIX}{ciphertext}"


def unwrap_secret_key(stored: str, wrap_key: str | None = None) -> str:
    """Return the plaintext master key for a stored ``secret_key`` value.

    Legacy plaintext values pass through (logging the loud unwrapped
    warning). Wrapped values are decrypted under the wrap key; a missing or
    wrong wrap key raises ``DecryptionError`` -- the ciphertext is never
    returned as a fallback key.
    """
    if not stored:
        return stored
    if not is_wrapped_secret_key(stored):
        _warn_unwrapped_secret()
        return stored
    resolved = _resolve_wrap_key(wrap_key)
    if not resolved:
        raise DecryptionError(
            "Stored secret_key is wrapped (wrapped:v1) but AMPY3_SECRET_WRAP_KEY "
            "is not configured; refusing to use the wrapped ciphertext as the "
            "master key. Set AMPY3_SECRET_WRAP_KEY to the value the secret was "
            "wrapped with."
        )
    ciphertext = stored[len(WRAPPED_SECRET_PREFIX) :]
    try:
        return _fernet_for_wrap_key(resolved).decrypt(ciphertext.encode()).decode()
    except InvalidToken:
        raise DecryptionError(
            "Failed to unwrap stored secret_key: AMPY3_SECRET_WRAP_KEY is wrong "
            "or the stored wrapped value is corrupted. Refusing to use the "
            "wrapped ciphertext as the master key."
        ) from None


# Aliases matching the encrypt/decrypt vocabulary used elsewhere in this module.
encrypt_secret_key = wrap_secret_key
decrypt_secret_key = unwrap_secret_key


def _get_multifernet() -> MultiFernet:
    """Get or create the MultiFernet instance using current secret_key.

    The key is derived via HKDF with purpose "fernet-token-encryption".
    For key rotation, this would return MultiFernet([new_key, old_key, ...]).
    Currently returns a single-key MultiFernet; rotation support can be
    added by maintaining a list of historical keys in the config table.

    An empty SECRET_KEY is a hard error, as for the sibling key
    derivations below: deriving from an empty secret would produce a
    well-known Fernet key anyone can reproduce.
    """
    global _MULTIFERNET
    _require_secret("token encryption")
    secret = current_settings().secret_key
    cached = _MULTIFERNET
    if cached is None or cached[0] != secret:
        cached = (secret, MultiFernet([_fernet_for(secret)]))
        _MULTIFERNET = cached
    # Return the local tuple: another thread may have swapped the global for a
    # different secret between the assignment and this return.
    return cached[1]


def get_session_signing_key() -> bytes:
    """Get the session signing key derived via HKDF.

    Used for HMAC-SHA256 session cookie signing.

    An empty SECRET_KEY is a hard error: the derived key would be a
    well-known HKDF output anyone can reproduce, letting an attacker forge
    a signed cookie for any (e.g. predictable) session ID. Refusing to
    derive closes that path even on a misconfigured deployment.
    """
    secret = current_settings().secret_key
    if not secret:
        raise RuntimeError(
            "SECRET_KEY is not set; refusing to derive a session signing key "
            "from an empty secret. Complete setup first."
        )
    global _SESSION_KEY
    cached = _SESSION_KEY
    if cached is None or cached[0] != secret:
        cached = (secret, _derive_key(b"session-signing", secret))
        _SESSION_KEY = cached
    return cached[1]


def _require_secret(purpose_label: str) -> None:
    if not current_settings().secret_key:
        raise RuntimeError(
            f"SECRET_KEY is not set; refusing to derive a {purpose_label} key "
            "from an empty secret. Complete setup first."
        )


def get_csrf_signing_key() -> bytes:
    """Domain-separated HMAC key for signed CSRF tokens.

    Derived via HKDF with its own purpose so CSRF signatures share no key
    material with session-cookie signatures (``session-signing``) even
    though both ultimately derive from the master secret. An empty secret
    is a hard error, exactly as for session signing. Deliberately uncached:
    derivation is two SHA-256 compressions, and deriving from the live
    ``settings.secret_key`` each time means a rotation is visible to the
    very next token check without depending on cache resets.
    """
    _require_secret("CSRF signing")
    return _derive_key(b"csrf-signing-v1")


def get_oidc_state_signing_key() -> bytes:
    """Get the OIDC state-cookie signing key derived via HKDF.

    Used for the HMAC-SHA256 signature over the short-lived OIDC flow
    state cookie (state, verifier, nonce, next). Domain-separated from
    session signing and CSRF keys so signatures cannot be replayed across
    purposes. Cached and cleared by reset_crypto_caches(); an empty
    SECRET_KEY is a hard error (fail closed rather than derive a
    well-known key).
    """
    _require_secret("OIDC state signing")
    global _OIDC_STATE_KEY
    secret = current_settings().secret_key
    cached = _OIDC_STATE_KEY
    if cached is None or cached[0] != secret:
        cached = (secret, _derive_key(b"oidc-state-signing-v1", secret))
        _OIDC_STATE_KEY = cached
    return cached[1]


def get_pin_binding_key() -> bytes:
    """Domain-separated HMAC key for server-side Plex PIN bindings.

    The stored PIN binding is ``HMAC(key, client_id:pin_id:pin_code)``
    under this key: unlike a bare SHA-256 of a low-entropy 4-character PIN
    code, the digest cannot be brute-forced offline from a leaked Valkey
    dump without the master secret. Empty secret fails closed.
    """
    _require_secret("PIN binding")
    return _derive_key(b"plex-pin-binding-v1")


def encrypt_token(token: str | None) -> str | None:
    """Encrypt a token for storage in the database.

    Returns a URL-safe base64-encoded Fernet token.
    """
    if not token:
        return token
    multifernet = _get_multifernet()
    return multifernet.encrypt(token.encode()).decode()


def encrypt_token_with_key(token: str | None, secret_key: str) -> str | None:
    """Encrypt with an explicit key without changing the working key.

    Secret-key rotation uses this so the in-memory key is only switched
    after all re-encrypted values and the new master key are committed.
    """
    if not token:
        return token
    return _fernet_for(secret_key).encrypt(token.encode()).decode()


def decrypt_token(encrypted: str) -> str:
    """Decrypt a token from the database.

    All stored tokens are Fernet-encrypted; an invalid key or corrupted
    payload raises DecryptionError to fail loudly on key rotation
    or misconfiguration.
    """
    if not encrypted:
        return encrypted
    return _decrypt_with(_get_multifernet(), encrypted)


def rotate_token(encrypted: str) -> str:
    """Re-encrypt an existing token with the current primary key.

    Used during key rotation to migrate tokens to the newest key.
    """
    if not encrypted:
        return encrypted
    multifernet = _get_multifernet()
    return multifernet.rotate(encrypted.encode()).decode()


def _decrypt_with(multifernet: MultiFernet, encrypted: str) -> str:
    try:
        return multifernet.decrypt(encrypted.encode()).decode()
    except InvalidToken:
        raise DecryptionError(
            "Failed to decrypt token: invalid key or corrupted data. "
            "This may indicate the secret_key was rotated without re-encryption. "
            "Re-enter the credential in Settings, or run key rotation."
        ) from None


class DecryptionError(Exception):
    """Raised when token decryption fails."""
