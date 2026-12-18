"""Domain errors map to HTTP statuses in one place."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.app.api.error_handlers import register_exception_handlers
from src.app.core.errors import (
    ConflictError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationFailedError,
)


def _client() -> TestClient:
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

    return TestClient(app, raise_server_exceptions=False)


def test_not_found_maps_to_404():
    response = _client().get("/not-found")

    assert response.status_code == 404
    assert response.json() == {"detail": "sync 7 not found"}


def test_conflict_maps_to_409():
    assert _client().get("/conflict").status_code == 409


def test_validation_failure_maps_to_422_with_details():
    response = _client().get("/invalid")

    assert response.status_code == 422
    assert response.json() == {"detail": "bad yaml", "errors": ["name: required"]}


def test_validation_failure_maps_to_422_with_field_map():
    response = _client().get("/invalid-map")

    assert response.status_code == 422
    assert response.json() == {
        "detail": "bad field",
        "errors": {"base_url": "Invalid URL"},
    }


def test_upstream_failure_maps_to_502():
    assert _client().get("/upstream").status_code == 502
