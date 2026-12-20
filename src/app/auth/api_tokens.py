"""Bearer API-token authentication for the session middleware.

Plaintext tokens never reach the database: lookup is by SHA-256 digest and
the row must still be live (not revoked, not expired) and owned by the
current owner identity. An owner reset therefore invalidates every old
token without a hook -- the stored owner_id no longer matches.

authenticate_bearer is the middleware entry point: it opens its own session,
updates last_used_at at most once a minute (a failed update never fails the
request) and returns an immutable principal so nothing detached from the
closed session is read later.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Re-exported so callers can treat the auth module as the bearer entry point
# while the policy itself stays dependency-free in core.
from src.app.core.api_tokens import (
    SAFE_METHODS,
    TOKEN_PREFIX,
    TOKEN_SCOPES,
    generate_token,
    hash_token,
    is_csrf_never_exempt_path,
    is_token_forbidden_path,
    normalize_scopes,
    scopes_allow_method,
)
from src.app.db import AsyncSessionLocal
from src.app.models import ApiToken, Config

logger = logging.getLogger(__name__)

#: last_used_at writes are throttled to one per token per minute.
LAST_USED_THROTTLE = timedelta(minutes=1)
_OWNER_CONFIG_KEY = "owner_plex_user_id"


@dataclass(frozen=True, slots=True)
class TokenPrincipal:
    """Immutable identity of a validated bearer caller."""

    id: int
    owner_id: str
    name: str
    scopes: tuple[str, ...]
    expires_at: datetime


def as_utc(value: datetime) -> datetime:
    """Return value timezone-aware UTC (SQLite drivers drop tzinfo)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def is_live(row: ApiToken, *, now: datetime | None = None) -> bool:
    """Whether the row is neither revoked nor expired."""
    current = now or datetime.now(UTC)
    if row.revoked_at is not None:
        return False
    return as_utc(row.expires_at) > current


async def owner_id_from(db: AsyncSession) -> str | None:
    """The stored single-owner identity, or None before ownership exists."""
    row = (
        await db.execute(select(Config).where(Config.key == _OWNER_CONFIG_KEY))
    ).scalar_one_or_none()
    return row.value if row is not None else None


async def validate_token(db: AsyncSession, plaintext: str) -> ApiToken | None:
    """The live token owned by the current owner, else None (read-only)."""
    row = (
        await db.execute(select(ApiToken).where(ApiToken.token_hash == hash_token(plaintext)))
    ).scalar_one_or_none()
    if row is None or not is_live(row):
        return None
    owner_id = await owner_id_from(db)
    if not owner_id or row.owner_id != owner_id:
        return None
    return row


def principal_from(row: ApiToken) -> TokenPrincipal:
    """Snapshot a token row before its session closes or expires it."""
    return TokenPrincipal(
        id=row.id,
        owner_id=row.owner_id,
        name=row.name,
        scopes=tuple(normalize_scopes(row.scopes)),
        expires_at=as_utc(row.expires_at),
    )


async def authenticate_token(db: AsyncSession, plaintext: str) -> TokenPrincipal | None:
    """Validate the plaintext and throttle the last_used_at write."""
    row = await validate_token(db, plaintext)
    if row is None:
        return None
    result = principal_from(row)
    now = datetime.now(UTC)
    last_used = as_utc(row.last_used_at) if row.last_used_at is not None else None
    if last_used is None or now - last_used >= LAST_USED_THROTTLE:
        try:
            row.last_used_at = now
            await db.commit()
        except Exception:  # noqa: BLE001 - bookkeeping must never fail the request
            await db.rollback()
            logger.warning("Could not update API token last_used_at")
    return result


async def authenticate_bearer(plaintext: str) -> TokenPrincipal | None:
    """Resolve a bearer credential from the request, failing closed."""
    try:
        async with AsyncSessionLocal() as db:
            return await authenticate_token(db, plaintext)
    except Exception:  # noqa: BLE001 - an unreachable DB must not grant access
        logger.warning("API token validation failed", exc_info=True)
        return None
