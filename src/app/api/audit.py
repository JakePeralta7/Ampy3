"""Audit log endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from src.app.auth.dependencies import get_current_user
from src.app.schemas.audit import AuditLogListResponse, AuditLogOut
from src.app.services.audit import list_logs

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("/logs", response_model=AuditLogListResponse)
async def list_audit_logs(
    limit: int = Query(50, ge=1, le=500, description="Number of logs to return"),
    offset: int = Query(0, ge=0, description="Number of logs to skip"),
    event_type: str | None = Query(None, description="Filter by event type"),
    _user: dict[str, Any] = Depends(get_current_user),  # noqa: B008
):
    """List audit log entries with optional filtering and pagination."""
    try:
        logs, total = await list_logs(
            actor_user_id=_user["plex_user_id"],
            limit=limit,
            offset=offset,
            event_type=event_type,
        )
        return AuditLogListResponse(
            logs=[
                AuditLogOut(
                    id=log.id,
                    event_type=log.event_type,
                    resource_type=log.resource_type,
                    resource_id=log.resource_id,
                    actor_user_id=log.actor_user_id,
                    summary=log.summary,
                    details=log.details,
                    created_at=log.created_at.isoformat() if log.created_at else None,
                )
                for log in logs
            ],
            total=total,
            limit=limit,
            offset=offset,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error listing audit logs: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list audit logs") from e
