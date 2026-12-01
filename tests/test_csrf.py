"""Double-submit CSRF: helpers and the gate in front of mutating API routes."""

from fastapi.testclient import TestClient

from src import main
from src.app.auth.csrf import (
    CSRF_COOKIE,
    CSRF_HEADER,
    csrf_token_matches,
    requires_csrf,
)


class _Request:
    """Minimal Request stand-in for the pure helpers."""

    def __init__(self, method: str, path: str, cookies=None, headers=None):
        self.method = method
        self.url = type("URL", (), {"path": path})()
        self.cookies = cookies or {}
        self.headers = headers or {}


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


def test_token_must_match_the_cookie():
    matching = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: "abc"},
        headers={CSRF_HEADER: "abc"},
    )
    mismatched = _Request(
        "POST",
        "/api/v1/syncs/",
        cookies={CSRF_COOKIE: "abc"},
        headers={CSRF_HEADER: "def"},
    )
    missing = _Request("POST", "/api/v1/syncs/", cookies={CSRF_COOKIE: "abc"})

    assert csrf_token_matches(matching)
    assert not csrf_token_matches(mismatched)
    assert not csrf_token_matches(missing)


def test_middleware_rejects_a_forged_mutation_and_issues_a_token():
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
