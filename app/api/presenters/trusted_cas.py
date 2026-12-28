"""API presentation for trusted CA certificate responses."""

from __future__ import annotations

from app.models import TrustedCA
from app.schemas.trusted_cas import TrustedCADetailOut, TrustedCAOut


def trusted_ca_out(row: TrustedCA) -> TrustedCAOut:
    return TrustedCAOut(
        id=row.id,
        name=row.name,
        fingerprint=row.fingerprint,
        created_at=row.created_at,
    )


def trusted_ca_detail_out(row: TrustedCA) -> TrustedCADetailOut:
    return TrustedCADetailOut(
        id=row.id,
        name=row.name,
        fingerprint=row.fingerprint,
        content=row.content,
        created_at=row.created_at,
    )
