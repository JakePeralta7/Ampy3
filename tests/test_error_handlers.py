"""Canonical problem envelope: domain errors, HTTP errors and validation."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, field_validator

from app.api.error_handlers import problem_response, register_exception_handlers
from app.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationFailedError,
)
from app.core.http_middleware import RequestIdMiddleware
from app.core.problems import (
    error_code_for_status,
    problem_payload,
    title_for_status,
)
from app.log_config import request_id_var
from app.schemas.problems import ProblemDetails

# Backend-only fixture: the frontend contract test consumes the shared
# @jakeperalta7/ui-components/test/errorEnvelopes table instead, so this JSON
# stays canonical-only and is read only by the Python problem-envelope test.
CONTRACT_ENVELOPES: dict[str, dict[str, object]] = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "web"
        / "src"
        / "test"
        / "error-envelopes.contract.json"
    ).read_text(encoding="utf-8")
)


class _Body(BaseModel):
    count: int


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapping: dict[str, int]


class _InternalError(AppError):
    status_code = 500
    code = "curated_internal"


class _ExplicitCodeError(AppError):
    status_code = 409
    code = "explicit_code"


class _ValidatedBody(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _reject_custom(cls, value: str) -> str:
        raise ValueError(f"rejected custom input {value} password=validator-secret")


def _app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/not-found")
    def _not_found() -> None:
        raise NotFoundError("sync 7 not found")

    @app.get("/conflict")
    def _conflict() -> None:
        raise ConflictError("already running")

    @app.get("/invalid")
    def _invalid() -> None:
        raise ValidationFailedError("bad yaml", details=["name: required"])

    @app.get("/invalid-map")
    def _invalid_map() -> None:
        raise ValidationFailedError("bad field", details={"base_url": "Invalid URL"})

    @app.get("/upstream")
    def _upstream() -> None:
        raise UpstreamUnavailableError("plex is down")

    @app.get("/http-error")
    def _http_error() -> None:
        raise HTTPException(status_code=404, detail="missing thing")

    @app.get("/http-structured")
    def _http_structured() -> None:
        raise HTTPException(status_code=418, detail={"field": "x"})

    @app.get("/internal")
    def _internal() -> None:
        raise _InternalError("curated failure", details={"field": "retry"})

    @app.get("/overridden-status")
    def _overridden_status() -> None:
        error = NotFoundError("moved")
        error.status_code = 418
        raise error

    @app.get("/explicit-code-override")
    def _explicit_code_override() -> None:
        error = _ExplicitCodeError("changed")
        error.status_code = 418
        raise error

    @app.get("/edge-errors")
    def _edge_errors(request: Request):
        return problem_response(
            request,
            status=400,
            detail="bad",
            errors=[{"field": "x", "code": "", "detail": "", "legacy": "kept"}],
        )

    @app.post("/items")
    def _items(body: _Body) -> _Body:
        return body

    @app.post("/strict")
    def _strict(body: _StrictBody) -> _StrictBody:
        return body

    @app.post("/validated")
    def _validated(body: _ValidatedBody) -> _ValidatedBody:
        return body

    return app


def _client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


def test_not_found_maps_to_canonical_404():
    response = _client().get("/not-found")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["type"] == "about:blank"
    assert body["title"] == "Not Found"
    assert body["status"] == 404
    assert body["code"] == "not_found"
    assert body["detail"] == "sync 7 not found"
    assert body["instance"] == "/not-found"
    assert "errors" not in body


def test_conflict_maps_to_409():
    response = _client().get("/conflict")

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


def test_validation_failure_maps_to_canonical_422_with_details():
    response = _client().get("/invalid")

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["detail"] == "bad yaml"
    assert body["errors"] == [{"field": "", "code": "invalid", "detail": "name: required"}]


def test_validation_failure_maps_to_canonical_field_map():
    response = _client().get("/invalid-map")

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "base_url", "code": "invalid", "detail": "Invalid URL"}
    ]


def test_upstream_failure_maps_to_502():
    response = _client().get("/upstream")

    assert response.status_code == 502
    assert response.json()["code"] == "upstream_unavailable"


def test_http_exception_uses_the_same_envelope():
    response = _client().get("/http-error")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["detail"] == "missing thing"
    assert body["code"] == "not_found"
    assert body["instance"] == "/http-error"


def test_request_validation_error_is_canonical_only():
    response = _client().post("/items", json={})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["detail"] == "Request validation failed"
    assert body["errors"] == [
        {
            "field": "count",
            "code": "missing",
            "detail": "Field required",
        }
    ]
    # The raw FastAPI issue list is no longer part of the wire contract.
    assert "validation_errors" not in body


@pytest.mark.parametrize("status", sorted(CONTRACT_ENVELOPES))
def test_contract_envelope_table_matches_problem_details(status: str):
    body = CONTRACT_ENVELOPES[status]

    problem = ProblemDetails.model_validate(body)

    assert problem.status == int(status)
    assert isinstance(problem.detail, str)
    # Canonical members only: no legacy alias such as `fields`.
    assert set(body) <= set(ProblemDetails.model_fields)


def test_request_id_is_correlated_into_the_envelope():
    client = TestClient(RequestIdMiddleware(_app()), raise_server_exceptions=False)

    response = client.get("/not-found", headers={"X-Request-ID": "corr-problem-1"})

    assert response.headers["x-request-id"] == "corr-problem-1"
    assert response.json()["request_id"] == "corr-problem-1"


@pytest.mark.parametrize(
    ("status", "code", "title"),
    [
        (400, "bad_request", "Bad Request"),
        (415, "unsupported_media_type", "Unsupported Media Type"),
        (418, "http_error", "I'm a Teapot"),
        (500, "internal_error", "Internal Server Error"),
        (502, "upstream_unavailable", "Bad Gateway"),
        (504, "upstream_timeout", "Gateway Timeout"),
        (599, "internal_error", "Error"),
    ],
)
def test_host_status_catalog_preserves_codes_and_titles(status, code, title):
    assert error_code_for_status(status) == code
    assert title_for_status(status) == title
    payload = problem_payload(status=status, detail="failure")
    assert payload["code"] == code
    assert payload["title"] == title
    assert payload["type"] == "about:blank"


def test_problem_payload_uses_ampy3_request_id_context_and_extra():
    assert "request_id" not in problem_payload(status=400, detail="bad")

    token = request_id_var.set("corr-problem-7")
    try:
        payload = problem_payload(
            status=400,
            detail="bad",
            instance="/api/items",
            errors=[{"field": "name", "code": "invalid", "detail": "bad name"}],
            extra={"trace_id": "trace-1"},
        )
    finally:
        request_id_var.reset(token)
    assert payload == {
        "type": "about:blank",
        "title": "Bad Request",
        "status": 400,
        "detail": "bad",
        "instance": "/api/items",
        "code": "bad_request",
        "request_id": "corr-problem-7",
        "errors": [{"field": "name", "code": "invalid", "detail": "bad name"}],
        "trace_id": "trace-1",
    }


def test_http_exception_structured_detail_maps_to_errors_and_status_title():
    response = _client().get("/http-structured")

    assert response.status_code == 418
    body = response.json()
    assert body["title"] == "I'm a Teapot"
    assert body["detail"] == "I'm a Teapot"
    assert body["code"] == "http_error"
    assert body["errors"] == [{"field": "field", "code": "invalid", "detail": "x"}]


def test_domain_500_keeps_curated_detail_and_errors():
    response = _client().get("/internal")

    assert response.status_code == 500
    body = response.json()
    assert body["title"] == "Internal Server Error"
    assert body["code"] == "curated_internal"
    assert body["detail"] == "curated failure"
    assert body["errors"] == [{"field": "field", "code": "invalid", "detail": "retry"}]


def test_request_validation_preserves_legacy_field_paths():
    client = _client()

    mapped = client.post("/strict", json={"mapping": {"planted-tag-key": "not-int"}})
    assert mapped.status_code == 422
    errors = mapped.json()["errors"]
    assert len(errors) == 1
    assert errors[0]["field"] == "mapping.planted-tag-key"
    assert errors[0]["code"] == "int_parsing"
    assert errors[0]["detail"]

    extra = client.post("/strict", json={"mapping": {}, "planted-extra": 1})
    assert extra.status_code == 422
    assert extra.json()["errors"] == [
        {
            "field": "planted-extra",
            "code": "extra_forbidden",
            "detail": "Extra inputs are not permitted",
        }
    ]


def test_request_validation_keeps_custom_detail_but_redacts_credentials():
    response = _client().post("/validated", json={"name": "visible-input"})

    assert response.status_code == 422
    assert "validator-secret" not in response.text
    error = response.json()["errors"][0]
    assert error["field"] == "name"
    assert error["code"] == "value_error"
    assert error["detail"] != "Invalid value"
    assert "rejected custom input" in error["detail"]


def test_status_override_rederives_status_code_but_keeps_declared_code():
    derived = _client().get("/overridden-status")
    assert derived.status_code == 418
    assert derived.json()["title"] == "I'm a Teapot"
    assert derived.json()["code"] == "http_error"

    declared = _client().get("/explicit-code-override")
    assert declared.status_code == 418
    assert declared.json()["title"] == "I'm a Teapot"
    assert declared.json()["code"] == "explicit_code"


def test_problem_response_and_payload_agree_on_noncanonical_error_entries():
    errors = [{"field": "x", "code": "", "detail": "", "legacy": "kept"}]
    response = _client().get("/edge-errors")

    assert response.status_code == 400
    assert response.json()["errors"] == errors
    payload = problem_payload(
        status=400,
        detail="bad",
        instance="/edge-errors",
        errors=errors,
    )
    assert response.json()["errors"] == payload["errors"]
