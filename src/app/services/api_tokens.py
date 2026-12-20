"""API-token lifecycle: mint, list, revoke and rotate.

Only the SHA-256 digest is persisted (models.ApiToken); the plaintext is
returned exactly once from create_token/rotate_token and is never stored,
logged or included in a read model. Expiry is mandatory: 90 days by default,
at most 365 days from now. Rotation is create-then-revoke in one
transaction, so the old token stays valid until the new one exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.api_tokens import generate_token, hash_token, normalize_scopes
from src.app.core.errors import NotFoundError, ValidationFailedError
from src.app.models import ApiToken

DEFAULT_EXPIRY_DAYS = 90
MAX_EXPIRY_DAYS = 365
#: Rotation reminders: token older than this, or expiring within this window.
ROTATION_AGE_DAYS = 90
ROTATION_EXPIRY_DAYS = 30


def as_utc(value: datetime) -> datetime:
    """Return value timezone-aware UTC (SQLite drivers drop tzinfo)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class CreatedApiToken:
    """One-time result of minting: carries the only plaintext copy."""

    id: int
    name: str
    token: str
    scopes: tuple[str, ...]
    expires_at: datetime
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ApiTokenView:
    """Safe read model: metadata plus computed rotation hints, no secret."""

    id: int
    name: str
    scopes: tuple[str, ...]
    last_used_at: datetime | None
    expires_at: datetime
    revoked_at: datetime | None
    created_at: datetime
    age_days: int
    days_until_expiry: int
    rotation_due: bool
    rotation_reasons: tuple[str, ...]


def normalize_name(name: str) -> str:
    """Trim and validate a token label."""
    value = name.strip()
    if not value:
        raise ValidationFailedError("name must not be blank")
    return value


def normalize_expiry(expires_at: datetime | None, *, now: datetime | None = None) -> datetime:
    """Validate an optional expiry: default 90 days, future, at most 365 days."""
    current = now or datetime.now(UTC)
    if expires_at is None:
        return current + timedelta(days=DEFAULT_EXPIRY_DAYS)
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise ValidationFailedError("expires_at must include a timezone")
    expiry = expires_at.astimezone(UTC)
    if expiry <= current:
        raise ValidationFailedError("expires_at must be in the future")
    if expiry > current + timedelta(days=MAX_EXPIRY_DAYS):
        raise ValidationFailedError("expires_at must be at most 365 days from now")
    return expiry


def _created(row: ApiToken, plaintext: str) -> CreatedApiToken:
    return CreatedApiToken(
        id=row.id,
        name=row.name,
        token=plaintext,
        scopes=tuple(normalize_scopes(row.scopes)),
        expires_at=as_utc(row.expires_at),
        created_at=as_utc(row.created_at),
    )


def _view(row: ApiToken, now: datetime) -> ApiTokenView:
    created_at = as_utc(row.created_at)
    expires_at = as_utc(row.expires_at)
    age_days = max(0, (now - created_at).days)
    days_until_expiry = (expires_at - now).days
    reasons: list[str] = []
    if row.revoked_at is None:
        if age_days >= ROTATION_AGE_DAYS:
            reasons.append("age")
        if expires_at <= now:
            reasons.append("expired")
        elif days_until_expiry <= ROTATION_EXPIRY_DAYS:
            reasons.append("expiry")
    return ApiTokenView(
        id=row.id,
        name=row.name,
        scopes=tuple(normalize_scopes(row.scopes)),
        last_used_at=as_utc(row.last_used_at) if row.last_used_at is not None else None,
        expires_at=expires_at,
        revoked_at=as_utc(row.revoked_at) if row.revoked_at is not None else None,
        created_at=created_at,
        age_days=age_days,
        days_until_expiry=days_until_expiry,
        rotation_due=bool(reasons),
        rotation_reasons=tuple(reasons),
    )


async def create_token(
    db: AsyncSession,
    *,
    owner_id: str,
    name: str,
    scopes: object = None,
    expires_at: datetime | None = None,
) -> CreatedApiToken:
    """Mint a token for owner_id; the plaintext is returned once."""
    plaintext = generate_token()
    row = ApiToken(
        owner_id=owner_id,
        name=normalize_name(name),
        token_hash=hash_token(plaintext),
        scopes=normalize_scopes(scopes),
        expires_at=normalize_expiry(expires_at),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _created(row, plaintext)


async def list_tokens(db: AsyncSession, *, owner_id: str) -> list[ApiTokenView]:
    """Every token (including revoked/expired ones) owned by owner_id."""
    rows = (
        (
            await db.execute(
                select(ApiToken)
                .where(ApiToken.owner_id == owner_id)
                .order_by(ApiToken.created_at.desc(), ApiToken.id.desc())
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    return [_view(row, now) for row in rows]


async def _owned(db: AsyncSession, owner_id: str, token_id: int) -> ApiToken:
    row = await db.get(ApiToken, token_id)
    if row is None or row.owner_id != owner_id:
        raise NotFoundError("API token not found")
    return row


async def revoke_token(db: AsyncSession, *, owner_id: str, token_id: int) -> None:
    """Soft-revoke one owned token; revocation is immediate on the next request."""
    row = await _owned(db, owner_id, token_id)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await db.commit()


async def rotate_token(
    db: AsyncSession,
    *,
    owner_id: str,
    token_id: int,
    expires_at: datetime | None = None,
) -> CreatedApiToken:
    """Atomically mint a replacement and revoke the old token.

    The new token keeps the old name/scopes; its expiry is the requested one
    or a fresh 90-day default. Returns the new plaintext exactly once.
    """
    row = await _owned(db, owner_id, token_id)
    now = datetime.now(UTC)
    if row.revoked_at is not None or as_utc(row.expires_at) <= now:
        raise NotFoundError("API token not found")
    plaintext = generate_token()
    replacement = ApiToken(
        owner_id=owner_id,
        name=row.name,
        token_hash=hash_token(plaintext),
        scopes=list(normalize_scopes(row.scopes)),
        expires_at=normalize_expiry(expires_at, now=now),
    )
    row.revoked_at = now
    db.add(replacement)
    await db.commit()
    await db.refresh(replacement)
    return _created(replacement, plaintext)
