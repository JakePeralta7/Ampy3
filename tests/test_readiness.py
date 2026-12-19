"""Readiness behind an injected probe service (EAB-7 / XAPP-07)."""

from __future__ import annotations

import asyncio
import time

from fastapi.testclient import TestClient

from src import main
from src.app import db as db_module
from src.app.readiness import (
    NOT_CONFIGURED,
    OK,
    READY_TIMEOUT_SECONDS,
    UNAVAILABLE,
    DatabaseProbe,
    ReadinessService,
    default_readiness_service,
    get_readiness_service,
)


class _Probe:
    def __init__(self, *, result: str = OK, error: Exception | None = None, delay: float = 0.0):
        self.result = result
        self.error = error
        self.delay = delay

    async def database(self) -> str:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.result


class _Connection:
    async def execute(self, _statement):
        return None


class _ConnectCM:
    def __init__(self, engine):
        self._engine = engine

    async def __aenter__(self):
        if self._engine.error is not None:
            raise self._engine.error
        return _Connection()

    async def __aexit__(self, *_exc):
        return False


class _Engine:
    def __init__(self, *, error: Exception | None = None):
        self.error = error

    def connect(self):
        return _ConnectCM(self)


def test_default_timeout_is_two_seconds():
    assert READY_TIMEOUT_SECONDS == 2.0


async def test_service_returns_probe_status():
    service = ReadinessService(_Probe(result=OK))
    assert await service.database_status() == OK


async def test_service_degrades_errors_to_unavailable():
    service = ReadinessService(_Probe(error=RuntimeError("db down")))
    assert await service.database_status() == UNAVAILABLE


async def test_service_bounds_a_slow_probe():
    service = ReadinessService(_Probe(delay=5.0), timeout=0.05)
    started = time.monotonic()
    assert await service.database_status() == UNAVAILABLE
    assert time.monotonic() - started < 1.0


async def test_database_probe_reports_not_configured_without_engine():
    assert await DatabaseProbe(lambda: None).database() == NOT_CONFIGURED


async def test_database_probe_pings_an_engine():
    engine = _Engine()
    assert await DatabaseProbe(lambda: engine).database() == OK


def test_get_readiness_service_prefers_app_state():
    service = ReadinessService(_Probe())
    previous = getattr(main.app.state, "readiness_service", None)
    main.app.state.readiness_service = service
    try:
        assert get_readiness_service(main.app) is service
    finally:
        if previous is None:
            del main.app.state.readiness_service
        else:
            main.app.state.readiness_service = previous


def test_get_readiness_service_falls_back_to_default():
    previous = getattr(main.app.state, "readiness_service", None)
    if previous is not None:
        del main.app.state.readiness_service
    try:
        resolved = get_readiness_service(main.app)
        assert isinstance(resolved, ReadinessService)
        assert isinstance(default_readiness_service(), ReadinessService)
    finally:
        if previous is not None:
            main.app.state.readiness_service = previous


def test_route_uses_injected_service(monkeypatch):
    monkeypatch.setattr(
        main.app.state,
        "readiness_service",
        ReadinessService(_Probe(result=OK)),
        raising=False,
    )
    response = TestClient(main.app).get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": OK}}
    assert response.headers["Cache-Control"] == "no-store"


def test_route_reports_injected_failure(monkeypatch):
    monkeypatch.setattr(
        main.app.state,
        "readiness_service",
        ReadinessService(_Probe(error=RuntimeError("boom"))),
        raising=False,
    )
    response = TestClient(main.app).get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "checks": {"database": UNAVAILABLE}}


def test_default_probe_reads_the_live_engine(monkeypatch):
    monkeypatch.setattr(db_module, "async_engine", _Engine())
    response = TestClient(main.app).get("/readyz")
    assert response.status_code == 200
