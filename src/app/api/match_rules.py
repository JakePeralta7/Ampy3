"""Match rules endpoints.

Services raise domain errors (NotFound/Conflict/ValidationFailed) and
``register_exception_handlers`` maps them to statuses, so these routes only
translate HTTP concerns.
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.auth.dependencies import get_current_user
from src.app.core.errors import NotFoundError
from src.app.db import get_async_session
from src.app.schemas.match_rules import (
    MatchRuleClone,
    MatchRuleCreate,
    MatchRuleDeleteResponse,
    MatchRuleNodesResponse,
    MatchRuleOut,
    MatchRuleTemplateResponse,
    MatchRuleTestResponse,
    MatchRuleUpdate,
    ReorderInput,
    TestRequest,
)
from src.app.services import get_match_rule_service
from src.app.services.match_rules import build_starter_rule_yaml, list_node_types
from src.app.services.rate_limit import check_rate_limit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/match-rules", tags=["match-rules"])


@router.get("", response_model=list[MatchRuleOut])
async def list_rules(
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List all match rules ordered by priority."""
    service = get_match_rule_service()
    return await service.list_rules(session=db)


@router.get("/nodes", response_model=MatchRuleNodesResponse)
async def list_nodes(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List the node types the backend can execute.

    The canvas must not offer a type the validator rejects: an unregistered
    type makes rule creation fail with a 422.
    """
    return MatchRuleNodesResponse(nodes=list_node_types())


@router.get("/template", response_model=MatchRuleTemplateResponse)
async def get_rule_template(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Return a valid starter rule for a new rule."""
    return MatchRuleTemplateResponse(yaml_content=build_starter_rule_yaml())


@router.get("/{rule_id}", response_model=MatchRuleOut)
async def get_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Get a specific match rule by ID."""
    service = get_match_rule_service()
    rule = await service.get_rule(rule_id, session=db)
    if not rule:
        raise NotFoundError(f"Match rule {rule_id} not found")
    return rule


@router.post("", response_model=MatchRuleOut, status_code=201)
async def create_rule(
    body: MatchRuleCreate,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Create a new user-defined match rule from a YAML definition."""
    service = get_match_rule_service()
    return await service.create_rule(body.name, body.yaml_content, session=db)


@router.post("/{rule_id}/clone", response_model=MatchRuleOut, status_code=201)
async def clone_rule(
    rule_id: int,
    body: MatchRuleClone,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Clone any rule (especially useful for immutable default rules).

    The clone is a new user-owned rule with the same YAML definition.
    """
    service = get_match_rule_service()
    return await service.clone_rule(rule_id, body.name, session=db)


@router.put("/reorder", response_model=list[MatchRuleOut])
async def reorder_rules(
    body: Annotated[list[ReorderInput], Body(max_length=1000)],
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Reorder match rules by updating their priorities.

    Default rules keep their original priorities. Non-default rules are assigned
    sequential priorities starting after the highest default priority, in the
    order they appear in the request.
    """
    service = get_match_rule_service()
    rule_ids = [item.id for item in body]
    return await service.reorder_rules(rule_ids, session=db)


@router.post("/test", response_model=MatchRuleTestResponse)
async def test_rules(
    body: TestRequest,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Test match rules against a track to preview matching behavior."""
    # Authenticated abuse throttling (fail-open on limiter outage; see
    # services/rate_limit.py): rule tests parse/execute YAML graphs.
    await check_rate_limit(
        f"ampy3:ratelimit:match-test:{_user.get('plex_user_id', 'unknown')}",
        window_seconds=60,
        max_attempts=30,
        fail_closed=False,
    )
    service = get_match_rule_service()
    return await service.test_rules(
        track_data=body.track.model_dump(),
        rule_ids=body.rule_ids,
        target_id=body.target_id,
        session=db,
    )


@router.put("/{rule_id}", response_model=MatchRuleOut)
async def update_rule(
    rule_id: int,
    body: MatchRuleUpdate,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Update a match rule's name, active state, or YAML definition.

    Default rules are immutable — only ``is_active`` can be toggled.
    Clone them to create an editable copy.
    """
    service = get_match_rule_service()
    return await service.update_rule(
        rule_id=rule_id,
        name=body.name,
        is_active=body.is_active,
        yaml_content=body.yaml_content,
        session=db,
    )


@router.delete("/{rule_id}", response_model=MatchRuleDeleteResponse)
async def delete_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_async_session),  # noqa: B008
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Delete a match rule (default rules cannot be deleted)."""
    service = get_match_rule_service()
    await service.delete_rule(rule_id, session=db)
    return MatchRuleDeleteResponse(success=True)
