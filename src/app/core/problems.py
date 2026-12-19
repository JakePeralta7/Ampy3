"""Canonical API problem envelope (RFC 9457-shaped) and its JSON rendering.

The envelope lives in ``core`` so every layer renders one shape: the API
exception handlers, the HTTP middleware that rejects requests before routing
(body-limit 413, last-resort 500), and auth routes that answer directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi.responses import JSONResponse
from starlette.requests import Request

from src.app.log_config import request_id_var

PROBLEM_CONTENT_TYPE = "application/problem+json"
PROBLEM_TYPE = "about:blank"

_STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "upstream_unavailable",
    503: "service_unavailable",
    504: "upstream_timeout",
}


def error_code_for_status(status: int) -> str:
    """Stable machine-readable code for an HTTP status."""
    return _STATUS_CODES.get(status, "http_error" if status < 500 else "internal_error")


def title_for_status(status: int) -> str:
    """Canonical HTTP reason phrase, or a generic fallback for unknown statuses."""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def problem_payload(
    *,
    status: int,
    detail: str,
    code: str | None = None,
    title: str | None = None,
    instance: str | None = None,
    errors: list[dict[str, str]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the canonical problem body (optionally with legacy aliases)."""
    payload: dict[str, Any] = {
        "type": PROBLEM_TYPE,
        "title": title or title_for_status(status),
        "status": status,
        "detail": detail,
        "code": code or error_code_for_status(status),
    }
    if instance:
        payload["instance"] = instance
    request_id = request_id_var.get()
    if request_id:
        payload["request_id"] = request_id
    if errors:
        payload["errors"] = errors
    if extra:
        for key, value in extra.items():
            payload[key] = value
    return payload


def problem_response(
    request: Request | None,
    *,
    status: int,
    detail: str,
    code: str | None = None,
    title: str | None = None,
    errors: list[dict[str, str]] | None = None,
    extra: dict[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Render the canonical problem envelope as a JSON response."""
    return JSONResponse(
        status_code=status,
        content=problem_payload(
            status=status,
            detail=detail,
            code=code,
            title=title,
            instance=request.url.path if request is not None else None,
            errors=errors,
            extra=extra,
        ),
        media_type=PROBLEM_CONTENT_TYPE,
        headers=headers,
    )
