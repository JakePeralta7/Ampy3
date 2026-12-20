"""Request/response schemas for the session-only API-token endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ApiTokenCreate(BaseModel):
    """Mint request: name, optional scopes and optional expiry."""

    name: str = Field(min_length=1, max_length=100)
    scopes: list[Literal["read", "write"]] | None = None
    expires_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class ApiTokenRotate(BaseModel):
    """Rotation request: optional expiry for the replacement token."""

    expires_at: datetime | None = None


class ApiTokenCreated(BaseModel):
    """One-time mint response. The plaintext token is never returned again."""

    id: int
    name: str
    token: str
    scopes: list[str]
    expires_at: datetime
    created_at: datetime


class ApiTokenOut(BaseModel):
    """Token metadata for list views (no secret material)."""

    id: int
    name: str
    scopes: list[str]
    last_used_at: datetime | None
    expires_at: datetime
    revoked_at: datetime | None
    created_at: datetime
    age_days: int
    days_until_expiry: int
    rotation_due: bool
    rotation_reasons: list[str]
