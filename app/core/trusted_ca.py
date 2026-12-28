"""Strict PEM/X.509 parsing, canonicalisation and identity for trusted CAs.

Pure and dependency-light (cryptography + stdlib only): no database, HTTP or
settings imports. The Service layer stores the canonical PEM and fingerprint;
the TLS helper builds an in-memory ``ssl.SSLContext`` from the stored rows.

Rules:

- Input is bounded (non-empty, at most 256 KiB of UTF-8, at most 20 blocks)
  before any parsing work.
- Only ``CERTIFICATE`` PEM blocks are accepted. Private keys, certificate
  requests, PGP armour, arbitrary labels, garbage outside blocks, blank lines
  inside a block and unclosed/malformed blocks are rejected with fixed,
  content-free error messages.
- Every block must parse as an X.509 certificate. Certificates are not
  required to carry CA basic constraints or be currently valid.
- Certificates are deduplicated by DER digest, sorted deterministically by
  that digest, and re-encoded as canonical PEM (LF line endings, 64-column
  base64). The bundle fingerprint is the SHA-256 of the canonical PEM, so
  reordered, reformatted or duplicated submissions of the same certificates
  collapse to one bundle identity.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field

from cryptography import x509
from cryptography.hazmat.primitives import serialization

#: Hard limits applied before/while scanning the input.
MAX_CONTENT_BYTES = 256 * 1024
MAX_CERTIFICATES = 20

_BEGIN_CERTIFICATE = "-----BEGIN CERTIFICATE-----"
_END_CERTIFICATE = "-----END CERTIFICATE-----"

#: Fixed, user-safe validation messages (never echo submitted content).
EMPTY_MESSAGE = "Certificate content is required."
TOO_LARGE_MESSAGE = "Certificate content exceeds the 256 KiB limit."
TOO_MANY_MESSAGE = f"At most {MAX_CERTIFICATES} certificates are allowed."
PRIVATE_KEY_MESSAGE = "Private keys are not accepted; provide PEM-encoded certificates only."
INVALID_MESSAGE = "Content must be valid PEM-encoded X.509 certificate(s)."
MISSING_MESSAGE = "At least one PEM-encoded CERTIFICATE block is required."


class TrustedCAValidationError(ValueError):
    """Certificate content failed strict PEM/X.509 validation."""


@dataclass(frozen=True, slots=True)
class CanonicalCertificateBundle:
    """Canonical stored PEM plus its deterministic bundle fingerprint."""

    canonical_pem: str = field(repr=False)
    fingerprint: str
    certificate_count: int


def _reject_other_label(label: str) -> TrustedCAValidationError:
    if "PRIVATE KEY" in label:
        return TrustedCAValidationError(PRIVATE_KEY_MESSAGE)
    return TrustedCAValidationError(INVALID_MESSAGE)


def _extract_blocks(content: str) -> list[str]:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if current is None:
            if not line:
                continue
            if line == _BEGIN_CERTIFICATE:
                current = []
                continue
            if line.startswith("-----BEGIN ") and line.endswith("-----"):
                raise _reject_other_label(line[len("-----BEGIN ") : -5].strip())
            # Any non-empty line outside a block (including END markers or
            # trailing comments) is garbage and must be rejected.
            raise TrustedCAValidationError(INVALID_MESSAGE)
        if not line:
            raise TrustedCAValidationError(INVALID_MESSAGE)
        if line == _END_CERTIFICATE:
            if not current:
                raise TrustedCAValidationError(INVALID_MESSAGE)
            blocks.append(current)
            if len(blocks) > MAX_CERTIFICATES:
                raise TrustedCAValidationError(TOO_MANY_MESSAGE)
            current = None
            continue
        if line.startswith("-----"):
            raise TrustedCAValidationError(INVALID_MESSAGE)
        current.append(line)
    if current is not None:
        raise TrustedCAValidationError(INVALID_MESSAGE)
    if not blocks:
        raise TrustedCAValidationError(MISSING_MESSAGE)
    return ["\n".join(block) for block in blocks]


def canonicalize_certificate(content: str) -> CanonicalCertificateBundle:
    """Validate, parse, canonicalise and fingerprint submitted certificate content."""
    if not isinstance(content, str) or not content.strip():
        raise TrustedCAValidationError(EMPTY_MESSAGE)
    try:
        encoded = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise TrustedCAValidationError(INVALID_MESSAGE) from exc
    if len(encoded) > MAX_CONTENT_BYTES:
        raise TrustedCAValidationError(TOO_LARGE_MESSAGE)

    bodies = _extract_blocks(content)
    by_der_digest: dict[str, str] = {}
    for body in bodies:
        block = f"{_BEGIN_CERTIFICATE}\n{body}\n{_END_CERTIFICATE}\n"
        try:
            cert = x509.load_pem_x509_certificate(block.encode("ascii"))
            der = cert.public_bytes(serialization.Encoding.DER)
            pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii").strip()
        except Exception as exc:  # noqa: BLE001 - fixed message, never echo input
            raise TrustedCAValidationError(INVALID_MESSAGE) from exc
        digest = hashlib.sha256(der).hexdigest()
        by_der_digest.setdefault(digest, pem)

    ordered = [by_der_digest[digest] for digest in sorted(by_der_digest)]
    canonical = "\n".join(ordered) + "\n"
    fingerprint = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    return CanonicalCertificateBundle(
        canonical_pem=canonical,
        fingerprint=fingerprint,
        certificate_count=len(ordered),
    )


def bundle_digest(fingerprints: Iterable[str]) -> str:
    """Order-independent digest of the currently stored CA bundle identity."""
    digest = hashlib.sha256()
    for fingerprint in sorted({str(item) for item in fingerprints if str(item)}):
        digest.update(fingerprint.encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


__all__ = [
    "MAX_CERTIFICATES",
    "MAX_CONTENT_BYTES",
    "CanonicalCertificateBundle",
    "TrustedCAValidationError",
    "bundle_digest",
    "canonicalize_certificate",
]
