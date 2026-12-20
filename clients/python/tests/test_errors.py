"""The problem-envelope parser and the typed error hierarchy."""

from __future__ import annotations

import pytest

from ampy3_client.errors import (
    Ampy3ClientError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ProtocolError,
    RateLimitedError,
    ServerError,
    ValidationFailedError,
    error_from_response,
)


def test_problem_envelope_fields_are_preserved(problem) -> None:
    error = error_from_response(
        status=422,
        content=problem(
            422,
            code="validation_error",
            detail="Request validation failed",
            errors=[
                {"field": "name", "code": "too_long", "detail": "too long"},
                {"field": "name", "code": "too_long", "detail": "too long"},
                {"field": "scopes.0", "code": "literal_error", "detail": "bad scope"},
                {"field": "", "code": "x", "detail": "no field"},
                "not a dict",
            ],
            title="Unprocessable Entity",
        ),
        headers={},
        request_id="header-rid",
    )
    assert isinstance(error, ValidationFailedError)
    assert error.code == "validation_error"
    assert error.detail == "Request validation failed"
    assert error.message == "Request validation failed"
    assert error.request_id == "req-test-1"
    assert error.status == 422
    assert error.title == "Unprocessable Entity"
    assert error.problem_type == "about:blank"
    assert [entry.field for entry in error.errors] == ["name", "name", "scopes.0"]
    assert error.fields == {"name": ["too long"], "scopes.0": ["bad scope"]}
    assert "validation_error" in str(error)
    assert "HTTP 422" in str(error)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (400, ValidationFailedError),
        (422, ValidationFailedError),
        (429, RateLimitedError),
        (500, ServerError),
        (502, ServerError),
        (418, Ampy3ClientError),
    ],
)
def test_status_maps_to_the_typed_hierarchy(problem, status, expected) -> None:
    error = error_from_response(status=status, content=problem(status), headers={})
    assert type(error) is expected


def test_server_errors_are_retryable_only_for_transient_statuses(problem) -> None:
    assert error_from_response(status=503, content=problem(503), headers={}).retryable
    assert not error_from_response(status=500, content=problem(500), headers={}).retryable


def test_request_id_falls_back_to_the_header(problem) -> None:
    error = error_from_response(
        status=404,
        content=problem(404, request_id=None),
        headers={},
        request_id="header-only",
    )
    assert error.request_id == "header-only"


def test_429_reads_retry_after_seconds(problem) -> None:
    error = error_from_response(status=429, content=problem(429), headers={"Retry-After": " 12 "})
    assert isinstance(error, RateLimitedError)
    assert error.retry_after == 12.0


def test_429_reads_retry_after_http_date(problem) -> None:
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime

    moment = datetime.now(UTC) + timedelta(seconds=30)
    error = error_from_response(
        status=429,
        content=problem(429),
        headers={"retry-after": format_datetime(moment, usegmt=True)},
    )
    assert isinstance(error, RateLimitedError)
    assert error.retry_after is not None
    assert 0 <= error.retry_after <= 31


def test_429_ignores_a_malformed_retry_after(problem) -> None:
    error = error_from_response(status=429, content=problem(429), headers={"Retry-After": "soon"})
    assert isinstance(error, RateLimitedError)
    assert error.retry_after is None


@pytest.mark.parametrize("content", [b"", b"not json", b"[1, 2]", b'{"detail": "no code"}'])
def test_malformed_error_bodies_become_protocol_errors(content) -> None:
    error = error_from_response(status=502, content=content, headers={}, request_id="rid")
    assert isinstance(error, ProtocolError)
    assert error.status == 502
    assert error.request_id == "rid"
    assert error.retryable


def test_detail_falls_back_to_title_then_status(problem) -> None:
    titled = error_from_response(
        status=403,
        content=b'{"code": "forbidden", "title": "Nope"}',
        headers={},
    )
    assert titled.detail == "Nope"
    bare = error_from_response(status=403, content=b'{"code": "forbidden"}', headers={})
    assert bare.detail == "HTTP 403"
