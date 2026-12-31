"""Canonical API problem envelope (RFC 9457-shaped) and its JSON rendering.

The envelope lives in ``core`` so every layer renders one shape: the API
exception handlers, the HTTP middleware that rejects requests before routing
(body-limit 413, last-resort 500), and auth routes that answer directly.

The reusable payload/validation helpers and the FastAPI response plumbing come
from the exact-pinned ``quoin-web`` package (ADR 0030). This module keeps
Ampy3's host-owned status-code catalog, request-id contextvar bridge and thin
compatibility wrappers for the existing public names.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi.responses import JSONResponse
from quoin_web import (
    DEFAULT_PROBLEM_TYPE,
    LocationPolicy,
    ProblemPolicy,
)
from quoin_web import PROBLEM_CONTENT_TYPE as PROBLEM_CONTENT_TYPE
from quoin_web import problem_payload as _package_problem_payload
from quoin_web import status_code as _package_status_code
from quoin_web import status_title as _package_status_title
from quoin_web.fastapi import FastAPIProblemConfig
from quoin_web.fastapi import problem_response as _package_problem_response
from starlette.requests import Request

from app.log_config import request_id_var

PROBLEM_TYPE = DEFAULT_PROBLEM_TYPE

# Stable machine-readable codes for the HTTP statuses the API raises. This
# catalog is host-owned: package defaults for 502/504 differ, and unmapped
# statuses keep the legacy below-500/at-or-above-500 fallback.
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


def current_request_id() -> str | None:
    """The active request id, from Ampy3's request-id contextvar."""
    value = request_id_var.get()
    return value or None


def _fallback_code(status: int) -> str:
    return "http_error" if status < 500 else "internal_error"


class _Ampy3LocationPolicy(LocationPolicy):
    """Keep Ampy3's pre-adoption validation field paths exactly.

    quoin-web 0.1.0 masks submitted extra/map keys with placeholders and strips
    only a leading location prefix. Ampy3's existing wire contract drops every
    ``body``/``query``/``path`` segment anywhere in the location and keeps all
    other segments verbatim (including empty paths and non-identifier keys).
    """

    def field_for(self, location: Sequence[object], *, error_code: str | None = None) -> str:
        return ".".join(str(part) for part in location if part not in ("body", "query", "path"))


_LOCATION_POLICY = _Ampy3LocationPolicy(
    prefixes=frozenset({"body", "query", "path"}),
    fallback_field="",
    default_code="invalid",
    default_detail="Invalid value",
    # Preserve Ampy3's historical validation detail text (including custom
    # validator messages) instead of quoin-web's safe-by-default allowlist;
    # quoin-web still scrubs credential-shaped substrings.
    detail_transform=lambda detail, _code: detail,
)

# Host policy injected into quoin-web's envelope and FastAPI helpers.
_PROBLEM_POLICY = ProblemPolicy(
    code_overrides=_STATUS_CODES,
    default_code=_fallback_code,
    request_id_provider=current_request_id,
)

_FASTAPI_CONFIG = FastAPIProblemConfig(
    status_codes=_STATUS_CODES,
    validation_location_policy=_LOCATION_POLICY,
    request_id_provider=lambda _request: current_request_id(),
    validation_detail="Request validation failed",
    internal_error_detail="Internal Server Error",
    unhandled_logger_name="app.api.error_handlers",
)


def error_code_for_status(status: int) -> str:
    """Stable machine-readable code for an HTTP status."""
    return _package_status_code(status, policy=_PROBLEM_POLICY)


def title_for_status(status: int) -> str:
    """Canonical HTTP reason phrase, or a generic fallback for unknown statuses."""
    return _package_status_title(status, policy=_PROBLEM_POLICY)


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
    payload = _package_problem_payload(
        status=status,
        detail=detail,
        code=code or error_code_for_status(status),
        title=title,
        instance=instance,
        errors=errors,
        problem_type=PROBLEM_TYPE,
        policy=_PROBLEM_POLICY,
    )
    if errors:
        # Preserve the pre-adoption pass-through shape for caller-supplied
        # entries instead of quoin-web's empty-value normalization.
        payload["errors"] = errors
    if extra:
        # Preserve the historical extension behavior: caller-provided keys are
        # copied verbatim (including reserved keys) after the standard members.
        for key, value in extra.items():
            payload[key] = value
    return payload


def _needs_legacy_error_passthrough(errors: list[dict[str, str]] | None) -> bool:
    """True when quoin-web's error-entry normalization would alter entries."""
    if not errors:
        return False
    for entry in errors:
        if set(entry) != {"field", "code", "detail"}:
            return True
        if any(not isinstance(entry.get(key), str) for key in ("field", "code", "detail")):
            return True
        if not entry["code"]:
            return True
    return False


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
    resolved_code = code or error_code_for_status(status)
    if request is not None and not extra and not _needs_legacy_error_passthrough(errors):
        return _package_problem_response(
            request,
            status=status,
            code=resolved_code,
            detail=detail,
            title=title,
            errors=errors,
            headers=headers,
            config=_FASTAPI_CONFIG,
        )
    return JSONResponse(
        status_code=status,
        content=problem_payload(
            status=status,
            detail=detail,
            code=resolved_code,
            title=title,
            instance=request.url.path if request is not None else None,
            errors=errors,
            extra=extra,
        ),
        media_type=PROBLEM_CONTENT_TYPE,
        headers=headers,
    )
