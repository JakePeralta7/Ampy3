"""Generic integration settings endpoints.

All validation and persistence live in ``services.integration_service``; these
routes inject the request session and the authenticated operator and shape the
HTTP surface (status codes, ``If-Match``, query parameters). Mutating routes are
CSRF-protected by the application-wide session middleware.
"""

from fastapi import APIRouter, Header, Query

from src.app.api.deps import CurrentUserDep, DbSession
from src.app.schemas.common import DeleteResponse
from src.app.schemas.integrations import (
    IntegrationConnectionOut,
    IntegrationConnectionTestRequest,
    IntegrationConnectionUpdate,
    IntegrationManagedTaskOut,
    IntegrationOut,
    IntegrationPushResponse,
    IntegrationRetryResponse,
    IntegrationTestResponse,
)
from src.app.services import integration_service

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.get("", response_model=list[IntegrationOut])
async def list_integrations(_user: CurrentUserDep):
    """Registered integrations with capabilities and secret-free field metadata."""
    return integration_service.list_integrations()


@router.get("/{integration_id}/connections", response_model=list[IntegrationConnectionOut])
async def list_connections(
    integration_id: str,
    db: DbSession,
    _user: CurrentUserDep,
):
    """One secret-free connection row per sync target."""
    return await integration_service.list_connections(db, integration_id)


@router.put("/{integration_id}/connections/{target_id}", response_model=IntegrationConnectionOut)
async def save_connection(
    integration_id: str,
    target_id: str,
    body: IntegrationConnectionUpdate,
    db: DbSession,
    user: CurrentUserDep,
    if_match: str | None = Header(default=None, alias="If-Match"),
):
    """Create or update the connection; secrets are write-only."""
    return await integration_service.save_connection(
        db,
        integration_id=integration_id,
        target_id=target_id,
        body=body,
        if_match=if_match,
        actor_user_id=user.plex_user_id,
    )


@router.delete("/{integration_id}/connections/{target_id}", response_model=DeleteResponse)
async def disconnect_connection(
    integration_id: str,
    target_id: str,
    db: DbSession,
    user: CurrentUserDep,
):
    """Soft-disconnect: clear secrets, disable, abandon local pointers."""
    connection_id = await integration_service.disconnect_connection(
        db,
        integration_id=integration_id,
        target_id=target_id,
        actor_user_id=user.plex_user_id,
    )
    return DeleteResponse(id=connection_id)


@router.post(
    "/{integration_id}/connections/{target_id}/test",
    response_model=IntegrationTestResponse,
)
async def test_connection(
    integration_id: str,
    target_id: str,
    body: IntegrationConnectionTestRequest,
    db: DbSession,
    _user: CurrentUserDep,
):
    """Probe Dispatch with draft values; persist nothing."""
    return await integration_service.test_connection(
        db,
        integration_id=integration_id,
        target_id=target_id,
        draft=body.config,
    )


@router.post(
    "/{integration_id}/connections/{target_id}/push",
    response_model=IntegrationPushResponse,
    status_code=202,
)
async def push_connection(
    integration_id: str,
    target_id: str,
    db: DbSession,
    _user: CurrentUserDep,
):
    """Accept one manual reconcile delivery (deduped per connection-minute)."""
    return await integration_service.push_connection(
        db, integration_id=integration_id, target_id=target_id
    )


@router.get(
    "/{integration_id}/connections/{target_id}/tasks",
    response_model=list[IntegrationManagedTaskOut],
)
async def list_managed_tasks(
    integration_id: str,
    target_id: str,
    db: DbSession,
    _user: CurrentUserDep,
    state: str | None = Query(default=None, max_length=32),
):
    """Operator-visible managed artist tasks, optionally filtered by state."""
    return await integration_service.list_managed_tasks(
        db, integration_id=integration_id, target_id=target_id, state=state
    )


@router.post(
    "/{integration_id}/connections/{target_id}/retry",
    response_model=IntegrationRetryResponse,
)
async def retry_connection(
    integration_id: str,
    target_id: str,
    db: DbSession,
    _user: CurrentUserDep,
):
    """Reset dead deliveries to pending after an operator fix."""
    return await integration_service.retry_connection(
        db, integration_id=integration_id, target_id=target_id
    )
