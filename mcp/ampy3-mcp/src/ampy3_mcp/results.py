"""Typed result envelopes returned by the tool helpers.

Returning TypedDicts instead of `dict[str, Any]` lets the MCP SDK publish a
real outputSchema and validate structuredContent.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict

from pydantic import BaseModel

__all__ = [
    "DeletedResult",
    "ListResult",
    "SuccessResult",
    "UpstreamPayloadError",
    "json_value",
    "object_value",
]


class ListResult(TypedDict):
    """Uniform envelope for paginated list tools."""

    items: list[dict[str, Any]]
    total_count: int | None
    returned_count: int
    has_more: bool
    next_page: int | None
    query_id: str


class DeletedResult(TypedDict):
    """Envelope for delete operations."""

    deleted: bool
    status: int


class SuccessResult(TypedDict):
    """Envelope for writes that return no JSON body."""

    success: bool
    status: int


class UpstreamPayloadError(Exception):
    """A 2xx response whose JSON shape does not match the operation."""


def json_value(data: Any) -> Any:
    """Convert a client result payload to plain JSON data.

    Pydantic wire models (including `RootModel` wrappers) are dumped with
    `model_dump(mode="json")`; mappings are copied as plain dicts; sequences
    and scalars pass through.
    """
    if isinstance(data, BaseModel):
        return data.model_dump(mode="json")
    if isinstance(data, Mapping):
        return dict(data)
    if isinstance(data, (list, tuple)):
        return [json_value(item) for item in data]
    return data


def object_value(data: Any) -> dict[str, Any]:
    """Return a JSON object payload or fail with a clear message."""
    value = json_value(data)
    if not isinstance(value, dict):
        raise UpstreamPayloadError("expected a JSON object from the Ampy3 API")
    return value
