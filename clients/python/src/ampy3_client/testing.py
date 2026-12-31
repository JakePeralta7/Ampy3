"""Test doubles for consumers of ampy3-client.

No network, no sleeps: a fake transport records every prepared request and
returns scripted raw responses, so tests can assert exactly what the client
would have sent. The generic fakes come from ``quoin-client``.
"""

from __future__ import annotations

from collections.abc import Mapping
from json import dumps
from typing import Any

from quoin_client.testing import AsyncFakeTransport, FakeTransport

from .transport import PreparedRequest, RawResponse, SyncTransport

__all__ = [
    "AsyncFakeTransport",
    "FakeTransport",
    "RecordedTransport",
    "make_problem",
    "make_response",
]


def make_response(
    status: int,
    json: Any = None,
    headers: Mapping[str, str] | None = None,
) -> RawResponse:
    """Build a :class:`RawResponse` with a JSON body and sensible headers.

    ``json`` is serialized as UTF-8; ``None`` produces an empty body. An
    ``x-request-id`` header is echoed into ``request_id`` like the real
    transports do.
    """
    response_headers: dict[str, str] = {"content-type": "application/json"}
    if headers:
        response_headers.update(headers)
    content = b"" if json is None else dumps(json).encode("utf-8")
    request_id = next(
        (value for key, value in response_headers.items() if key.lower() == "x-request-id"),
        None,
    )
    return RawResponse(
        status_code=status,
        headers=response_headers,
        content=content,
        request_id=request_id,
    )


def make_problem(
    status: int,
    *,
    code: str,
    detail: str,
    title: str | None = None,
    request_id: str | None = None,
    errors: list[dict[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> RawResponse:
    """Build an RFC 9457 problem response the way Ampy3 renders it."""
    payload: dict[str, Any] = {
        "type": "about:blank",
        "title": title
        or {401: "Unauthorized", 403: "Forbidden", 404: "Not Found"}.get(status, "Error"),
        "status": status,
        "detail": detail,
        "code": code,
    }
    if request_id:
        payload["request_id"] = request_id
    if errors:
        payload["errors"] = errors
    response_headers = {"content-type": "application/problem+json"}
    if headers:
        response_headers.update(headers)
    return RawResponse(
        status_code=status,
        headers=response_headers,
        content=dumps(payload).encode("utf-8"),
        request_id=request_id,
    )


class RecordedTransport:
    """Wraps a transport and records every request and response."""

    def __init__(self, inner: SyncTransport) -> None:
        self._inner = inner
        self.requests: list[PreparedRequest] = []
        self.responses: list[RawResponse] = []

    def send(self, request: PreparedRequest) -> RawResponse:
        self.requests.append(request)
        response = self._inner.send(request)
        self.responses.append(response)
        return response

    def close(self) -> None:
        self._inner.close()
