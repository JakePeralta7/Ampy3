"""Regressions for Phase 1 security hardening."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from src import main
from src.app.api import syncs as syncs_api
from src.app.auth import plex as plex_auth_module
from src.app.auth import router as auth_router
from src.app.auth.dependencies import CurrentUser
from src.app.core.cors import cors_policy, validate_cors_settings
from src.app.core.trusted_proxies import forwarded_proto
from src.app.services import owner as owner_module
from src.app.services import sync_service as sync_service_module
from src.app.services import sync_task_status as sync_task_status_module
from src.app.services.sync_service import SyncNotFoundError
from src.app.settings import settings as process_settings


def test_cors_policy_requires_auth_true():
    """require_auth=true returns the configured app_url with credentials."""
    from src.app.settings import Settings

    class TestSettings:
        require_auth = True
        app_url = "https://app.example.com"

    origins, creds = cors_policy(TestSettings())
    assert origins == ["https://app.example.com"]
    assert creds is True


def test_cors_policy_requires_auth_false():
    """require_auth=false returns wildcard with no credentials."""

    class TestSettings:
        require_auth = False
        app_url = "https://app.example.com"

    origins, creds = cors_policy(TestSettings())
    assert origins == ["*"]
    assert creds is False


def test_cors_policy_invalid_config_denies_all():
    """require_auth=true without app_url returns deny-all (fail closed)."""

    class TestSettings:
        require_auth = True
        app_url = ""

    origins, creds = cors_policy(TestSettings())
    assert origins == []
    assert creds is False


def test_validate_cors_settings_requires_app_url_when_auth_enabled(monkeypatch):
    monkeypatch.setattr(main.settings, "require_auth", True)
    original_app_url = main.settings.app_url
    object.__setattr__(main.settings, "app_url", "")
    try:
        with pytest.raises(RuntimeError, match="APP_URL"):
            validate_cors_settings()
    finally:
        object.__setattr__(main.settings, "app_url", original_app_url)


def test_dynamic_cors_middleware_preflight_succeeds(monkeypatch):
    """OPTIONS preflight passes through CORS before session middleware."""
    from src.app.core.cors import DynamicCORSMiddleware

    monkeypatch.setattr(main.settings, "require_auth", True)
    monkeypatch.setattr(main.settings, "app_url", "https://app.example.com")

    app = FastAPI()
    app.add_middleware(DynamicCORSMiddleware)

    @app.get("/api/test")
    async def test_endpoint():
        return {"ok": True}

    with TestClient(app) as client:
        # Preflight should succeed with CORS headers
        r = client.options(
            "/api/test",
            headers={"Origin": "https://app.example.com", "Access-Control-Request-Method": "GET"},
        )
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == "https://app.example.com"
        assert r.headers["access-control-allow-credentials"] == "true"

        # Actual request with allowed origin
        r2 = client.get("/api/test", headers={"Origin": "https://app.example.com"})
        assert r2.status_code == 200
        assert r2.headers["access-control-allow-origin"] == "https://app.example.com"


def test_dynamic_cors_middleware_blocks_disallowed_origin(monkeypatch):
    """Disallowed origin gets no CORS headers on actual request."""
    from src.app.core.cors import DynamicCORSMiddleware

    monkeypatch.setattr(main.settings, "require_auth", True)
    monkeypatch.setattr(main.settings, "app_url", "https://app.example.com")

    app = FastAPI()
    app.add_middleware(DynamicCORSMiddleware)

    @app.get("/api/test")
    async def test_endpoint():
        return {"ok": True}

    with TestClient(app) as client:
        r = client.get("/api/test", headers={"Origin": "https://evil.example"})
        # Starlette returns 200 but without CORS headers for disallowed origins
        assert r.status_code == 200
        assert "access-control-allow-origin" not in r.headers


def test_dynamic_cors_middleware_preflight_rejection_is_canonical(monkeypatch):
    """A rejected preflight keeps its 400 but answers the problem envelope."""
    from src.app.core.cors import DynamicCORSMiddleware

    monkeypatch.setattr(main.settings, "require_auth", True)
    monkeypatch.setattr(main.settings, "app_url", "https://app.example.com")

    app = FastAPI()
    app.add_middleware(DynamicCORSMiddleware)

    @app.get("/api/test")
    async def test_endpoint():
        return {"ok": True}

    with TestClient(app) as client:
        r = client.options(
            "/api/test",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        )

    assert r.status_code == 400
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert body["status"] == 400
    assert body["code"] == "bad_request"
    assert body["detail"] == "Disallowed CORS origin"
    assert body["instance"] == "/api/test"
    assert "access-control-allow-origin" not in r.headers


async def test_setup_endpoint_is_public(monkeypatch):
    monkeypatch.setattr(main.settings, "require_auth", True)
    request = SimpleNamespace(
        method="POST",
        url=SimpleNamespace(path="/api/v1/settings/setup"),
        cookies={},
        headers={},
        client=None,
        state=SimpleNamespace(),
    )
    called = []

    async def call_next(next_request):
        called.append(next_request)
        return Response(status_code=200)

    response = await main.session_middleware(request, call_next)

    assert response.status_code == 200
    assert called == [request]


async def test_settings_endpoint_still_requires_auth(monkeypatch):
    monkeypatch.setattr(main.settings, "require_auth", True)
    request = SimpleNamespace(
        method="GET",
        url=SimpleNamespace(path="/api/v1/settings/"),
        cookies={},
        headers={},
        client=None,
        state=SimpleNamespace(),
    )

    async def call_next(next_request):
        pytest.fail("unauthenticated request reached the handler")

    response = await main.session_middleware(request, call_next)

    assert response.status_code == 401


def test_forwarded_proto_requires_a_trusted_peer():
    assert (
        forwarded_proto(
            "203.0.113.5",
            "https",
            behind_proxy=True,
            trusted_proxies=["10.0.0.0/8"],
        )
        is None
    )
    assert (
        forwarded_proto(
            "10.0.0.5",
            "https, http",
            behind_proxy=True,
            trusted_proxies=["10.0.0.0/8"],
        )
        == "https"
    )
    assert (
        forwarded_proto(
            "10.0.0.5",
            "https",
            behind_proxy=False,
            trusted_proxies=["10.0.0.0/8"],
        )
        is None
    )


def test_cookie_secure_ignores_spoofed_forwarded_proto(monkeypatch):
    monkeypatch.setattr(process_settings, "app_env", "development")
    monkeypatch.setattr(process_settings, "behind_proxy", True)
    monkeypatch.setattr(process_settings, "trusted_proxies", ["10.0.0.0/8"])
    request = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.9"),
        headers={"x-forwarded-proto": "https"},
    )

    assert auth_router._cookie_secure(request) is False

    request.client.host = "10.0.0.9"
    assert auth_router._cookie_secure(request) is True


async def test_machine_identifier_blocks_cross_origin_redirect(monkeypatch):
    class RedirectResponse:
        status_code = 302
        headers = {"location": "https://evil.example.com/identity"}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, headers=None):
            assert url == "http://plex.local:32400"
            assert headers == {"X-Plex-Token": "token123"}
            return RedirectResponse()

    monkeypatch.setattr(plex_auth_module.httpx, "AsyncClient", FakeClient)

    machine_id, error = await auth_router._fetch_machine_identifier(
        "http://plex.local:32400", "token123"
    )

    assert machine_id is None
    assert "cross-origin redirect blocked" in error


async def test_owner_registration_rolls_back_when_another_user_wins(monkeypatch):
    class FakeSession:
        def __init__(self):
            self.added = []
            self.rolled_back = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def add(self, row):
            self.added.append(row)

        async def commit(self):
            raise IntegrityError("INSERT", None, Exception("duplicate key"))

        async def rollback(self):
            self.rolled_back = True

    session = FakeSession()
    monkeypatch.setattr(owner_module, "AsyncSessionLocal", lambda: session)

    assert await auth_router._try_register_owner("user-1", "token") is False
    assert session.rolled_back


async def test_get_client_id_rolls_back_and_rereads_when_insert_races(monkeypatch):
    """A concurrent first login wins the ``plex_client_id`` insert.

    Mirrors ``_try_register_owner``: the loser must catch the
    IntegrityError on the PK, roll back, and re-select the winning row
    instead of propagating a 500.
    """

    class _Result:
        def __init__(self, scalar):
            self._scalar = scalar

        def scalar_one_or_none(self):
            return self._scalar

    class FakeSession:
        def __init__(self):
            # First select: no row yet. Re-select after rollback: winner.
            self._results = [_Result(None), _Result(SimpleNamespace(value="winner-id"))]
            self.added = []
            self.rolled_back = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, stmt):
            return self._results.pop(0)

        def add(self, row):
            self.added.append(row)

        async def commit(self):
            raise IntegrityError("INSERT", None, Exception("duplicate key"))

        async def rollback(self):
            self.rolled_back = True

    session = FakeSession()
    monkeypatch.setattr(owner_module, "AsyncSessionLocal", lambda: session)

    assert await auth_router._get_client_id() == "winner-id"
    assert session.rolled_back
    assert len(session.added) == 1


async def test_sync_status_ignores_ownership_fields_in_celery_result(monkeypatch):
    monkeypatch.setattr(
        sync_task_status_module, "get_sync_id_for_task_async", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        sync_task_status_module,
        "_get_sync_status_task",
        lambda task_id: {
            "ready": True,
            "result": {"sync_id": 42, "user_id": "user-1"},
        },
    )

    with pytest.raises(SyncNotFoundError) as exc_info:
        await syncs_api.get_sync_status(
            task_id="task-x", db=None, _user=CurrentUser(plex_user_id="user-1")
        )

    assert exc_info.value.status_code == 404


async def test_lifespan_does_not_raise_middleware_error(monkeypatch):
    """Lifespan must not raise 'Cannot add middleware after an application has started'.

    The old _configure_cors() called app.add_middleware() inside lifespan, which
    raised because Starlette builds the middleware stack on the first ASGI call
    (the lifespan call itself). The new DynamicCORSMiddleware is registered at
    import time, so lifespan only validates settings.
    """
    # Stub out all the external dependencies that lifespan touches
    monkeypatch.setattr(main.settings, "require_auth", True)
    monkeypatch.setattr(main.settings, "app_url", "https://app.example.com")
    monkeypatch.setattr(main.settings, "secret_key", "a" * 32)

    async def noop(*args, **kwargs):
        pass

    class FakeValkey:
        async def set(self, *args, **kwargs):
            pass

        async def publish(self, *args, **kwargs):
            pass

    monkeypatch.setattr("src.main.init_db", noop)
    monkeypatch.setattr("src.main.load_settings_overrides_async", lambda: {})
    monkeypatch.setattr("src.main.validate_worker_startup", lambda *a, **k: None)
    monkeypatch.setattr("src.main.get_sync_target", lambda *a, **k: None)
    monkeypatch.setattr("src.main.SchedulerService.start", noop)
    monkeypatch.setattr("src.main.purge_expired_sessions", noop)
    monkeypatch.setattr("src.app.services.get_valkey_client", lambda: FakeValkey())

    app = FastAPI(lifespan=main.lifespan)

    # Enter the lifespan context - this is where the old code raised RuntimeError
    async with main.lifespan(app):
        pass  # If we reach here, no RuntimeError was raised
