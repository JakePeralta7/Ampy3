"""Health unification: /readyz alias, bounded readiness, SPA trap (D2/D3/D6).

Proven shapes mirrored from the gateway/Dispatch waves: readiness is a
typed never-raises JSON body at 200/503 with ``Cache-Control: no-store``,
liveness stays shallow and unchanged, unknown API-space / probe-shaped
paths answer JSON 404 (never SPA HTML), and the compose web healthcheck
probes liveness while the CI smoke check keeps probing readiness.
"""

import asyncio
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from src import main
from src.app import db as db_module
from src.app.settings import settings

REPO_ROOT = Path(__file__).resolve().parents[1]
READINESS_PATHS = ["/readyz", "/health/ready"]


class _FakeConnection:
    async def execute(self, _statement):
        return None


class _FakeConnectCM:
    def __init__(self, engine):
        self._engine = engine

    async def __aenter__(self):
        if self._engine.delay:
            await asyncio.sleep(self._engine.delay)
        if self._engine.error is not None:
            raise self._engine.error
        return _FakeConnection()

    async def __aexit__(self, *_exc):
        return False


class _FakeEngine:
    """Minimal async-engine stand-in for the readiness DB leg."""

    def __init__(self, *, error=None, delay=0.0):
        self.error = error
        self.delay = delay

    def connect(self):
        return _FakeConnectCM(self)


class _RaisingConnectEngine:
    def connect(self):
        raise RuntimeError("connect exploded")


@contextmanager
def _app_configured(value):
    """Save/restore ``app.state.configured`` (see test_unconfigured_gate)."""
    state = main.app.state
    try:
        old = state.configured
        had_old = True
    except AttributeError:
        old = None
        had_old = False
    state.configured = value
    try:
        yield
    finally:
        if had_old:
            state.configured = old
        else:
            with suppress(AttributeError, KeyError):
                del state.configured


def _client():
    # Default raise_server_exceptions=True: reaching an assertion on a
    # failure path proves the readiness handler never raises.
    return TestClient(main.app)


# -- Liveness (unchanged) ---------------------------------------------------


def test_liveness_unchanged_and_shallow(monkeypatch):
    monkeypatch.setattr(db_module, "async_engine", _RaisingConnectEngine())
    response = _client().get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# -- Readiness alias + shape -------------------------------------------------


def test_readiness_routes_registered():
    paths = {getattr(route, "path", None) for route in main.app.routes}
    assert {"/health", "/health/ready", "/readyz"} <= paths


@pytest.mark.parametrize("path", READINESS_PATHS)
def test_readiness_ready_shape_and_no_store(monkeypatch, path):
    monkeypatch.setattr(db_module, "async_engine", _FakeEngine())
    response = _client().get(path)
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok"}}
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Content-Type"].startswith("application/json")


@pytest.mark.parametrize("path", READINESS_PATHS)
def test_readiness_db_failure_503_shape(monkeypatch, path):
    monkeypatch.setattr(db_module, "async_engine", _FakeEngine(error=RuntimeError("db down")))
    response = _client().get(path)
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "unavailable"},
    }
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", READINESS_PATHS)
def test_readiness_engine_none_is_not_configured(monkeypatch, path):
    monkeypatch.setattr(db_module, "async_engine", None)
    response = _client().get(path)
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "not_configured"},
    }
    assert response.headers["Cache-Control"] == "no-store"


def test_readiness_never_raises_when_connect_raises(monkeypatch):
    monkeypatch.setattr(db_module, "async_engine", _RaisingConnectEngine())
    response = _client().get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "unavailable"}


# -- Readiness bound (2s, D6) ------------------------------------------------


def test_readiness_timeout_default_is_two_seconds():
    from src.app.readiness import READY_TIMEOUT_SECONDS

    assert READY_TIMEOUT_SECONDS == 2.0


def test_readiness_slow_dep_times_out_into_503(monkeypatch):
    from src.app.readiness import DatabaseProbe, ReadinessService

    monkeypatch.setattr(db_module, "async_engine", _FakeEngine(delay=5.0))
    monkeypatch.setattr(
        main.app.state,
        "readiness_service",
        ReadinessService(DatabaseProbe(lambda: db_module.async_engine), timeout=0.2),
        raising=False,
    )
    started = time.monotonic()
    response = _client().get("/readyz")
    elapsed = time.monotonic() - started
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "unavailable"},
    }
    assert elapsed < 2.0


# -- SPA trap (D2) -----------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/healthz", "/ready", "/livez", "/healthcheck", "/readyz/extra", "/health/unknown"]
)
def test_probe_shaped_paths_json_404_not_spa(path):
    response = _client().get(path)
    assert response.status_code == 404
    assert response.headers["Content-Type"].startswith(
        ("application/json", "application/problem+json")
    )
    assert "text/html" not in response.headers["Content-Type"]


@pytest.mark.parametrize("path", ["/api/definitely-unknown", "/api/v1/healthz", "/api"])
def test_unknown_api_paths_json_404(monkeypatch, path):
    monkeypatch.setattr(settings, "require_auth", False)
    with _app_configured(True):
        response = _client().get(path)
    assert response.status_code == 404
    assert response.headers["Content-Type"].startswith(
        ("application/json", "application/problem+json")
    )


@pytest.mark.skipif(
    not hasattr(main, "serve_spa") or not (main.web_dist_path / "index.html").is_file(),
    reason="SPA catch-all only registered when web/dist is built",
)
@pytest.mark.parametrize("path", ["/syncs", "/settings/server", "/explore/ytmusic"])
def test_spa_deep_links_still_html_200(path):
    response = _client().get(path)
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/html")


# -- Probe sites (D3) --------------------------------------------------------


def test_compose_web_healthcheck_probes_liveness():
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    healthcheck = compose["services"]["web"]["healthcheck"]
    test_cmd = " ".join(str(part) for part in healthcheck["test"])
    assert "http://localhost:80/health" in test_cmd
    assert "/health/ready" not in test_cmd
    assert "readyz" not in test_cmd
    # Timings unchanged by the inversion fix.
    assert healthcheck["interval"] == "30s"
    assert healthcheck["timeout"] == "5s"
    assert healthcheck["retries"] == 3
    assert healthcheck["start_period"] == "15s"


def test_dockerfile_has_no_readiness_probe():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text()
    assert "/health/ready" not in dockerfile
    assert "readyz" not in dockerfile
