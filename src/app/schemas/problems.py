"""Canonical API problem envelope (RFC 9457-shaped).

Shared by the exception handlers and the OpenAPI documentation so the
generated frontend types describe the body clients actually parse.
"""

from pydantic import BaseModel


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
