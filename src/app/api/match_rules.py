"""Match rules endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.app.auth.dependencies import get_current_user
from src.app.schemas.match_rules import (
    MatchRuleClone,
    MatchRuleCreate,
    MatchRuleDeleteResponse,
    MatchRuleNodesResponse,
    MatchRuleOut,
    MatchRuleTemplateResponse,
    MatchRuleTestResponse,
    MatchRuleTestResult,
    MatchRuleUpdate,
    ReorderInput,
    TestRequest,
)
from src.app.services import get_match_rule_service
from src.app.services.audit import log_event
from src.app.services.match_rules import (
    UnknownTargetError,
    build_starter_rule_yaml,
    list_node_types,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/match-rules", tags=["match-rules"])


@router.get("", response_model=list[MatchRuleOut])
async def list_rules(
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List all match rules ordered by priority."""
    service = get_match_rule_service()
    return await service.list_rules()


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
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Get a specific match rule by ID."""
    service = get_match_rule_service()
    rule = await service.get_rule(rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    return rule


@router.post("", response_model=MatchRuleOut, status_code=201)
async def create_rule(
    body: MatchRuleCreate,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Create a new user-defined match rule from a YAML definition."""
    service = get_match_rule_service()
    try:
        return await service.create_rule(body.name, body.yaml_content)
    except ValueError as e:
        if isinstance(e.args[0], dict) and "yaml_errors" in e.args[0]:
            raise HTTPException(status_code=422, detail=e.args[0]) from e
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.post("/{rule_id}/clone", response_model=MatchRuleOut, status_code=201)
async def clone_rule(
    rule_id: int,
    body: MatchRuleClone,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Clone any rule (especially useful for immutable default rules).

    The clone is a new user-owned rule with the same YAML definition.
    """
    service = get_match_rule_service()
    try:
        return await service.clone_rule(rule_id, body.name)
    except ValueError as e:
        if "not found" in str(e).lower():
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.put("/reorder", response_model=list[MatchRuleOut])
async def reorder_rules(
    body: list[ReorderInput],
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Reorder match rules by updating their priorities.

    Default rules keep their original priorities. Non-default rules are assigned
    sequential priorities starting after the highest default priority, in the
    order they appear in the request.
    """
    service = get_match_rule_service()
    rule_ids = [item.id for item in body]
    return await service.reorder_rules(rule_ids)


@router.post("/test", response_model=MatchRuleTestResponse)
async def test_rules(
    body: TestRequest,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Test match rules against a track to preview matching behavior."""
    service = get_match_rule_service()
    track_data = body.track.model_dump()
    try:
        return await service.test_rules(
            track_data=track_data,
            rule_ids=body.rule_ids,
            target_id=body.target_id,
        )
    except ValueError as e:
        if isinstance(e, UnknownTargetError):
            raise HTTPException(status_code=422, detail=str(e)) from e
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.put("/{rule_id}", response_model=MatchRuleOut)
async def update_rule(
    rule_id: int,
    body: MatchRuleUpdate,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Update a match rule's name, active state, or YAML definition.

    Default rules are immutable — only ``is_active`` can be toggled.
    Clone them to create an editable copy.
    """
    service = get_match_rule_service()
    try:
        return await service.update_rule(
            rule_id=rule_id,
            name=body.name,
            is_active=body.is_active,
            yaml_content=body.yaml_content,
        )
    except ValueError as e:
        if isinstance(e.args[0], dict) and "yaml_errors" in e.args[0]:
            raise HTTPException(status_code=422, detail=e.args[0]) from e
        if "not found" in str(e).lower():
            raise HTTPException(status_code=404, detail=str(e)) from e
        if "immutable" in str(e).lower():
            raise HTTPException(status_code=409, detail=str(e)) from e
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.delete("/{rule_id}", response_model=MatchRuleDeleteResponse)
async def delete_rule(
    rule_id: int,
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """Delete a match rule (default rules cannot be deleted)."""
    service = get_match_rule_service()
    try:
        await service.delete_rule(rule_id)
        return MatchRuleDeleteResponse(success=True)
    except ValueError as e:
        if "not found" in str(e).lower():
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=409, detail=str(e)) from e
