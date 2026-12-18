"""Single mapping from domain errors to HTTP problem responses.

Every error response the API owns is rendered as the canonical problem
envelope (``application/problem+json``): ``type``, ``title``, ``status``,
``detail``, ``instance``, ``code``, optional ``request_id`` and optional
``errors`` field entries. The legacy ``detail`` string stays as an additive
alias; validation errors additionally keep the raw FastAPI issue list under
``validation_errors`` while the canonical ``errors`` array is authoritative.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.app.core.errors import AppError
from src.app.log_config import request_id_var
from src.app.schemas.problems import ProblemDetails

logger = logging.getLogger(__name__)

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


def _title_for_status(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def _clean_field(parts: tuple[Any, ...] | list[Any]) -> str:
    return ".".join(str(part) for part in parts if part not in ("body", "query", "path"))


def _canonical_errors(details: Any) -> list[dict[str, str]] | None:
    """Normalize legacy AppError details into canonical field entries."""
    if not details:
        return None
    items: list[dict[str, str]] = []
    if isinstance(details, dict):
        for field, value in details.items():
            if isinstance(value, dict):
                items.append(
                    {
                        "field": str(field),
                        "code": str(value.get("code") or "invalid"),
                        "detail": str(
                            value.get("detail") or value.get("message") or value.get("msg") or value
                        ),
                    }
                )
            else:
                items.append({"field": str(field), "code": "invalid", "detail": str(value)})
    elif isinstance(details, list):
        for item in details:
            if isinstance(item, dict):
                items.append(
                    {
                        "field": str(item.get("field") or ""),
                        "code": str(item.get("code") or "invalid"),
                        "detail": str(item.get("detail") or item.get("message") or item),
                    }
                )
            else:
                items.append({"field": "", "code": "invalid", "detail": str(item)})
    else:
        items.append({"field": "", "code": "invalid", "detail": str(details)})
    return items or None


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
        "title": title or _title_for_status(status),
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


def _document_problem_responses(app: FastAPI) -> None:
    """Point FastAPI's auto-documented 422 responses at ProblemDetails."""
    generate_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = generate_openapi()
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        model_schema = ProblemDetails.model_json_schema(ref_template="#/components/schemas/{model}")
        for name, definition in model_schema.pop("$defs", {}).items():
            components[name] = definition
        components["ProblemDetails"] = model_schema
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                responses = operation.get("responses")
                if responses and "422" in responses:
                    responses["422"] = {
                        "description": "Validation Error",
                        "content": {
                            PROBLEM_CONTENT_TYPE: {
                                "schema": {"$ref": "#/components/schemas/ProblemDetails"}
                            }
                        },
                    }
        app.openapi_schema = schema
        return schema

    cast(Any, app).openapi = openapi


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the problem-envelope handlers to *app*.

    Every service raises :class:`AppError` subclasses instead of
    ``HTTPException``; this is the only place that decides a status code, so
    routes stop inventing their own mappings (and stop mapping unexpected
    exceptions to plausible-looking 4xx responses). Framework-raised
    ``HTTPException`` and request-validation failures go through the same
    envelope so clients parse one shape.
    """
    _document_problem_responses(app)

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("Domain error on %s %s: %s", request.method, request.url.path, exc.message)
        return problem_response(
            request,
            status=exc.status_code,
            detail=exc.message,
            code=exc.code,
            errors=_canonical_errors(exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Canonical 422 with field errors, without echoing secrets in input."""
        from src.app.constants import sensitive_config_keys

        sensitive_names = set(sensitive_config_keys()) | {"secret_key", "new_secret_key"}
        sanitized: list[dict[str, Any]] = []
        field_errors: list[dict[str, str]] = []
        for raw_error in exc.errors():
            error = dict(raw_error)
            loc = error.get("loc") or ()
            if any(str(part) in sensitive_names for part in loc):
                error.pop("input", None)
            sanitized.append(error)
            field_errors.append(
                {
                    "field": _clean_field(loc),
                    "code": str(error.get("type") or "invalid"),
                    "detail": str(error.get("msg") or "Invalid value"),
                }
            )
        return problem_response(
            request,
            status=422,
            code="validation_error",
            detail="Request validation failed",
            errors=field_errors,
            # Deprecated alias for the pre-envelope FastAPI issue list.
            extra={"validation_errors": jsonable_encoder(sanitized)},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc.detail, str):
            detail = exc.detail
            errors = None
        else:
            detail = _title_for_status(exc.status_code)
            errors = _canonical_errors(exc.detail)
        return problem_response(
            request,
            status=exc.status_code,
            detail=detail,
            errors=errors,
            headers=exc.headers,
        )
