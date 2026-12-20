"""Map API-token domain dataclasses to HTTP schemas."""

from __future__ import annotations

from src.app.schemas.api_tokens import ApiTokenCreated, ApiTokenOut
from src.app.services.api_tokens import ApiTokenView, CreatedApiToken


def token_created_out(created: CreatedApiToken) -> ApiTokenCreated:
    return ApiTokenCreated(
        id=created.id,
        name=created.name,
        token=created.token,
        scopes=list(created.scopes),
        expires_at=created.expires_at,
        created_at=created.created_at,
    )


def token_out(view: ApiTokenView) -> ApiTokenOut:
    return ApiTokenOut(
        id=view.id,
        name=view.name,
        scopes=list(view.scopes),
        last_used_at=view.last_used_at,
        expires_at=view.expires_at,
        revoked_at=view.revoked_at,
        created_at=view.created_at,
        age_days=view.age_days,
        days_until_expiry=view.days_until_expiry,
        rotation_due=view.rotation_due,
        rotation_reasons=list(view.rotation_reasons),
    )
