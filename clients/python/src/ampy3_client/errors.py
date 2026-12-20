"""Errors raised by ampy3-client.

Ampy3 reports failures as RFC 9457 ``application/problem+json`` objects with
the ``code``, ``request_id`` and ``errors`` extensions. The client parses that
envelope exactly once, in :func:`error_from_response`, and maps it onto the
hierarchy below; nothing else in the package re-parses an error body.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar

__all__ = [
    "RETRYABLE_STATUSES",
    "Ampy3ClientError",
    "AuthenticationError",
    "ConfigurationError",
    "ConflictError",
    "NotFoundError",
    "PermissionDeniedError",
    "ProblemError",
    "ProtocolError",
    "RateLimitedError",
    "ServerError",
    "TransportError",
    "ValidationFailedError",
    "error_from_response",
]

#: Statuses a retry policy may repeat: rate limiting and transient gateway or
#: upstream failures. Everything else (including every other 4xx) is
#: deterministic.
RETRYABLE_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class ProblemError:
    """One entry of the problem envelope's ``errors`` array."""

    field: str
    code: str
    detail: str


class Ampy3ClientError(Exception):
    """Base class for every error raised by ampy3-client.

    Attributes mirror Ampy3's problem envelope plus the HTTP context:
    ``code``, ``detail`` (the canonical message), ``status``, ``title``,
    ``problem_type``, ``instance``, ``request_id``, ``errors`` and
    ``retryable``. ``fields`` groups ``errors`` by field name.
    """

    default_code: ClassVar[str] = "ampy3_client_error"
    default_retryable: ClassVar[bool] = False

    code: str
    detail: str
    status: int | None
    title: str | None
    problem_type: str | None
    instance: str | None
    request_id: str | None
    errors: tuple[ProblemError, ...]
    retryable: bool

    def __init__(
        self,
        detail: str,
        *,
        code: str | None = None,
        status: int | None = None,
        title: str | None = None,
        problem_type: str | None = None,
        instance: str | None = None,
        request_id: str | None = None,
        errors: tuple[ProblemError, ...] | list[ProblemError] = (),
        retryable: bool | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = self.default_code if code is None else code
        self.status = status
        self.title = title
        self.problem_type = problem_type
        self.instance = instance
        self.request_id = request_id
        self.errors = tuple(errors)
        self.retryable = self.default_retryable if retryable is None else retryable

    @property
    def message(self) -> str:
        """Alias for :attr:`detail` (the canonical problem message)."""
        return self.detail

    @property
    def fields(self) -> dict[str, list[str]]:
        """The ``errors`` array grouped by field name."""
        grouped: dict[str, list[str]] = {}
        for error in self.errors:
            messages = grouped.setdefault(error.field, [])
            if error.detail not in messages:
                messages.append(error.detail)
        return grouped

    def __str__(self) -> str:
        context = [self.code]
        if self.status is not None:
            context.append(f"HTTP {self.status}")
        if self.request_id:
            context.append(f"request_id={self.request_id}")
        return f"{self.detail} ({'; '.join(context)})"


class ConfigurationError(Ampy3ClientError):
    """Invalid base URL, timeout, retry policy or client configuration."""

    default_code = "configuration_error"


class TransportError(Ampy3ClientError):
    """The request never produced an HTTP response (connect, timeout, TLS, DNS)."""

    default_code = "transport_error"
    default_retryable = True


class AuthenticationError(Ampy3ClientError):
    """HTTP 401: the bearer token is missing, invalid, expired or revoked."""

    default_code = "authentication_failed"


class PermissionDeniedError(Ampy3ClientError):
    """HTTP 403: the token is valid but lacks the required scope, or the path is forbidden."""

    default_code = "permission_denied"


class NotFoundError(Ampy3ClientError):
    """HTTP 404: the addressed object does not exist."""

    default_code = "not_found"


class ConflictError(Ampy3ClientError):
    """HTTP 409: the request conflicts with the current state."""

    default_code = "conflict"


class ValidationFailedError(Ampy3ClientError):
    """HTTP 400/422: the request body or parameters were rejected; see ``errors``."""

    default_code = "validation_failed"


class RateLimitedError(Ampy3ClientError):
    """HTTP 429: back off; ``retry_after`` carries the server hint in seconds."""

    default_code = "rate_limited"

    retry_after: float | None

    def __init__(
        self,
        detail: str,
        *,
        retry_after: float | None = None,
        retryable: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(detail, retryable=retryable, **kwargs)
        self.retry_after = retry_after


class ServerError(Ampy3ClientError):
    """HTTP 5xx: the server failed; 502/503/504 are marked retryable."""

    default_code = "server_error"


class ProtocolError(Ampy3ClientError):
    """The response was not the JSON contract Ampy3 promises."""

    default_code = "protocol_error"


def error_from_response(
    *,
    status: int,
    content: bytes = b"",
    headers: Mapping[str, str] | None = None,
    request_id: str | None = None,
) -> Ampy3ClientError:
    """Map one Ampy3 HTTP error response onto the typed hierarchy.

    The canonical ``{code, detail, title?, request_id?, errors?}`` problem
    envelope is parsed once here. A body that is not an envelope (non-JSON,
    a bare list, missing ``code``) becomes a :class:`ProtocolError` that still
    carries the status and request id.
    """
    response_headers = headers or {}
    retryable = status in RETRYABLE_STATUSES
    envelope = _parse_envelope(content, status)
    if envelope is None:
        return ProtocolError(
            f"Ampy3 returned a non-JSON or malformed error response (HTTP {status}).",
            status=status,
            request_id=request_id,
            retryable=retryable,
        )
    code, detail, title, problem_type, instance, errors, body_request_id = envelope
    common: dict[str, Any] = {
        "code": code,
        "status": status,
        "title": title,
        "problem_type": problem_type,
        "instance": instance,
        "request_id": body_request_id or request_id,
        "errors": errors,
    }
    if status == 401:
        return AuthenticationError(detail, **common)
    if status == 403:
        return PermissionDeniedError(detail, **common)
    if status == 404:
        return NotFoundError(detail, **common)
    if status == 409:
        return ConflictError(detail, **common)
    if status in (400, 422):
        return ValidationFailedError(detail, **common)
    if status == 429:
        return RateLimitedError(detail, retry_after=_retry_after(response_headers), **common)
    if 500 <= status <= 599:
        return ServerError(detail, retryable=retryable, **common)
    return Ampy3ClientError(detail, retryable=retryable, **common)


def _parse_envelope(
    content: bytes, status: int
) -> (
    tuple[
        str,
        str,
        str | None,
        str | None,
        str | None,
        tuple[ProblemError, ...],
        str | None,
    ]
    | None
):
    """Parse the problem envelope into its canonical fields."""
    if not content:
        return None
    try:
        payload = json.loads(content)
    except UnicodeDecodeError, ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    code = payload.get("code")
    if not isinstance(code, str) or not code:
        return None
    detail = _detail(payload, status)
    title = payload.get("title") if isinstance(payload.get("title"), str) else None
    problem_type = payload.get("type") if isinstance(payload.get("type"), str) else None
    instance = payload.get("instance") if isinstance(payload.get("instance"), str) else None
    request_id = payload.get("request_id")
    return (
        code,
        detail,
        title,
        problem_type,
        instance,
        _errors(payload.get("errors")),
        request_id if isinstance(request_id, str) and request_id else None,
    )


def _detail(payload: Mapping[str, Any], status: int) -> str:
    for key in ("detail", "title"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return f"HTTP {status}"


def _errors(raw_errors: Any) -> tuple[ProblemError, ...]:
    """Project the canonical ``errors`` array, skipping malformed entries."""
    errors: list[ProblemError] = []
    if not isinstance(raw_errors, list):
        return ()
    for entry in raw_errors:
        if not isinstance(entry, dict):
            continue
        field = entry.get("field")
        detail = entry.get("detail")
        if not isinstance(field, str) or not field:
            continue
        if not isinstance(detail, str) or not detail:
            continue
        code = entry.get("code")
        errors.append(
            ProblemError(
                field=field,
                code=code if isinstance(code, str) and code else "invalid",
                detail=detail,
            )
        )
    return tuple(errors)


def _retry_after(headers: Mapping[str, str]) -> float | None:
    value = _header(headers, "retry-after")
    if value is None:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        date_seconds = _retry_after_date(text)
        if date_seconds is None:
            return None
        seconds = date_seconds
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _retry_after_date(text: str) -> float | None:
    try:
        moment = parsedate_to_datetime(text)
    except TypeError, ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    delta = (moment - datetime.now(UTC)).total_seconds()
    return max(delta, 0.0)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None
