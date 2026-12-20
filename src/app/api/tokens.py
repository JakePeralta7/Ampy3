"""Session-only API-token management (hub ADR 0022).

Minting, listing, rotating and revoking tokens is an owner-session
operation: an API token can never manage tokens, and the auth-off local
stub cannot either (otherwise anyone reaching an open instance could mint
a credential that survives enabling auth). Bearer callers are rejected
earlier by the middleware forbidden-path guard; the dependency here is the
second, route-level line of defence.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from src.app.api.deps import CurrentUser, CurrentUserDep, DbSession
from src.app.api.presenters.api_tokens import token_created_out, token_out
from src.app.auth.api_tokens import owner_id_from
from src.app.core.errors import ForbiddenError
from src.app.schemas.api_tokens import (
    ApiTokenCreate,
    ApiTokenCreated,
    ApiTokenOut,
    ApiTokenRotate,
)
from src.app.services import api_tokens as token_service
from src.app.services.audit import log_event
from src.app.settings_context import current_settings

router = APIRouter(prefix="/tokens", tags=["api-tokens"])


async def require_owner_session(user: CurrentUserDep, db: DbSession) -> CurrentUser:
    """Only a real owner session may manage tokens."""
    if not current_settings().require_auth:
        raise ForbiddenError("API token management requires authentication to be enabled")
    if user.auth_method != "session" or user.session_id is None:
        raise ForbiddenError("API token management requires an owner session")
    owner_id = await owner_id_from(db)
    if owner_id is None or user.plex_user_id != owner_id:
        raise ForbiddenError("API token management requires the owner session")
    return user


OwnerSessionDep = Annotated[CurrentUser, Depends(require_owner_session)]


@router.get("", response_model=list[ApiTokenOut], operation_id="list_api_tokens")
async def list_api_tokens(
    user: OwnerSessionDep,
    db: DbSession,
) -> list[ApiTokenOut]:
    """List the owner tokens with rotation hints (never the secret)."""
    views = await token_service.list_tokens(db, owner_id=user.plex_user_id)
    return [token_out(view) for view in views]


@router.post(
    "",
    response_model=ApiTokenCreated,
    status_code=201,
    operation_id="create_api_token",
)
async def create_api_token(
    body: ApiTokenCreate,
    user: OwnerSessionDep,
    db: DbSession,
) -> ApiTokenCreated:
    """Mint a token; the plaintext is returned exactly once."""
    created = await token_service.create_token(
        db,
        owner_id=user.plex_user_id,
        name=body.name,
        scopes=body.scopes,
        expires_at=body.expires_at,
    )
    await log_event(
        "api_token.created",
        f"API token created: {created.name}",
        resource_type="api_token",
        resource_id=str(created.id),
        details={
            "scopes": list(created.scopes),
            "expires_at": created.expires_at.isoformat(),
        },
    )
    return token_created_out(created)


@router.post(
    "/{token_id}/rotate",
    response_model=ApiTokenCreated,
    operation_id="rotate_api_token",
)
async def rotate_api_token(
    token_id: int,
    user: OwnerSessionDep,
    db: DbSession,
    body: ApiTokenRotate | None = None,
) -> ApiTokenCreated:
    """Atomically replace a token: new plaintext once, old token revoked."""
    created = await token_service.rotate_token(
        db,
        owner_id=user.plex_user_id,
        token_id=token_id,
        expires_at=body.expires_at if body is not None else None,
    )
    await log_event(
        "api_token.rotated",
        f"API token rotated: {created.name}",
        resource_type="api_token",
        resource_id=str(created.id),
        details={
            "revoked_token_id": token_id,
            "scopes": list(created.scopes),
            "expires_at": created.expires_at.isoformat(),
        },
    )
    return token_created_out(created)


@router.delete("/{token_id}", status_code=204, operation_id="revoke_api_token")
async def revoke_api_token(
    token_id: int,
    user: OwnerSessionDep,
    db: DbSession,
) -> Response:
    """Revoke one owned token immediately (idempotent soft revoke)."""
    await token_service.revoke_token(db, owner_id=user.plex_user_id, token_id=token_id)
    await log_event(
        "api_token.revoked",
        f"API token revoked: id={token_id}",
        resource_type="api_token",
        resource_id=str(token_id),
    )
    return Response(status_code=204)
