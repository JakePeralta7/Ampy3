"""Small helpers shared by the domain tool modules.

Every helper resolves a route through the tool table and executes it through
the injected (guarded) client, so a domain tool never builds HTTP itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from ampy3_client import OperationResult, Page, PaginationKind

from ampy3_mcp import operations, runtime
from ampy3_mcp.results import (
    DeletedResult,
    ListResult,
    SuccessResult,
    json_value,
    object_value,
)

__all__ = [
    "Client",
    "deleted",
    "execute",
    "one",
    "paged",
    "payload",
    "success",
    "write",
]


class Client(Protocol):
    """The guarded client surface the tool helpers use."""

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        request_id: str | None = None,
    ) -> OperationResult: ...


def execute(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
) -> OperationResult:
    """Run one declared operation through the guarded client."""
    return client.execute(
        operation_id,
        path_params=path_params,
        query=query,
        body=body,
        request_id=runtime.get_correlation_id() or None,
    )


def one(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
    query: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch a single JSON object."""
    return object_value(execute(client, operation_id, path_params=path_params, query=query).data)


def paged(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
    query: Mapping[str, Any] | None = None,
    page: int = 1,
    limit: int = 50,
) -> ListResult:
    """Fetch one limit/offset page and envelope it.

    The operation's registry metadata supplies the envelope field names and the
    server page-size cap; `AMPY3_MAX_ROWS` clamps the requested page.

    A short upstream page (fewer rows than requested while a total says more)
    is topped up from its `next_offset`, so one envelope always covers exactly
    `display` consecutive rows and `next_page` (page arithmetic) never skips.
    """
    if page < 1:
        raise ValueError(f"page: must be >= 1 (got {page!r})")
    if limit < 1:
        raise ValueError(f"limit: must be >= 1 (got {limit!r})")
    declared = operations.operation(operation_id)
    if declared.pagination is not PaginationKind.LIMIT_OFFSET:
        raise ValueError(f"{operation_id!r} is not a limit/offset operation")

    cap = declared.page_size_cap
    display = min(limit, runtime.get_max_rows())
    if cap is not None:
        display = min(display, cap)

    offset = (page - 1) * display
    rows: list[dict[str, Any]] = []
    total_count: int | None = None
    has_more = False
    query_id = ""
    while len(rows) < display:
        remaining = display - len(rows)
        request_limit = remaining + 1
        if cap is not None:
            request_limit = min(request_limit, cap)
        merged = dict(query or {})
        merged["offset"] = offset
        merged["limit"] = request_limit
        result = execute(client, operation_id, path_params=path_params, query=merged)
        normalized = Page.from_result(
            result,
            limit=remaining,
            offset=offset,
            items_field=declared.items_field,
            total_field=declared.total_field,
            probed=request_limit > remaining,
        )
        if normalized.total_count is not None:
            total_count = normalized.total_count
        query_id = query_id or normalized.request_id or ""
        if not normalized.items:
            # An upstream that reports more rows but returns none would repeat
            # the same offset forever; stop instead of looping.
            has_more = False
            break
        for item in normalized.items:
            value = json_value(item)
            rows.append(value if isinstance(value, dict) else {"value": value})
        has_more = normalized.has_more
        if not has_more:
            break
        offset = normalized.next_offset
    return ListResult(
        items=rows,
        total_count=total_count,
        returned_count=len(rows),
        has_more=has_more,
        next_page=page + 1 if has_more else None,
        query_id=query_id or runtime.current_query_id(),
    )


def payload(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
    query: Mapping[str, Any] | None = None,
) -> Any:
    """Fetch a response of any JSON shape (objects, arrays or scalars)."""
    return json_value(execute(client, operation_id, path_params=path_params, query=query).data)


def write(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
) -> dict[str, Any]:
    """Perform a mutation and normalize an empty body into a success envelope."""
    result = execute(client, operation_id, path_params=path_params, query=query, body=body)
    payload = json_value(result.data)
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, list):
        return {"items": payload}
    return {"success": True, "status": result.status}


def deleted(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
) -> DeletedResult:
    """Perform a delete and return the standard deletion envelope."""
    result = execute(client, operation_id, path_params=path_params)
    return {"deleted": True, "status": result.status}


def success(
    client: Client,
    operation_id: str,
    *,
    path_params: Mapping[str, object] | None = None,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
) -> SuccessResult:
    """Perform a write whose response body is not needed."""
    result = execute(client, operation_id, path_params=path_params, query=query, body=body)
    return {"success": True, "status": result.status}
