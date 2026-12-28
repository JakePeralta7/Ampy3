"""In-memory outbound TLS trust for Ampy3.

Ampy3 deploys ``web`` and ``worker`` as separate containers with no shared
writable app volume, so trusted custom CAs are not written to a host bundle
file. Rows live in PostgreSQL (``trusted_cas``) and each process builds an
in-memory ``ssl.SSLContext`` from certifi's public roots plus the configured
custom CAs, swapped atomically by reference assignment.

``tls_verify()`` returns ``True`` (the default public-root verification) when
no custom CAs are configured, or the loaded ``SSLContext`` when custom CAs are
present. It never returns ``False``: certificate verification is always
required.
"""

from __future__ import annotations

import ssl
from collections.abc import Iterable

import certifi

_custom_ca_context: ssl.SSLContext | None = None
_loaded_ca_digest: str | None = None
_context_initialized = False


def build_ssl_context(pem_contents: Iterable[str]) -> ssl.SSLContext | None:
    """Build a verified SSLContext with certifi roots plus custom CAs.

    Returns ``None`` when there are no custom CA contents (callers keep the
    default public-root verification). Invalid content raises so callers can
    reject it or fail closed to public roots without ever disabling
    verification.
    """
    contents = list(pem_contents)
    if not contents:
        return None
    context = ssl.create_default_context(cafile=certifi.where())
    for pem in contents:
        context.load_verify_locations(cadata=pem)
    return context


def set_custom_ca_context(context: ssl.SSLContext | None, *, digest: str | None = None) -> None:
    """Atomically publish the current custom-CA SSLContext."""
    global _custom_ca_context, _loaded_ca_digest, _context_initialized
    _custom_ca_context = context
    _loaded_ca_digest = digest
    _context_initialized = True


def tls_verify() -> bool | ssl.SSLContext:
    """The ``verify`` argument for outbound httpx clients (never ``False``)."""
    context = _custom_ca_context
    return True if context is None else context


def loaded_ca_digest() -> str | None:
    """Digest of the CA bundle currently published in this process."""
    return _loaded_ca_digest


def tls_context_initialized() -> bool:
    """Whether a CA bundle refresh has run in this process."""
    return _context_initialized


def reset_tls_context() -> None:
    """Clear the in-memory custom CA context (test helper)."""
    global _custom_ca_context, _loaded_ca_digest, _context_initialized
    _custom_ca_context = None
    _loaded_ca_digest = None
    _context_initialized = False


__all__ = [
    "build_ssl_context",
    "loaded_ca_digest",
    "reset_tls_context",
    "set_custom_ca_context",
    "tls_context_initialized",
    "tls_verify",
]
