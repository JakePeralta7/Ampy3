"""Task 11: security headers, signed CSRF, WebSocket lifecycle, input bounds.

Hermetic like the other security suites: handlers/middleware are called
with fakes, Valkey/DB are patched out, no network.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from app import main
from app.api import settings as settings_api
from app.api import targets as targets_api
from app.api import websocket as ws_api
from app.auth import router as auth_router
from app.auth.csrf import (
    CSRF_COOKIE,
    CSRF_HEADER,
    LOCAL_BINDING,
    mint_csrf_token,
    verify_csrf_token,
)
from app.auth.dependencies import CurrentUser
from app.core.http_middleware import (
    CSP_REPORT_ONLY,
    MAX_REQUEST_BODY_BYTES,
    RequestBodyLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.schemas.match_rules import MatchRuleCreate, ReorderInput, TestRequest, TrackTestInput
from app.schemas.sources import SourceTestRequest
from app.schemas.syncs import MatchTrackInput
from app.schemas.targets import TargetTestRequest
from app.services import audit as audit_service
from app.services import rate_limit as rate_limit_module
from app.services.settings_service import SettingsService
from app.services.websocket_manager import WebSocketConnectionManager
from app.settings import settings
from tests.test_csrf import _Request as CsrfRequest


@pytest.fixture
def signed_env(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "session_ttl_hours", 168)
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "app_url", "http://localhost:8000")
    monkeypatch.setattr(main, "log_security_event", AsyncMock())
    return settings


def make_http_request(path="/", method="GET", headers=None, cookies=None, ip="203.0.113.9"):
    raw_headers = [(b"host", b"testserver")]
    for name, value in (headers or {}).items():
        raw_headers.append((name.lower().encode(), value.encode()))
    if cookies:
        raw_headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": raw_headers,
        "client": (ip, 1234),
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


# ── Security headers middleware ───────────────────────────────────────────


async def _dummy_app(scope, receive, send):
    await receive()
    body = b"ok"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _headers_client(monkeypatch, **overrides):
    for key, value in overrides.items():
        monkeypatch.setattr(settings, key, value)
    return TestClient(SecurityHeadersMiddleware(_dummy_app), raise_server_exceptions=False)


def test_security_headers_on_api_response(signed_env, monkeypatch):
    client = _headers_client(monkeypatch)
    response = client.get("/api/v1/settings/")
    assert response.headers["Content-Security-Policy-Report-Only"] == CSP_REPORT_ONLY
    assert "default-src 'self'" in response.headers["Content-Security-Policy-Report-Only"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "Strict-Transport-Security" not in response.headers  # plain http dev


def test_hsts_only_when_https_or_production(signed_env, monkeypatch):
    secure_client = TestClient(
        SecurityHeadersMiddleware(_dummy_app),
        base_url="https://testserver",
        raise_server_exceptions=False,
    )
    assert "max-age=" in secure_client.get("/").headers["Strict-Transport-Security"]

    monkeypatch.setattr(settings, "app_env", "production")
    prod_client = _headers_client(monkeypatch)
    assert "max-age=" in prod_client.get("/").headers["Strict-Transport-Security"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/settings/"),
        ("GET", "/api/v1/settings"),
        ("POST", "/api/v1/settings/rotate-secret-key"),
        ("GET", "/api/v1/audit/logs"),
    ],
)
def test_no_store_on_sensitive_responses(signed_env, monkeypatch, method, path):
    client = _headers_client(monkeypatch)
    response = client.request(method, path)
    assert response.headers["Cache-Control"] == "no-store"


def test_no_store_not_added_to_ordinary_responses(signed_env, monkeypatch):
    client = _headers_client(monkeypatch)
    assert "Cache-Control" not in client.get("/health").headers


def test_headers_present_on_real_app_responses(signed_env):
    client = TestClient(main.app, raise_server_exceptions=False)
    health = client.get("/health")
    assert health.headers["Content-Security-Policy-Report-Only"] == CSP_REPORT_ONLY
    assert health.headers["X-Content-Type-Options"] == "nosniff"
    # SPA-fallback-shaped request (routing may 404 without a built dist,
    # but the outermost middleware still applies the headers).
    spa = client.get("/")
    assert spa.headers["Content-Security-Policy-Report-Only"] == CSP_REPORT_ONLY


# ── Body size limit ───────────────────────────────────────────────────────


def test_oversized_body_rejected_413_by_real_app(signed_env):
    client = TestClient(main.app, raise_server_exceptions=False)
    response = client.post("/api/v1/syncs/", json={"x": "a" * (MAX_REQUEST_BODY_BYTES + 1)})
    assert response.status_code == 413
    assert response.headers["Content-Security-Policy-Report-Only"] == CSP_REPORT_ONLY
    assert response.headers["Content-Type"] == "application/problem+json"
    assert response.json()["code"] == "payload_too_large"


async def _run_asgi(app, messages, headers=None):
    sent: list[dict] = []
    incoming = list(messages)

    async def receive():
        return incoming.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/syncs/",
        "headers": headers or [],
        "client": ("203.0.113.9", 1),
        "scheme": "http",
        "server": ("testserver", 80),
        "query_string": b"",
    }
    await app(scope, receive, send)
    return sent


async def test_body_limit_streams_without_content_length():
    sent = []
    downstream_called = False

    async def downstream(scope, receive, send):
        nonlocal downstream_called
        downstream_called = True

    chunk = b"a" * (1024 * 1024)
    messages = [
        {"type": "http.request", "body": chunk, "more_body": True},
        {"type": "http.request", "body": chunk, "more_body": True},
        {"type": "http.request", "body": b"b", "more_body": False},
    ]
    middleware = RequestBodyLimitMiddleware(downstream)
    sent = await _run_asgi(middleware, messages)
    assert downstream_called is False
    assert sent[0]["status"] == 413


# ── Signed CSRF through the app ───────────────────────────────────────────


def test_signed_csrf_roundtrip_through_app(signed_env):
    client = TestClient(main.app, raise_server_exceptions=False)
    issued = client.get("/health")
    token = issued.cookies[CSRF_COOKIE]
    assert "." in token  # nonce.signature
    assert verify_csrf_token(token, LOCAL_BINDING)
    assert "Max-Age=604800" in issued.headers.get_list("set-cookie")[0] or (
        "604800" in str(issued.headers)
    )

    # Matching cookie+header passes the CSRF gate (handler then decides).
    allowed = client.post("/api/v1/syncs/", json={}, headers={CSRF_HEADER: token})
    assert allowed.status_code != 403

    # Forged (unsigned) pair with cookie == header is rejected. Use a
    # fresh client so the jar holds exactly the forged cookie.
    forged_client = TestClient(main.app, raise_server_exceptions=False)
    forged_client.cookies.set(CSRF_COOKIE, "forged-token")
    forged = forged_client.post("/api/v1/syncs/", json={}, headers={CSRF_HEADER: "forged-token"})
    assert forged.status_code == 403
    # The 403 re-issues a valid signed token so the SPA can recover.
    fresh = forged.cookies.get(CSRF_COOKIE)
    assert fresh and verify_csrf_token(fresh, LOCAL_BINDING)


async def test_csrf_403_is_audited(signed_env, monkeypatch):
    audit = AsyncMock()
    monkeypatch.setattr(main, "log_security_event", audit)

    async def call_next(req):  # pragma: no cover - must not be reached
        raise AssertionError("handler reached")

    request = CsrfRequest("POST", "/api/v1/syncs/", cookies={}, headers={})
    request.app = SimpleNamespace(state=SimpleNamespace(configured=True))
    request.state = SimpleNamespace(user=None)
    request.method = "POST"
    request.client = None

    response = await main.session_middleware(request, call_next)
    assert response.status_code == 403
    assert audit.await_count == 1
    assert audit.await_args.args[0] == "security.csrf_rejected"
    assert audit.await_args.kwargs["actor_user_id"] is None


# ── Plex PIN binding HMAC ─────────────────────────────────────────────────


async def test_pin_binding_is_hmac_not_bare_sha256(signed_env):
    import hashlib
    import hmac

    from app.services.crypto import get_pin_binding_key

    material = b"client-id:123:ABCD"
    digest = auth_router._pin_binding_digest("client-id", 123, "ABCD")
    assert digest == hmac.new(get_pin_binding_key(), material, hashlib.sha256).hexdigest()
    assert digest != hashlib.sha256(material).hexdigest()


async def test_pin_binding_fails_closed_without_secret(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "")
    with pytest.raises(RuntimeError):
        auth_router._pin_binding_digest("client-id", 123, "ABCD")


async def test_multifernet_fails_closed_without_secret(monkeypatch):
    """Token encryption must not derive a Fernet key from an empty secret."""
    from app.services import crypto

    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(crypto, "_MULTIFERNET", None)
    with pytest.raises(RuntimeError, match="SECRET_KEY is not set"):
        crypto.encrypt_token("some-token")


# ── WebSocket origin / lifecycle ──────────────────────────────────────────


class _FakeLoopClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now


class FakeWebSocket:
    def __init__(
        self,
        cookies=None,
        headers=None,
        url=None,
        wait=False,
        clock=None,
        frame_step=0.0,
    ):
        self.cookies = cookies or {}
        self.headers = headers or {}
        self.url = url
        self._wait = wait
        self._clock = clock
        self._frame_step = frame_step
        self.frames_received = 0
        self.accepted = False
        self.closed_code = None
        self.closed_reason = None
        self.sent: list[str] = []

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000, reason=""):
        self.closed_code = code
        self.closed_reason = reason

    async def receive_text(self):
        if self._clock is not None:
            self._clock.now += self._frame_step
            self.frames_received += 1
            return "ping"
        if self._wait:
            await asyncio.Event().wait()
            return ""
        raise RuntimeError("client went away")

    async def send_text(self, text):
        self.sent.append(text)


def test_ws_origin_allowed_cases(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "app_url", "https://app.example.com")
    good = FakeWebSocket(headers={"origin": "https://app.example.com"})
    assert ws_api._origin_allowed(good) is True
    same_origin = FakeWebSocket(
        headers={"origin": "http://localhost:8000"},
        url="http://localhost:8000/api/v1/ws/syncs",
    )
    assert ws_api._origin_allowed(same_origin) is True
    evil = FakeWebSocket(headers={"origin": "https://evil.example.com"})
    assert ws_api._origin_allowed(evil) is False
    missing = FakeWebSocket()
    assert ws_api._origin_allowed(missing) is True  # non-browser client
    monkeypatch.setattr(settings, "require_auth", False)
    assert ws_api._origin_allowed(evil) is True  # scoped to auth-on


async def test_ws_bad_origin_rejected_before_auth(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "app_url", "https://app.example.com")
    verify = AsyncMock(return_value={"plex_user_id": "user-1"})
    monkeypatch.setattr(ws_api, "verify_session", verify)
    audit = AsyncMock()
    monkeypatch.setattr(ws_api, "log_security_event", audit)

    ws = FakeWebSocket(headers={"origin": "https://evil.example.com"})
    await ws_api.websocket_syncs(ws)

    assert ws.closed_code == ws_api.WS_CLOSE_BAD_ORIGIN
    verify.assert_not_awaited()
    assert audit.await_count == 1
    assert audit.await_args.args[0] == "security.websocket_rejected"


def _install_fake_ws_clock(monkeypatch):
    import asyncio as real_asyncio

    clock = _FakeLoopClock()

    class _Loop:
        def time(self):
            return clock.time()

    class _AsyncioProxy:
        CancelledError = real_asyncio.CancelledError
        Task = real_asyncio.Task

        @staticmethod
        def get_running_loop():
            return _Loop()

        @staticmethod
        async def wait_for(awaitable, timeout):
            try:
                return await real_asyncio.wait_for(awaitable, timeout)
            except TimeoutError:
                clock.now += float(timeout)
                raise

        @staticmethod
        def create_task(coro, **kwargs):
            return real_asyncio.create_task(coro, **kwargs)

    monkeypatch.setattr(ws_api, "asyncio", _AsyncioProxy)
    return clock


async def test_ws_revalidation_closes_socket_on_session_loss(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(ws_api, "WS_REVALIDATION_INTERVAL_SECONDS", 0.02)
    user = {"plex_user_id": "user-1", "username": "alice"}
    monkeypatch.setattr(ws_api, "verify_session", AsyncMock(side_effect=[user, None]))
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = FakeWebSocket(cookies={"ampy3_session": "x.y"}, wait=True)
    await ws_api.websocket_syncs(ws)

    assert ws.closed_code == ws_api.WS_CLOSE_UNAUTHORIZED


async def test_ws_revalidation_not_starved_by_frequent_frames(monkeypatch):
    """Protects: inbound frames faster than the revalidation interval must not
    defer revalidation (the old timeout-only loop never fired). A fake loop
    clock advances on each frame instead of sleeping on wall time.

    Each frame advances the clock by 0.03s against a 0.05s interval: the first
    frame is not yet due, the second is, so revalidation runs without any
    receive timing out.
    """
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(ws_api, "WS_REVALIDATION_INTERVAL_SECONDS", 0.05)
    clock = _install_fake_ws_clock(monkeypatch)
    user = {"plex_user_id": "user-1", "username": "alice"}
    verify = AsyncMock(side_effect=[user, None])
    monkeypatch.setattr(ws_api, "verify_session", verify)
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = FakeWebSocket(cookies={"ampy3_session": "x.y"}, clock=clock, frame_step=0.03)
    await asyncio.wait_for(ws_api.websocket_syncs(ws), timeout=5)

    assert ws.closed_code == ws_api.WS_CLOSE_UNAUTHORIZED
    # Initial auth + exactly the due revalidation (no per-frame DB hits).
    assert verify.await_count == 2
    assert ws.frames_received == 2


def test_ws_revalidation_closes_real_transport_socket(monkeypatch):
    """Protects: session loss closes a real TestClient WebSocket transport with
    the unauthorized code; a fake loop clock advances on receive instead of
    polling send/sleep/deadline loops."""
    from starlette.websockets import WebSocket, WebSocketDisconnect

    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(ws_api, "WS_REVALIDATION_INTERVAL_SECONDS", 1.0)
    clock = _install_fake_ws_clock(monkeypatch)
    original_receive = WebSocket.receive_text

    async def receive_and_advance(self):
        message = await original_receive(self)
        clock.now += ws_api.WS_REVALIDATION_INTERVAL_SECONDS
        return message

    monkeypatch.setattr(WebSocket, "receive_text", receive_and_advance)

    user = {"plex_user_id": "user-1", "username": "alice"}
    verify = AsyncMock(side_effect=[user, None])
    monkeypatch.setattr(ws_api, "verify_session", verify)

    client = TestClient(main.app, raise_server_exceptions=False)
    client.cookies.set("ampy3_session", "x.y")
    disconnect_code = None
    with client.websocket_connect("/api/v1/ws/syncs") as websocket:
        try:
            websocket.send_text("ping")
            websocket.receive_text()
        except WebSocketDisconnect as exc:
            disconnect_code = exc.code

    assert disconnect_code == ws_api.WS_CLOSE_UNAUTHORIZED
    assert verify.await_count == 2


async def test_ws_lifetime_cap_closes_expired_socket(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(ws_api, "WS_MAX_CONNECTION_SECONDS", 0.02)
    monkeypatch.setattr(
        ws_api,
        "verify_session",
        AsyncMock(return_value={"plex_user_id": "user-1"}),
    )
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = FakeWebSocket(cookies={"ampy3_session": "x.y"}, wait=True)
    await ws_api.websocket_syncs(ws)

    assert ws.closed_code == ws_api.WS_CLOSE_SESSION_EXPIRED


async def test_close_user_connections_only_closes_that_user():
    manager = WebSocketConnectionManager()
    ws1, ws2 = FakeWebSocket(), FakeWebSocket()
    await manager.connect(ws1, "syncs", user_id="user-1")
    await manager.connect(ws2, "syncs", user_id="user-2")

    await manager.close_user_connections("user-1", code=4001, reason="Logged out")

    assert ws1.closed_code == 4001
    assert ws2.closed_code is None
    assert manager.get_connection_count("syncs") == 1


async def test_logout_closes_user_sockets_and_rotates_csrf(signed_env, monkeypatch):
    fake_manager = SimpleNamespace(close_user_connections=AsyncMock())
    monkeypatch.setattr(auth_router, "get_websocket_manager", lambda: fake_manager)
    monkeypatch.setattr(auth_router, "destroy_session", AsyncMock())
    monkeypatch.setattr(auth_router, "log_event", AsyncMock())
    monkeypatch.setattr(settings, "require_auth", True)

    request = make_http_request(method="POST", path="/api/auth/plex/logout")
    response = await auth_router.auth_logout(
        request,
        user=CurrentUser(plex_user_id="user-1", username="alice", session_id="sess-1"),
    )

    fake_manager.close_user_connections.assert_awaited_once()
    assert fake_manager.close_user_connections.await_args.args[0] == "user-1"
    set_cookie = "; ".join(
        value.decode() for key, value in response.headers.raw if key.lower() == b"set-cookie"
    )
    assert f"{CSRF_COOKIE}=" in set_cookie
    # Rotated off the destroyed session onto the anonymous binding.
    token = set_cookie.split(f"{CSRF_COOKIE}=", 1)[1].split(";", 1)[0]
    assert verify_csrf_token(token, "anonymous")
    assert not verify_csrf_token(token, "sess-1")


# ── Secret rotation wiring ────────────────────────────────────────────────


async def test_rotate_secret_key_closes_sockets_and_sets_fresh_csrf(signed_env, monkeypatch):
    new_key = "n" * 32

    class _StubService:
        async def rotate_secret_key(self, _new, *, session=None):
            return True, "rotated", new_key

    monkeypatch.setattr(settings_api, "get_settings_service", lambda: _StubService())
    monkeypatch.setattr(settings_api, "log_event", AsyncMock())
    fake_manager = SimpleNamespace(close_all=AsyncMock())
    monkeypatch.setattr(settings_api, "get_websocket_manager", lambda: fake_manager)
    # The service switches the working key at commit; simulate that here.
    monkeypatch.setattr(settings, "secret_key", new_key)

    request = make_http_request(method="POST", path="/api/v1/settings/rotate-secret-key")
    response = await settings_api.rotate_secret_key(
        settings_api.SecretKeyRotateRequest(new_secret_key=new_key),
        request,
        db=object(),
        _user=CurrentUser(plex_user_id="user-1"),
    )

    assert response.headers["Cache-Control"] == "no-store"
    fake_manager.close_all.assert_awaited_once()
    body = response.body.decode()
    assert new_key in body  # auto-generated-style reply carries the new key
    assert f"{CSRF_COOKIE}=" in response.headers["set-cookie"]
    token = response.headers["set-cookie"].split(f"{CSRF_COOKIE}=", 1)[1].split(";", 1)[0]
    assert verify_csrf_token(token, LOCAL_BINDING)


# ── Settings validation / app_url ─────────────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-url",
        "ftp://example.com",
        "https://user:pass@example.com",
        "https://example.com?x=1",
        "https://example.com#frag",
        "https:///no-host",
        "",
    ],
)
def test_settings_update_app_url_validation(bad):
    with pytest.raises(ValidationError):
        from app.schemas.settings import SettingsUpdate

        SettingsUpdate(app_url=bad)


def test_settings_update_app_url_origin_normalized():
    from app.schemas.settings import SettingsUpdate

    assert SettingsUpdate(app_url="https://Example.COM:8443/app/").app_url == (
        "https://example.com:8443"
    )


class _FakeResult:
    def __init__(self, scalar=None, rows=None):
        self._scalar = scalar
        self._rows = rows or []

    def scalars(self):
        outer = self

        class _Scalars:
            def all(self):
                return outer._rows

        return _Scalars()

    def scalar_one_or_none(self):
        return self._scalar


class _FakeConfigSession:
    def __init__(self, results):
        self._results = list(results)
        self.added: list = []
        self.executed: list = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        self.executed.append(statement)
        return self._results.pop(0)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass


async def test_update_settings_invalid_app_url_fails_before_commit(monkeypatch):
    from app.core.errors import BadRequestError
    from app.services import settings_service as svc_module

    fake = _FakeConfigSession([])
    monkeypatch.setattr("app.db.AsyncSessionLocal", lambda: fake)

    with pytest.raises(BadRequestError):
        await SettingsService().update_settings({"app_url": "not-a-url"})

    assert fake.executed == []  # validation ran before any DB work
    assert fake.committed is False
    assert fake.added == []


async def test_update_settings_normalizes_app_url_before_commit(monkeypatch):
    from app.services import settings_service as svc_module

    rows = [
        SimpleNamespace(key="app_url", value="https://example.com:8443"),
        SimpleNamespace(key="secret_key", value="k" * 32),
    ]
    fake = _FakeConfigSession([_FakeResult(scalar=None), _FakeResult(rows=rows)])
    monkeypatch.setattr("app.db.AsyncSessionLocal", lambda: fake)
    monkeypatch.setattr(svc_module, "_align_local_stub", AsyncMock())
    monkeypatch.setattr(settings, "app_url", "http://localhost:8000")
    # load_overrides applies the fake secret row to the live settings;
    # register the current value so monkeypatch restores it afterwards.
    monkeypatch.setattr(settings, "secret_key", settings.secret_key)

    result = await SettingsService().update_settings(
        {"app_url": "https://example.com:8443/some/path/"}
    )

    assert result.values["app_url"] == "https://example.com:8443"
    assert fake.committed is True


# ── Schema bounds ─────────────────────────────────────────────────────────


def test_settings_update_bounds():
    from app.schemas.settings import SettingsUpdate

    with pytest.raises(ValidationError):
        SettingsUpdate(plex_token="x" * 4097)
    with pytest.raises(ValidationError):
        SettingsUpdate(trusted_proxies=["10.0.0.0/8"] * 101)
    with pytest.raises(ValidationError):
        SettingsUpdate(trusted_proxies=["x" * 129])
    with pytest.raises(ValidationError):
        SettingsUpdate(ytmusic_auth="x" * (1024 * 1024 + 1))


def test_setup_and_rotate_request_bounds():
    with pytest.raises(ValidationError):
        settings_api.SetupRequest(secret_key="s" * 513, require_auth=False)
    with pytest.raises(ValidationError):
        settings_api.SecretKeyRotateRequest(new_secret_key="s" * 513)


def test_source_and_target_test_bounds():
    with pytest.raises(ValidationError):
        SourceTestRequest(source_id="x" * 51)
    with pytest.raises(ValidationError):
        SourceTestRequest(source_id="youtube_music", auth="x" * (1024 * 1024 + 1))
    with pytest.raises(ValidationError):
        TargetTestRequest(target_id="Plex", config={f"k{i}": "v" for i in range(51)})
    with pytest.raises(ValidationError):
        TargetTestRequest(target_id="Plex", config={"k": "x" * 4097})
    with pytest.raises(ValidationError):
        TargetTestRequest(target_id="Plex", config={"k" * 129: "v"})


def test_match_rule_bounds():
    with pytest.raises(ValidationError):
        MatchRuleCreate(name="n" * 101, yaml_content="name: x")
    with pytest.raises(ValidationError):
        MatchRuleCreate(name="ok", yaml_content="x" * 100_001)
    with pytest.raises(ValidationError):
        TestRequest(track=TrackTestInput(), rule_ids=list(range(1001)))
    with pytest.raises(ValidationError):
        ReorderInput(id=0)
    with pytest.raises(ValidationError):
        MatchTrackInput(title="t" * 256)


def test_reorder_route_body_bound():
    import inspect

    from app.api.match_rules import reorder_rules

    param = inspect.signature(reorder_rules).parameters["body"]
    metadata = param.annotation.__metadata__  # Annotated[..., Body(...)]
    constraints = getattr(metadata[0], "metadata", [])
    assert any(getattr(c, "max_length", None) == 1000 for c in constraints)


# ── Rate limiting ─────────────────────────────────────────────────────────


class _FakeValkey:
    def __init__(self, count=1, fail=False):
        self._count = count
        self._fail = fail

    async def eval(self, script, numkeys, *args):
        if self._fail:
            raise RuntimeError("valkey down")
        return self._count


async def test_rate_limit_raises_429_when_exceeded(monkeypatch):
    from app.core.errors import RateLimitedError

    monkeypatch.setattr(
        rate_limit_module.ValkeyService,
        "get_instance",
        classmethod(lambda cls: _FakeValkey(count=11)),
    )
    with pytest.raises(RateLimitedError) as exc:
        await rate_limit_module.check_rate_limit(
            "k", window_seconds=60, max_attempts=10, fail_closed=True
        )
    assert exc.value.status_code == 429


async def test_rate_limit_fail_closed_on_outage(monkeypatch):
    from app.core.errors import ServiceUnavailableError

    monkeypatch.setattr(
        rate_limit_module.ValkeyService,
        "get_instance",
        classmethod(lambda cls: _FakeValkey(fail=True)),
    )
    with pytest.raises(ServiceUnavailableError) as exc:
        await rate_limit_module.check_rate_limit(
            "k", window_seconds=60, max_attempts=10, fail_closed=True
        )
    assert exc.value.status_code == 503
    # Fail-open variant returns quietly.
    await rate_limit_module.check_rate_limit(
        "k", window_seconds=60, max_attempts=10, fail_closed=False
    )


async def test_setup_rate_limit_blocks_before_token_check(monkeypatch):
    class _StubService:
        async def is_configured(self, *, session=None):
            return False

    from app.core.errors import RateLimitedError

    monkeypatch.setattr(settings_api, "get_settings_service", lambda: _StubService())
    limiter = AsyncMock(side_effect=RateLimitedError("slow down"))
    monkeypatch.setattr(settings_api, "check_rate_limit", limiter)
    monkeypatch.setattr(settings_api, "log_event", AsyncMock())

    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=False)
    request = SimpleNamespace(
        headers={},
        client=SimpleNamespace(host="203.0.113.9"),
        app=SimpleNamespace(state=SimpleNamespace(configured=False)),
    )
    with pytest.raises(RateLimitedError) as exc:
        await settings_api.setup_initial_config(body, request, db=object())
    assert exc.value.status_code == 429
    settings_api.log_event.assert_not_awaited()


async def test_target_test_rate_limited_and_generic_error(monkeypatch):
    monkeypatch.setattr(targets_api, "check_rate_limit", AsyncMock())
    upstream_detail = "connect http://internal-plex:32400 failed: secret-token"
    monkeypatch.setattr(
        targets_api,
        "test_target_connection",
        AsyncMock(return_value=(False, upstream_detail)),
    )
    result = await targets_api.test_target(
        TargetTestRequest(target_id="Plex", config={}),
        _user=CurrentUser(plex_user_id="user-1"),
    )
    assert result.ok is False
    assert result.error == targets_api.TARGET_TEST_GENERIC_ERROR
    assert "internal-plex" not in (result.error or "")
    assert "secret-token" not in (result.error or "")


# ── Audit sampling + NULL-actor restriction ───────────────────────────────


async def test_security_audit_is_sampled(monkeypatch):
    audit_service._security_audit_state.clear()
    fake_log = AsyncMock()
    monkeypatch.setattr(audit_service, "log_event", fake_log)
    try:
        for _ in range(15):
            await audit_service.log_security_event(
                "security.csrf_rejected", "x", actor_user_id=None
            )
    finally:
        audit_service._security_audit_state.clear()
    assert fake_log.await_count == audit_service.SECURITY_AUDIT_MAX_PER_WINDOW


async def test_list_logs_null_actor_restricted_to_system_types(monkeypatch):
    captured: list[str] = []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, stmt):
            captured.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))

            class _Result:
                def scalar_one(self):
                    return 0

                def scalars(self):
                    class _Scalars:
                        def all(self):
                            return []

                    return _Scalars()

            return _Result()

    monkeypatch.setattr(audit_service, "AsyncSessionLocal", lambda: _Session())
    await audit_service.list_logs(actor_user_id="u1", limit=10, offset=0)
    assert len(captured) == 2
    for sql in captured:
        assert "actor_user_id IS NULL" in sql
        assert "settings.setup_completed" in sql
        # Legacy unattributed user actions are no longer blanket-visible:
        # the NULL branch is constrained by the system event-type list.
        assert "event_type IN" in sql
