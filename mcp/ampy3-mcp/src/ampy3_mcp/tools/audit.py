"""Audit-log read tools (limit/offset paginated)."""

from __future__ import annotations

from ampy3_mcp import runtime
from ampy3_mcp.results import ListResult
from ampy3_mcp.schema import EventType, Limit, Page
from ampy3_mcp.tools._shared import Client, paged

__all__ = ["do_list_audit_logs", "list_audit_logs"]


@runtime.ampy3_errors
def do_list_audit_logs(
    client: Client,
    page: int = 1,
    limit: int = 50,
    event_type: str | None = None,
) -> ListResult:
    return paged(
        client,
        "audit.logs",
        query={"event_type": event_type},
        page=page,
        limit=limit,
    )


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_audit_logs(
    page: Page = 1, limit: Limit = 50, event_type: EventType | None = None
) -> ListResult:
    """List audit log entries, optionally filtered by event type (paginated)."""
    return do_list_audit_logs(runtime.get_client(), page, limit, event_type)
