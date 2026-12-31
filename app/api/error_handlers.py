"""Single mapping from domain errors to HTTP problem responses.

Every error response the API owns is rendered as the canonical problem
envelope (``application/problem+json``): ``type``, ``title``, ``status``,
``detail`` (always a string), ``instance``, ``code``, optional ``request_id``
and optional ``errors`` field entries. Validation errors keep the canonical
summary in ``detail`` and the field entries in ``errors``; the raw FastAPI issue
list is never echoed.

Envelope rendering and validation flattening come from the exact-pinned
``quoin-web`` package (ADR 0030). This module keeps Ampy3's host-owned status
catalog, documented ``ProblemDetails`` model and OpenAPI injection, plus thin
handlers that preserve the existing wire contract (including structured
``HTTPException.detail`` mapping into ``errors``).
"""

from __future__ import annotations

import logging
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from quoin_web.fastapi import app_error_handler as _package_app_error_handler
from quoin_web.fastapi import validation_error_handler as _package_validation_error_handler
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.api_tokens import is_token_forbidden_path
from app.core.errors import AppError, _canonical_errors
from app.core.problems import (
    _FASTAPI_CONFIG,
    PROBLEM_CONTENT_TYPE,
    error_code_for_status,
    problem_response,
    title_for_status,
)
from app.schemas.problems import ProblemDetails

logger = logging.getLogger(__name__)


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
        # Keep an instance-level status_code override in sync with the
        # package handler's status field and re-derive the status code when
        # the subclass did not declare a fixed code.
        if exc.status_code != exc.status:
            previous_status = exc.status if exc.status is not None else exc.status_code
            exc.status = exc.status_code
            declared_code = type(exc).code
            if not declared_code and exc.code == error_code_for_status(previous_status):
                exc.code = error_code_for_status(exc.status_code)
        return await _package_app_error_handler(request, exc, config=_FASTAPI_CONFIG)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Canonical 422 with field errors, without echoing secrets in input.

        Only ``loc``, ``type`` and ``msg`` are projected into the envelope, so the
        rejected input value (which may be a secret) is never echoed.
        """
        return await _package_validation_error_handler(request, exc, config=_FASTAPI_CONFIG)

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Compatibility adapter: quoin-web's HTTP handler turns structured
        # detail into a JSON string, while Ampy3's contract uses the status
        # title in ``detail`` and maps the structure into canonical ``errors``.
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
