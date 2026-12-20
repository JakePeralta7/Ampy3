"""Single mapping from domain errors to HTTP problem responses.

Every error response the API owns is rendered as the canonical problem
envelope (``application/problem+json``): ``type``, ``title``, ``status``,
``detail`` (always a string), ``instance``, ``code``, optional ``request_id``
and optional ``errors`` field entries. Validation errors keep the canonical
summary in ``detail`` and the field entries in ``errors``; the raw FastAPI issue
list is never echoed.
"""

from __future__ import annotations

import logging
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.app.core.api_tokens import is_token_forbidden_path
from src.app.core.errors import AppError
from src.app.core.problems import (
    PROBLEM_CONTENT_TYPE,
    problem_response,
    title_for_status,
)
from src.app.schemas.problems import ProblemDetails

logger = logging.getLogger(__name__)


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


#: Operations reachable before a session exists: no security requirement.
_PUBLIC_OPERATION_PATHS = frozenset(
    {
        "/api/auth/plex/login",
        "/api/auth/plex/callback",
        "/api/auth/oidc/config",
        "/api/auth/oidc/login",
        "/api/auth/oidc/callback",
        "/api/v1/settings/setup",
        "/api/v1/settings/setup-status",
    }
)
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "trace"})


def _apply_operation_security(schema: dict[str, Any]) -> None:
    """Declare which credential each operation accepts.

    Cookie (browser session) everywhere; bearer only where API tokens are
    allowed (the forbidden-path matrix is the single source). Token
    management is session-only by construction.
    """
    for path, path_item in schema.get("paths", {}).items():
        if not path.startswith("/api/") or path in _PUBLIC_OPERATION_PATHS:
            continue
        for method, operation in path_item.items():
            if method not in _HTTP_METHODS or not isinstance(operation, dict):
                continue
            if is_token_forbidden_path(path, method.upper()):
                operation["security"] = [{"cookieAuth": []}]
            else:
                operation["security"] = [{"cookieAuth": []}, {"bearerAuth": []}]


def _document_problem_responses(app: FastAPI) -> None:
    """Point FastAPI's auto-documented 422 responses at ProblemDetails."""
    generate_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = generate_openapi()
        schema_components = schema.setdefault("components", {})
        security_schemes = schema_components.setdefault("securitySchemes", {})
        security_schemes["bearerAuth"] = {
            "type": "http",
            "scheme": "bearer",
            "description": "Ampy3 API token (amp_ prefix), sent as Authorization: Bearer.",
        }
        security_schemes["cookieAuth"] = {
            "type": "apiKey",
            "in": "cookie",
            "name": "ampy3_session",
            "description": "Browser owner session cookie (CSRF header required on writes).",
        }
        components = schema_components.setdefault("schemas", {})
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
        _apply_operation_security(schema)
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
        """Canonical 422 with field errors, without echoing secrets in input.

        Only ``loc``, ``type`` and ``msg`` are projected into the envelope, so the
        rejected input value (which may be a secret) is never echoed.
        """
        field_errors: list[dict[str, str]] = []
        for raw_error in exc.errors():
            loc = raw_error.get("loc") or ()
            field_errors.append(
                {
                    "field": _clean_field(loc),
                    "code": str(raw_error.get("type") or "invalid"),
                    "detail": str(raw_error.get("msg") or "Invalid value"),
                }
            )
        return problem_response(
            request,
            status=422,
            code="validation_error",
            detail="Request validation failed",
            errors=field_errors,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc.detail, str):
            detail = exc.detail
            errors = None
        else:
            detail = title_for_status(exc.status_code)
            errors = _canonical_errors(exc.detail)
        return problem_response(
            request,
            status=exc.status_code,
            detail=detail,
            errors=errors,
            headers=exc.headers,
        )
