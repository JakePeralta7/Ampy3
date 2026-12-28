"""Trusted CA certificate settings endpoints.

Mounted under the ``/api/v1/settings`` prefix so API bearer tokens are
forbidden, CSRF applies to mutations, and MCP tools stay excluded. All
validation, persistence, audit and TLS-context refresh live in the service
layer; these routes are thin HTTP adapters.
"""

from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.deps import CurrentUserDep, DbSession
from app.api.presenters.trusted_cas import trusted_ca_detail_out, trusted_ca_out
from app.schemas.trusted_cas import (
    TrustedCACreate,
    TrustedCADetailOut,
    TrustedCAOut,
)
from app.services import trusted_cas as trusted_ca_service

router = APIRouter(prefix="/settings/trusted-cas", tags=["settings"])


@router.get("", response_model=list[TrustedCAOut], operation_id="list_trusted_cas")
async def list_trusted_cas(
    db: DbSession,
    _user: CurrentUserDep,
) -> list[TrustedCAOut]:
    """List configured custom CA certificates (metadata only, no content)."""
    rows = await trusted_ca_service.list_trusted_cas(db)
    return [trusted_ca_out(row) for row in rows]


@router.post("", status_code=201, response_model=TrustedCAOut, operation_id="create_trusted_ca")
async def create_trusted_ca(
    body: TrustedCACreate,
    db: DbSession,
    _user: CurrentUserDep,
) -> TrustedCAOut:
    """Validate and add one trusted CA bundle; applies to new TLS connections."""
    row = await trusted_ca_service.create_trusted_ca(db, name=body.name, content=body.content)
    return trusted_ca_out(row)


@router.get("/{ca_id}", response_model=TrustedCADetailOut, operation_id="get_trusted_ca")
async def get_trusted_ca(
    ca_id: int,
    db: DbSession,
    _user: CurrentUserDep,
) -> TrustedCADetailOut:
    """Return one trusted CA including canonical PEM content."""
    row = await trusted_ca_service.get_trusted_ca(db, ca_id)
    return trusted_ca_detail_out(row)


@router.delete("/{ca_id}", status_code=204, operation_id="delete_trusted_ca")
async def delete_trusted_ca(
    ca_id: int,
    db: DbSession,
    _user: CurrentUserDep,
) -> Response:
    """Delete one trusted CA; future connections stop trusting it."""
    await trusted_ca_service.delete_trusted_ca(db, ca_id)
    return Response(status_code=204)
