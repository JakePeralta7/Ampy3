"""Request/response schemas for trusted CA certificate management."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_TRUSTED_CA_NAME_LENGTH = 100
MAX_TRUSTED_CA_CONTENT_LENGTH = 256 * 1024


class TrustedCACreate(BaseModel):
    """Add one trusted CA bundle: display name plus PEM certificate content."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=MAX_TRUSTED_CA_NAME_LENGTH)
    content: str = Field(min_length=1, max_length=MAX_TRUSTED_CA_CONTENT_LENGTH)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Name must not be blank")
        return stripped


class TrustedCAOut(BaseModel):
    """Trusted CA list item (no certificate content)."""

    id: int
    name: str
    fingerprint: str
    created_at: datetime


class TrustedCADetailOut(TrustedCAOut):
    """Trusted CA detail including canonical PEM content."""

    content: str
