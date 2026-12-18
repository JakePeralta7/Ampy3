"""Canonical API problem envelope (RFC 9457-shaped).

Shared by the exception handlers and the OpenAPI documentation so the
generated frontend types describe the body clients actually parse.
"""

from typing import Any

from pydantic import BaseModel, Field


class ProblemFieldError(BaseModel):
    """One field-level validation failure."""

    field: str
    code: str
    detail: str


class ProblemDetails(BaseModel):
    """Body of an API error response (``application/problem+json``)."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str | None = None
    code: str
    request_id: str | None = None
    errors: list[ProblemFieldError] | None = None
    # Deprecated alias for the pre-envelope FastAPI validation issue list.
    validation_errors: list[dict[str, Any]] | None = Field(default=None, deprecated=True)
