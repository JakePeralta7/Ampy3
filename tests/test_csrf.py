"""Signed, session-bound CSRF: helpers and the gate in front of mutating routes."""

import pytest
from fastapi.testclient import TestClient

from src import main
from src.app.auth.csrf import (
    CSRF_COOKIE,
    CSRF_HEADER,
    LOCAL_BINDING,
    csrf_binding_id,
    csrf_token_matches,
    mint_csrf_token,
    new_csrf_token,
    requires_csrf,
    set_csrf_cookie,
    verify_csrf_token,
)
from src.app.settings import settings


class _Request:
    """Minimal Request stand-in for the pure helpers."""

    def __init__(self, method: str, path: str, cookies=None, headers=None, app=None):
        self.method = method
        self.url = type("URL", (), {"path": path})()
        self.cookies = cookies or {}
        self.headers = headers or {}
        self.app = app


@pytest.fixture
def signing_env(monkeypatch):
    """A configured signing secret, auth off (binding = local stub)."""
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "session_ttl_hours", 168)
    return settings


def test_mutating_api_requests_require_csrf():
    assert requires_csrf(_Request("POST", "/api/v1/syncs/"))
    assert requires_csrf(_Request("DELETE", "/api/v1/schedules/1"))


def test_safe_methods_and_non_api_paths_do_not():
    assert not requires_csrf(_Request("GET", "/api/v1/settings/"))
    assert not requires_csrf(_Request("HEAD", "/api/v1/settings/"))
    assert not requires_csrf(_Request("POST", "/health"))
    assert not requires_csrf(_Request("POST", "/"))


def test_login_and_setup_are_exempt():
    # These run before a token cookie can exist.
    assert not requires_csrf(_Request("POST", "/api/auth/plex/login"))
    assert not requires_csrf(_Request("POST", "/api/v1/settings/setup"))


def test_dead_pin_exemption_is_gone():
    # There is no /api/auth/plex/pin route (PIN creation is the exempt
    # GET /plex/login); a mutating call to that path now requires CSRF.
    assert requires_csrf(_Request("POST", "/api/auth/plex/pin"))


def test_signed_token_must_match_cookie_and_verify(signing_env):
    token = mint_csrf_token(LOCAL_BINDING)
    matching = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: token},
        headers={CSRF_HEADER: token},
    )
    mismatched = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: token},
        headers={CSRF_HEADER: mint_csrf_token(LOCAL_BINDING)},
    )
    unsigned = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: "plain-token"},
        headers={CSRF_HEADER: "plain-token"},
    )
    missing = _Request("POST", "/api/v1/syncs/", cookies={CSRF_COOKIE: token})

    assert csrf_token_matches(matching)
    assert not csrf_token_matches(mismatched)
    assert not csrf_token_matches(unsigned)  # equality alone no longer suffices
    assert not csrf_token_matches(missing)


def test_foreign_session_token_is_rejected(signing_env, monkeypatch):
    """A token minted for session A must not validate under session B."""
    monkeypatch.setattr(settings, "require_auth", True)
    foreign = mint_csrf_token("session-a")
    request = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: foreign, "ampy3_session": "session-b.sig"},
        headers={CSRF_HEADER: foreign},
    )
    assert csrf_binding_id(request) == "session-b"
    assert not csrf_token_matches(request)
    assert not verify_csrf_token(foreign, "session-b")
    assert verify_csrf_token(foreign, "session-a")


def test_expiry_is_embedded_and_signed(signing_env):
    token = mint_csrf_token(LOCAL_BINDING, now=1_000, max_age_seconds=60)
    assert token.split(".")[1] == "1060"
    assert verify_csrf_token(token, LOCAL_BINDING, now=1_030)
    # Valid through the expiry second, rejected one second later.
    assert verify_csrf_token(token, LOCAL_BINDING, now=1_060)
    assert not verify_csrf_token(token, LOCAL_BINDING, now=1_061)
    nonce, expiry, signature = token.split(".")
    extended = f"{nonce}.{int(expiry) + 1}.{signature}"
    assert not verify_csrf_token(extended, LOCAL_BINDING, now=1_030)


def test_non_ascii_and_oversized_tokens_are_rejected_without_raising(signing_env):
    token = mint_csrf_token(LOCAL_BINDING)
    assert not verify_csrf_token(token, "session-other")
    assert not verify_csrf_token("nonce.1.tökén", LOCAL_BINDING)
    assert not verify_csrf_token("x" * 300, LOCAL_BINDING)
    request = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: "tökén"},
        headers={CSRF_HEADER: "tökén"},
    )
    assert not csrf_token_matches(request)


def test_rotation_of_secret_invalidates_old_token(signing_env, monkeypatch):
    token = new_csrf_token(LOCAL_BINDING)
    assert verify_csrf_token(token, LOCAL_BINDING)
    monkeypatch.setattr(settings, "secret_key", "r" * 32)
    assert not verify_csrf_token(token, LOCAL_BINDING)
    assert verify_csrf_token(mint_csrf_token(LOCAL_BINDING), LOCAL_BINDING)


def test_binding_is_local_stub_when_auth_off_and_session_id_when_on(signing_env, monkeypatch):
    assert csrf_binding_id(_Request("GET", "/")) == LOCAL_BINDING
    monkeypatch.setattr(settings, "require_auth", True)
    with_session = _Request("GET", "/", cookies={"ampy3_session": "abc123.sig"}, app=None)
    assert csrf_binding_id(with_session) == "abc123"
    assert csrf_binding_id(_Request("GET", "/")) == "anonymous"


def test_unconfigured_legacy_fallback(monkeypatch):
    """No signing key (fresh install): plain double-submit equality only."""
    monkeypatch.setattr(settings, "secret_key", "")
    matching = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: "tok123"},
        headers={CSRF_HEADER: "tok123"},
    )
    assert csrf_token_matches(matching)
    assert verify_csrf_token("tok123", "anonymous")


def test_unconfigured_legacy_fallback_is_unsigned_and_ends_at_setup(monkeypatch):
    """The package has no unsigned mode; the host wrapper keeps the legacy window."""
    monkeypatch.setattr(settings, "secret_key", "")
    legacy = mint_csrf_token(LOCAL_BINDING)
    # Unsigned random value: no `nonce.expiry.mac` shape to verify.
    assert "." not in legacy
    assert verify_csrf_token(legacy, LOCAL_BINDING)
    mismatched = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: legacy},
        headers={CSRF_HEADER: legacy + "x"},
    )
    assert not csrf_token_matches(mismatched)

    # Once setup stores a key, the legacy value fails verification and the
    # middleware re-issues a signed token on the next response.
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    assert not verify_csrf_token(legacy, LOCAL_BINDING)
    fresh = mint_csrf_token(LOCAL_BINDING)
    assert fresh != legacy
    assert verify_csrf_token(fresh, LOCAL_BINDING)


def test_csrf_cookie_max_age_follows_session_ttl(signing_env, monkeypatch):
    from fastapi.responses import Response

    monkeypatch.setattr(settings, "session_ttl_hours", 24)
    response = Response()
    set_csrf_cookie(response, _Request("GET", "/"), secure=False)
    set_cookie = response.headers["set-cookie"]
    assert f"Max-Age={24 * 3600}" in set_cookie
    assert "Max-Age=31536000" not in set_cookie  # was one year


def test_middleware_rejects_a_forged_mutation_and_issues_a_token(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(main, "log_security_event", AsyncMock())
    client = TestClient(main.app, raise_server_exceptions=False)

    # A GET issues the token cookie.
    response = client.get("/health")
    assert response.status_code == 200
    assert CSRF_COOKIE in response.cookies

    # Without the header the request is rejected before auth is even checked.
    forged = client.post("/api/v1/syncs/", json={})
    assert forged.status_code == 403
    assert "CSRF" in forged.json()["detail"]

    # With the matching pair the request passes the CSRF gate (auth then decides).
    # The token cookie is now on the client from the GET above.
    token = response.cookies[CSRF_COOKIE]
    allowed = client.post(
        "/api/v1/syncs/",
        json={},
        headers={CSRF_HEADER: token},
    )
    assert allowed.status_code != 403
