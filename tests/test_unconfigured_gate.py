"""Task 3: unconfigured-state gate, setup bootstrap token, local-session lifecycle."""

import logging
from contextlib import contextmanager, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.responses import Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Delete
from sqlalchemy.exc import IntegrityError

from src import main
from src.app import db as db_module
from src.app.api import settings as settings_api
from src.app.api.websocket import _authenticate
from src.app.auth import router as auth_router
from src.app.auth.csrf import CSRF_COOKIE, CSRF_HEADER, csrf_token_matches
from src.app.auth.dependencies import get_current_user
from src.app.auth.tokens import _sign, verify_session_id
from src.app.core import startup
from src.app.core.errors import BadRequestError, UnauthorizedError
from src.app.services import crypto as crypto_mod
from src.app.services import settings_service as svc_module
from src.app.services.settings_service import SettingsService
from src.app.settings import Settings, settings


@pytest.fixture(autouse=True)
def _reset_token_state(monkeypatch):
    startup.reset_setup_token_state()
    # Task 11: middleware rejections write sampled audit rows; keep the
    # gate tests hermetic (no DB connection attempts).
    monkeypatch.setattr(main, "log_security_event", AsyncMock())
    yield
    startup.reset_setup_token_state()


def _request(method="GET", path="/api/v1/settings/", cookies=None, headers=None, configured=None):
    state = SimpleNamespace()
    if configured is not None:
        state.configured = configured
    return SimpleNamespace(
        method=method,
        url=SimpleNamespace(path=path),
        cookies=cookies or {},
        headers=headers or {},
        client=None,
        state=state,
        app=SimpleNamespace(state=state),
    )


async def _call_next(request):
    return Response(status_code=200)


@contextmanager
def _app_configured(value):
    """Set ``main.app.state.configured`` with tolerant save/restore.

    Deliberately not monkeypatch: under CI's locked Starlette the attribute
    can vanish before monkeypatch's undo runs (its ``delattr`` then raises
    KeyError at teardown). Restoring manually -- and swallowing a missing
    attribute -- keeps the test hermetic in both environments.
    """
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


# ── Unconfigured-state route matrix ──────────────────────────────────────


async def test_unconfigured_denies_api_even_when_auth_off(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "")
    request = _request(configured=False)

    async def call_next(req):
        pytest.fail("unconfigured request reached the handler")

    response = await main.session_middleware(request, call_next)
    assert response.status_code == 401
    assert response.status_code != 200
    # CSRF cookie issuance (needed by the wizard) still happens.
    assert CSRF_COOKIE in response.headers.get("set-cookie", "")


async def test_unconfigured_allows_only_setup_post_health_and_static(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "")

    setup_req = _request(method="POST", path="/api/v1/settings/setup", configured=False)
    assert (await main.session_middleware(setup_req, _call_next)).status_code == 200

    health_req = _request(path="/health", configured=False)
    assert (await main.session_middleware(health_req, _call_next)).status_code == 200

    static_req = _request(path="/setup", configured=False)
    assert (await main.session_middleware(static_req, _call_next)).status_code == 200

    login_req = _request(path="/api/auth/plex/login", configured=False)
    assert (await main.session_middleware(login_req, _call_next)).status_code == 401


async def test_unconfigured_mutation_denied_after_csrf_passes(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "")
    cookies = {CSRF_COOKIE: "tok123"}
    headers = {CSRF_HEADER: "tok123"}
    request = _request(
        method="POST", path="/api/v1/syncs/", cookies=cookies, headers=headers, configured=False
    )

    async def call_next(req):
        pytest.fail("unconfigured mutation reached the handler")

    response = await main.session_middleware(request, call_next)
    assert response.status_code == 401


async def test_explicit_unconfigured_state_overrides_env_secret(monkeypatch):
    """Regression: app.state.configured=False is authoritative over a working
    SECRET_KEY from the environment (no secret_key config row => no setup,
    even though the env key lets the process boot)."""
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    request = _request(configured=False)

    async def call_next(req):
        pytest.fail("explicitly unconfigured request reached the handler")

    response = await main.session_middleware(request, call_next)
    assert response.status_code == 401


async def test_configured_auth_off_passes_the_gate(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    request = _request(configured=True)
    assert (await main.session_middleware(request, _call_next)).status_code == 200


async def test_absent_state_falls_back_to_working_secret(monkeypatch):
    """Pre-lifespan only: with no recorded state, the working secret decides."""
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    request = _request(configured=None)  # no configured attribute recorded
    assert (await main.session_middleware(request, _call_next)).status_code == 200

    monkeypatch.setattr(settings, "secret_key", "")
    assert (await main.session_middleware(request, _call_next)).status_code == 401


def test_fresh_boot_testclient_matrix(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "")
    client = TestClient(main.app, raise_server_exceptions=False)

    with _app_configured(False):
        health = client.get("/health")
        assert health.status_code == 200
        assert CSRF_COOKIE in health.cookies

        denied = client.get("/api/v1/settings/")
        assert denied.status_code == 401
        assert denied.json()["detail"] == "not configured"

        # The public setup-status probe answers while unconfigured (it is what
        # lets the SPA redirect a fresh install to /setup instead of /login),
        # even though the settings GET above stays denied.
        probe = client.get("/api/v1/settings/setup-status")
        assert probe.status_code == 200
        assert probe.json() == {"secret_key_set": False}


def test_setup_status_probe_reports_both_states_without_a_session(monkeypatch):
    """Probe answers pre-auth in every state; configured+auth-on included."""
    monkeypatch.setattr(settings, "secret_key", "")
    client = TestClient(main.app, raise_server_exceptions=False)

    # Unconfigured with auth required by the environment: probe still 200.
    monkeypatch.setattr(settings, "require_auth", True)
    with _app_configured(False):
        probe = client.get("/api/v1/settings/setup-status")
        assert probe.status_code == 200
        assert probe.json() == {"secret_key_set": False}
        assert client.get("/api/v1/settings/").status_code == 401

    # Configured with auth on and no session: probe is public (PUBLIC_PATHS)
    # while the settings GET stays 401.
    with _app_configured(True):
        probe = client.get("/api/v1/settings/setup-status")
        assert probe.status_code == 200
        assert probe.json() == {"secret_key_set": True}
        assert client.get("/api/v1/settings/").status_code == 401


async def test_unconfigured_allows_setup_status_probe_get(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "")
    probe_req = _request(method="GET", path="/api/v1/settings/setup-status", configured=False)
    assert (await main.session_middleware(probe_req, _call_next)).status_code == 200

    # The probe is GET-only: other methods stay denied while unconfigured.
    post_req = _request(
        method="POST",
        path="/api/v1/settings/setup-status",
        cookies={CSRF_COOKIE: "tok123"},
        headers={CSRF_HEADER: "tok123"},
        configured=False,
    )
    assert (await main.session_middleware(post_req, _call_next)).status_code == 401


# ── Configured detection by row existence ────────────────────────────────


def test_configured_detection_is_row_existence_prefix_agnostic():
    assert startup.overrides_indicate_configured({"secret_key": "wrapped-opaque-value"}) is True
    assert startup.overrides_indicate_configured({"secret_key": ""}) is True  # row exists
    assert startup.overrides_indicate_configured({"require_auth": "false"}) is False
    assert startup.overrides_indicate_configured({}) is False


# ── Setup bootstrap token ────────────────────────────────────────────────


def test_generated_setup_token_roundtrip_and_non_ascii_safe():
    token = startup.get_or_create_setup_token()
    assert token and len(token) >= 32
    assert startup.get_or_create_setup_token() == token  # stable within the process
    assert startup.verify_setup_token(token) is True
    assert startup.verify_setup_token("wrong-token-value") is False
    assert startup.verify_setup_token(None) is False
    assert startup.verify_setup_token("tökén-☃") is False  # no TypeError / 500


def test_env_setup_token_has_no_effect(monkeypatch):
    """The former env override is gone: setting the env var does nothing.

    A fresh Settings ignores it (no such field), and only the minted
    per-boot token verifies — the env value is just a wrong token.
    """
    monkeypatch.setenv("AMPY3_SETUP_TOKEN", "env-stable-token")
    fresh = Settings(_env_file=None, database_username="t", database_password="t")
    assert "ampy3_setup_token" not in Settings.model_fields
    assert not hasattr(fresh, "ampy3_setup_token")

    token = startup.get_or_create_setup_token()
    assert token and token != "env-stable-token"
    assert startup.verify_setup_token("env-stable-token") is False
    assert startup.verify_setup_token(token) is True


def test_setup_token_invalidated_once_configured():
    token = startup.get_or_create_setup_token()
    startup.invalidate_setup_token()
    assert startup.verify_setup_token(token) is False
    assert startup.get_or_create_setup_token() is None


def test_setup_token_budget_exhaustion_invalidates_token():
    assert startup.SETUP_TOKEN_MAX_FAILURES == 10
    token = startup.get_or_create_setup_token()
    # One failure short of the budget: the token is still live.
    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES - 1):
        assert startup.verify_setup_token("wrong-token-value") is False
    assert startup.get_or_create_setup_token() == token
    # The budget-th failure burns the token for this process.
    assert startup.verify_setup_token("wrong-token-value") is False
    assert startup.get_or_create_setup_token() is None
    assert startup.verify_setup_token(token) is False


def test_correct_setup_token_still_verifies_under_budget_and_resets_count():
    token = startup.get_or_create_setup_token()
    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES - 1):
        assert startup.verify_setup_token("wrong-token-value") is False
    # Correct token verifies before budget exhaustion...
    assert startup.verify_setup_token(token) is True
    # ...and resets the counter: another budget-minus-one failures are safe.
    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES - 1):
        assert startup.verify_setup_token("wrong-token-value") is False
    assert startup.get_or_create_setup_token() == token
    assert startup.verify_setup_token(token) is True


def test_setup_token_counter_resets_on_new_mint_via_test_helper():
    token = startup.get_or_create_setup_token()
    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES - 1):
        assert startup.verify_setup_token("wrong-token-value") is False
    # The test helper simulates a restart: a fresh mint, a fresh budget.
    startup.reset_setup_token_state()
    new_token = startup.get_or_create_setup_token()
    assert new_token and new_token != token
    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES - 1):
        assert startup.verify_setup_token("wrong-token-value") is False
    assert startup.get_or_create_setup_token() == new_token
    assert startup.verify_setup_token(new_token) is True
    # The pre-restart token no longer verifies against the new mint.
    assert startup.verify_setup_token(token) is False


def test_setup_token_can_be_recovered_after_exhaustion_only_via_reset():
    token = startup.get_or_create_setup_token()
    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES):
        assert startup.verify_setup_token("wrong-token-value") is False
    assert startup.get_or_create_setup_token() is None
    # Restart semantics (the only in-process recovery): new token, new budget.
    startup.reset_setup_token_state()
    new_token = startup.get_or_create_setup_token()
    assert new_token and new_token != token
    assert startup.verify_setup_token(new_token) is True


def test_failed_setup_token_attempts_logged_with_counts_only(caplog):
    token = startup.get_or_create_setup_token()
    candidate = "wrong-candidate-DO-NOT-LOG"
    with caplog.at_level(logging.WARNING, logger="src.app.core.startup"):
        for _ in range(startup.SETUP_TOKEN_MAX_FAILURES - 1):
            assert startup.verify_setup_token(candidate) is False
        assert startup.verify_setup_token(candidate) is False  # budget-th failure

    # Only the attempt/budget lines are under assertion here; the mint line
    # (captured before the context) legitimately carries the token value.
    attempt_logs = [
        record.getMessage()
        for record in caplog.records
        if "attempt failed" in record.getMessage() or "invalidated after" in record.getMessage()
    ]
    # One warning per failed attempt, counts only.
    failed = [m for m in attempt_logs if "attempt failed" in m]
    assert failed == [
        f"setup token attempt failed ({n}/{startup.SETUP_TOKEN_MAX_FAILURES})"
        for n in range(1, startup.SETUP_TOKEN_MAX_FAILURES + 1)
    ]
    # Budget exhaustion is logged with restart recovery guidance.
    assert any(
        "invalidated after 10 failed attempts" in m and "restart Ampy3" in m for m in attempt_logs
    )
    # Neither the presented candidate nor the real token appears in any
    # attempt/budget log line.
    for message in attempt_logs:
        assert candidate not in message
        assert token not in message


class _FakeResult:
    def __init__(self, scalar=None, rows=None):
        self._scalar = scalar
        self._rows = rows or []

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._scalar


class _FakeConfigSession:
    """Queue-driven async session for the settings service/endpoint."""

    def __init__(self, results):
        self._results = list(results)
        self.added = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        return self._results.pop(0)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass


class _FakeValkey:
    async def set(self, *args, **kwargs):
        return None

    async def publish(self, *args, **kwargs):
        return None


def _endpoint_request(headers=None):
    return SimpleNamespace(
        headers=headers or {},
        app=SimpleNamespace(state=SimpleNamespace(configured=False)),
    )


def _patch_setup_service(monkeypatch, fake_session):
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake_session)
    monkeypatch.setattr(svc_module, "_align_local_stub", AsyncMock())
    monkeypatch.setattr("src.app.services.get_valkey_client", lambda: _FakeValkey())
    # Task 11: the setup endpoint rate-limits token attempts via Valkey
    # and audits completion; keep the gate tests hermetic.
    monkeypatch.setattr(settings_api, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(settings_api, "log_event", AsyncMock())
    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(settings, "require_auth", False)


async def test_setup_without_token_rejected(monkeypatch):
    fake = _FakeConfigSession([_FakeResult(scalar=None)])
    _patch_setup_service(monkeypatch, fake)
    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=False)

    with pytest.raises(HTTPException) as exc:
        await settings_api.setup_initial_config(body, _endpoint_request(), db=fake)

    assert exc.value.status_code == 401
    assert fake.added == []
    assert settings.secret_key == ""


async def test_setup_with_wrong_token_rejected(monkeypatch):
    fake = _FakeConfigSession([_FakeResult(scalar=None)])
    _patch_setup_service(monkeypatch, fake)
    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=False)

    with pytest.raises(HTTPException) as exc:
        await settings_api.setup_initial_config(
            body, _endpoint_request({"x-setup-token": "not-the-token"}), db=fake
        )

    assert exc.value.status_code == 401
    assert fake.added == []


async def test_setup_endpoint_budget_exhaustion_rejects_even_correct_token(monkeypatch):
    token = startup.get_or_create_setup_token()
    # One is_configured result per attempt: budget-many wrong tokens, then
    # one final attempt presenting the correct (now burned) token.
    attempts = startup.SETUP_TOKEN_MAX_FAILURES + 1
    fake = _FakeConfigSession([_FakeResult(scalar=None)] * attempts)
    _patch_setup_service(monkeypatch, fake)
    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=False)

    for _ in range(startup.SETUP_TOKEN_MAX_FAILURES):
        with pytest.raises(HTTPException) as exc:
            await settings_api.setup_initial_config(
                body, _endpoint_request({"x-setup-token": "not-the-token"}), db=fake
            )
        assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as exc:
        await settings_api.setup_initial_config(
            body, _endpoint_request({"x-setup-token": token}), db=fake
        )
    assert exc.value.status_code == 401
    assert fake.added == []
    assert settings.secret_key == ""


async def test_setup_with_header_token_succeeds_once_and_burns_token(monkeypatch):
    token = startup.get_or_create_setup_token()
    # is_configured + service secret check + two row lookups
    fake = _FakeConfigSession([_FakeResult(scalar=None)] * 4)
    _patch_setup_service(monkeypatch, fake)
    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=True)
    request = _endpoint_request({"x-setup-token": token})

    result = await settings_api.setup_initial_config(body, request, db=fake)

    assert result.success is True
    assert settings.secret_key == "s" * 32
    assert request.app.state.configured is True
    assert startup.verify_setup_token(token) is False  # burned by completed setup
    # Task 11: setup completion writes an unattributed audit event.
    audit_calls = settings_api.log_event.await_args_list
    assert [c.args[0] if c.args else c.kwargs.get("event_type") for c in audit_calls] == [
        "settings.setup_completed"
    ]
    assert audit_calls[0].kwargs.get("actor_user_id") is None


async def test_setup_with_body_token_succeeds(monkeypatch):
    token = startup.get_or_create_setup_token()
    fake = _FakeConfigSession([_FakeResult(scalar=None)] * 4)
    _patch_setup_service(monkeypatch, fake)
    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=False, setup_token=token)

    result = await settings_api.setup_initial_config(body, _endpoint_request(), db=fake)

    assert result.success is True
    assert svc_module._align_local_stub.await_count == 1
    assert svc_module._align_local_stub.await_args.args[0] is False


async def test_subsequent_setup_is_409_even_with_token(monkeypatch):
    token = startup.get_or_create_setup_token()
    existing = SimpleNamespace(key="secret_key", value="k" * 32)
    fake = _FakeConfigSession([_FakeResult(scalar=existing)])
    _patch_setup_service(monkeypatch, fake)
    body = settings_api.SetupRequest(secret_key="s" * 32, require_auth=False, setup_token=token)

    with pytest.raises(HTTPException) as exc:
        await settings_api.setup_initial_config(body, _endpoint_request(), db=fake)

    assert exc.value.status_code == 409


# ── Local stub session lifecycle ─────────────────────────────────────────


class _StubResult:
    def __init__(self, row=None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class _StubSession:
    def __init__(self, row=None, fail_delete=False):
        self._row = row
        self.fail_delete = fail_delete
        self.added = []
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        self.executed.append(statement)
        if self.fail_delete and isinstance(statement, Delete):
            raise IntegrityError("DELETE", {}, Exception("fk violation"))
        return _StubResult(self._row)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


async def test_ensure_local_stub_creates_random_id(monkeypatch):
    session = _StubSession(row=None)
    monkeypatch.setattr(db_module, "AsyncSessionLocal", lambda: session)

    await db_module.ensure_local_stub_session()

    assert len(session.added) == 1
    row = session.added[0]
    assert row.id != "local"
    assert len(row.id) == 64
    assert row.plex_user_id == "local"


async def test_ensure_local_stub_rotates_legacy_predictable_id(monkeypatch):
    row = SimpleNamespace(id="local", plex_user_id="local")
    session = _StubSession(row=row)
    monkeypatch.setattr(db_module, "AsyncSessionLocal", lambda: session)

    await db_module.ensure_local_stub_session()

    assert row.id != "local"
    assert len(row.id) == 64
    assert session.added == []


async def test_revoke_local_stub_deletes_row(monkeypatch):
    row = SimpleNamespace(id="r" * 64, plex_user_id="local")
    session = _StubSession(row=row)
    monkeypatch.setattr(db_module, "AsyncSessionLocal", lambda: session)

    await db_module.revoke_local_stub_session()

    assert isinstance(session.executed[0], Delete)
    assert session.commits == 1


async def test_revoke_local_stub_rotates_id_when_fk_referenced(monkeypatch):
    row = SimpleNamespace(id="local", plex_user_id="local")
    session = _StubSession(row=row, fail_delete=True)
    monkeypatch.setattr(db_module, "AsyncSessionLocal", lambda: session)

    await db_module.revoke_local_stub_session()

    assert session.rollbacks == 1
    assert row.id != "local"  # old (forgeable) credential revoked
    assert len(row.id) == 64


async def test_update_settings_refuses_require_auth_without_usable_secret(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(settings, "require_auth", False)
    service = SettingsService()

    with pytest.raises(BadRequestError, match="usable secret key"):
        await service.update_settings({"require_auth": True})


async def test_update_settings_transition_to_auth_revokes_stub(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "require_auth", False)
    rows = [
        SimpleNamespace(key="require_auth", value="true"),
        SimpleNamespace(key="secret_key", value="k" * 32),
    ]
    fake = _FakeConfigSession([_FakeResult(scalar=None), _FakeResult(rows=rows)])
    monkeypatch.setattr(svc_module, "AsyncSessionLocal", lambda: fake)
    align = AsyncMock()
    monkeypatch.setattr(svc_module, "_align_local_stub", align)

    service = SettingsService()
    result = await service.update_settings({"require_auth": True})

    assert result.values["require_auth"] is True
    align.assert_awaited_once_with(True)


# ── Empty-secret signing / forged local ──────────────────────────────────


def test_empty_secret_signing_is_hard_error(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(crypto_mod, "_SESSION_KEY", None)

    with pytest.raises(RuntimeError, match="SECRET_KEY is not set"):
        crypto_mod.get_session_signing_key()


async def test_forged_local_cookie_rejected_with_empty_secret(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(crypto_mod, "_SESSION_KEY", None)
    # Cookie an attacker would forge knowing only that the secret is empty.
    forged_key = crypto_mod._derive_key(b"session-signing", "")
    forged = f"local.{_sign('local', forged_key)}"
    request = _request(
        cookies={"ampy3_session": forged},
        configured=True,  # past the gate, into auth
    )
    request.state = SimpleNamespace()

    async def call_next(req):
        pytest.fail("forged local session reached the handler")

    response = await main.session_middleware(request, call_next)
    assert response.status_code == 401


async def test_auth_off_stub_unavailable_while_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "")

    with pytest.raises(UnauthorizedError) as exc:
        get_current_user(SimpleNamespace(state=SimpleNamespace(user=None)))
    assert exc.value.status_code == 401

    assert await _authenticate(SimpleNamespace(cookies={})) is None

    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    stub = get_current_user(SimpleNamespace(state=SimpleNamespace(user=None)))
    assert stub.plex_user_id == "local"


async def test_stub_identity_honours_explicit_unconfigured_state(monkeypatch):
    """Regression: explicit app.state.configured=False beats an env secret
    for the HTTP dependency and the WebSocket stub identity alike."""
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    unconfigured_app = SimpleNamespace(state=SimpleNamespace(configured=False))

    with pytest.raises(UnauthorizedError) as exc:
        get_current_user(SimpleNamespace(app=unconfigured_app, state=SimpleNamespace(user=None)))
    assert exc.value.status_code == 401

    ws = SimpleNamespace(cookies={}, app=unconfigured_app)
    assert await _authenticate(ws) is None

    configured_app = SimpleNamespace(state=SimpleNamespace(configured=True))
    stub = get_current_user(SimpleNamespace(app=configured_app, state=SimpleNamespace(user=None)))
    assert stub.plex_user_id == "local"
    assert (await _authenticate(SimpleNamespace(cookies={}, app=configured_app))) is not None


# ── app_env normalization + cookie Secure ────────────────────────────────


def test_app_env_normalized_case_insensitively_and_restricted():
    base = {"_env_file": None, "database_username": "t", "database_password": "t"}
    assert Settings(app_env="Production", **base).app_env == "production"
    assert Settings(app_env="DEVELOPMENT", **base).app_env == "development"

    s = Settings(app_env="development", **base)
    s.app_env = "Production"
    assert s.app_env == "production"

    with pytest.raises(ValidationError):
        Settings(app_env="staging", **base)


def test_cookie_secure_with_require_auth_or_https_app_url(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "behind_proxy", False)
    monkeypatch.setattr(settings, "trusted_proxies", [])

    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "app_url", "http://localhost:8000")
    assert auth_router._cookie_secure(None) is True

    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "app_url", "https://app.example.com")
    assert auth_router._cookie_secure(None) is True

    monkeypatch.setattr(settings, "app_url", "http://localhost:8000")
    assert auth_router._cookie_secure(None) is False


# ── Non-ASCII compare safety ─────────────────────────────────────────────


class _CsrfRequest:
    def __init__(self, cookies, headers):
        self.method = "POST"
        self.url = SimpleNamespace(path="/api/v1/syncs/")
        self.cookies = cookies
        self.headers = headers


def test_non_ascii_csrf_and_session_values_do_not_raise(monkeypatch):
    # Unconfigured window (no signing key): legacy double-submit equality
    # is compared as encoded bytes, so non-ASCII values must not raise.
    monkeypatch.setattr(settings, "secret_key", "")
    assert csrf_token_matches(_CsrfRequest({CSRF_COOKIE: "café-☃"}, {CSRF_HEADER: "café-☃"}))
    assert not csrf_token_matches(_CsrfRequest({CSRF_COOKIE: "café"}, {CSRF_HEADER: "☃-thé"}))

    secret = b"s" * 32
    assert verify_session_id("abc.☃☃☃", secret) is None
    assert verify_session_id("☃.abc", secret) is None
    assert verify_session_id("no-dot-here", secret) is None
