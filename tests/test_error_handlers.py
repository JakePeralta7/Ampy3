"""Canonical problem envelope: domain errors, HTTP errors and validation."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from src.app.api.error_handlers import register_exception_handlers
from src.app.core.errors import (
    ConflictError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationFailedError,
)
from src.app.core.http_middleware import RequestIdMiddleware
from src.app.schemas.problems import ProblemDetails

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

    @app.post("/items")
    def _items(body: _Body) -> _Body:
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
