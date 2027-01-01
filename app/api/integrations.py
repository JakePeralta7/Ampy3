"""Generic integration settings endpoints.

All validation and persistence live in ``services.integration_service``; these
routes inject the request session and the authenticated operator and shape the
HTTP surface (status codes, ``If-Match``, query parameters). Mutating routes are
CSRF-protected by the application-wide session middleware.
"""

from typing import Annotated

from fastapi import APIRouter, Header, Query

from app.api.deps import CurrentUserDep, DbSession
from app.api.presenters.integrations import (
    connection_out,
    integration_out,
    managed_task_out,
    preview_out,
    push_out,
    resolve_out,
    retry_out,
    test_result_out,
)
from app.schemas.common import DeleteResponse
from app.schemas.integrations import (
    IntegrationConnectionOut,
    IntegrationConnectionTestRequest,
    IntegrationConnectionUpdate,
    IntegrationManagedTaskOut,
    IntegrationOut,
    IntegrationPreviewResponse,
    IntegrationPushRequest,
    IntegrationPushResponse,
    IntegrationResolveRequest,
    IntegrationResolveResponse,
    IntegrationRetryResponse,
    IntegrationTestResponse,
)
from app.services import integration_service
from app.services.integration_domain import (
    ArtistSelection,
    ConnectionUpdateCommand,
    PreviewSortField,
    PreviewSortOrder,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.get("", response_model=list[IntegrationOut])
async def list_integrations(_user: CurrentUserDep):
    """Registered integrations with capabilities and secret-free field metadata."""
    return [integration_out(meta) for meta in integration_service.list_integrations()]


@router.get("/{integration_id}/connections", response_model=list[IntegrationConnectionOut])
async def list_connections(
    integration_id: str,
    db: DbSession,
    _user: CurrentUserDep,
):
    """One secret-free connection row per sync target."""
    return [
        connection_out(view)
        for view in await integration_service.list_connections(db, integration_id)
    ]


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
    command = ConnectionUpdateCommand(
        enabled=body.enabled,
        auto_push=body.auto_push,
        expected_revision=body.expected_revision,
        confirm_abandon=body.confirm_abandon,
        config=body.config,
    )
    return connection_out(
        await integration_service.save_connection(
            db,
            integration_id=integration_id,
            target_id=target_id,
            body=command,
            if_match=if_match,
            actor_user_id=user.plex_user_id,
        )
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
    return test_result_out(
        await integration_service.test_connection(
            db,
            integration_id=integration_id,
            target_id=target_id,
            draft=body.config,
        )
    )


@router.post(
    "/{integration_id}/connections/{target_id}/preview",
    response_model=IntegrationPreviewResponse,
)
async def preview_connection(
    integration_id: str,
    target_id: str,
    db: DbSession,
    _user: CurrentUserDep,
    offset: Annotated[int, Query(ge=0, description="Zero-based unmatched-artist page offset")] = 0,
    sort_by: Annotated[
        PreviewSortField,
        Query(description="Sort unmatched artists by artist, tracks or playlists"),
    ] = "artist",
    sort_order: Annotated[
        PreviewSortOrder,
        Query(description="Sort direction: asc or desc"),
    ] = "asc",
    q: Annotated[
        str | None,
        Query(max_length=120, description="Filter unmatched artists by artist name"),
    ] = None,
    refresh: Annotated[
        bool,
        Query(description="Bypass cached Lidarr lookup results for this request"),
    ] = False,
):
    """Load a page of unmatched local artists against Lidarr; read-only, persists nothing."""
    return preview_out(
        await integration_service.preview_connection(
            db,
            integration_id=integration_id,
            target_id=target_id,
            actor_user_id=_user.plex_user_id,
            offset=offset,
            sort_by=sort_by,
            sort_order=sort_order,
            q=q,
            refresh=refresh,
        )
    )


@router.post(
    "/{integration_id}/connections/{target_id}/resolve",
    response_model=IntegrationResolveResponse,
)
async def resolve_connection(
    integration_id: str,
    target_id: str,
    body: IntegrationResolveRequest,
    db: DbSession,
    _user: CurrentUserDep,
):
    """Resolve one unmatched local artist via Lidarr lookup; read-only, persists nothing."""
    return resolve_out(
        await integration_service.resolve_connection(
            db,
            integration_id=integration_id,
            target_id=target_id,
            artist_key=body.artist_key,
            foreign_artist_id=body.foreign_artist_id,
            term=body.term,
            actor_user_id=_user.plex_user_id,
        )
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
    body: IntegrationPushRequest | None = None,
):
    """Accept one manual push (Dispatch reconcile or selected Lidarr artists)."""
    selection = (
        [
            ArtistSelection(
                artist_key=item.artist_key,
                foreign_artist_id=item.foreign_artist_id,
            )
            for item in body.selection
        ]
        if body is not None
        else None
    )
    return push_out(
        await integration_service.push_connection(
            db,
            integration_id=integration_id,
            target_id=target_id,
            selection=selection,
            actor_user_id=_user.plex_user_id,
        )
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
    return [
        managed_task_out(row)
        for row in await integration_service.list_managed_tasks(
            db, integration_id=integration_id, target_id=target_id, state=state
        )
    ]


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
    return retry_out(
        await integration_service.retry_connection(
            db, integration_id=integration_id, target_id=target_id
        )
    )
