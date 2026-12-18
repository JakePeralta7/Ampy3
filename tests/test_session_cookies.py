"""Session-cookie helpers: one cookie name, one attribute block.

The session cookie name is defined once (``auth.csrf``) and every Set-Cookie
for it goes through ``set_session_cookie``/``clear_session_cookie``, so a
flag, max-age or binding fix lands in one place.
"""

import re
from pathlib import Path

import pytest
from fastapi.responses import Response

from src import main
from src.app.auth import csrf, dependencies
from src.app.auth.csrf import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    clear_session_cookie,
    set_session_cookie,
    verify_csrf_token,
)
from src.app.settings import settings


class _Request:
    """Minimal Request stand-in for the pure helpers."""

    def __init__(self, method: str, path: str, cookies=None):
        self.method = method
        self.url = type("URL", (), {"path": path})()
        self.cookies = cookies or {}
        self.headers = {}


@pytest.fixture
def signing_env(monkeypatch):
    """A configured signing secret with a 24h session TTL."""
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "session_ttl_hours", 24)
    return settings


def _cookie_header(response: Response, name: str) -> str | None:
    matches = [
        header for header in response.headers.getlist("set-cookie") if header.startswith(f"{name}=")
    ]
    assert len(matches) <= 1, matches
    return matches[0] if matches else None


def _cookie_value(header: str) -> str:
    return header.split(";", 1)[0].split("=", 1)[1]


def test_one_session_cookie_name_constant():
    assert (
        csrf.SESSION_COOKIE == dependencies.SESSION_COOKIE == main.SESSION_COOKIE == "ampy3_session"
    )


def test_set_session_cookie_sets_session_and_rotates_csrf(signing_env):
    raw = "session-a.sig"
    response = Response()
    set_session_cookie(response, _Request("GET", "/"), raw, secure=False)

    session_header = _cookie_header(response, SESSION_COOKIE)
    csrf_header = _cookie_header(response, CSRF_COOKIE)
    assert session_header is not None
    assert csrf_header is not None
    assert session_header.startswith(f"{SESSION_COOKIE}={raw};")
    assert "Max-Age=86400" in session_header
    assert "HttpOnly" in session_header
    assert "SameSite=lax" in session_header
    assert "Path=/" in session_header
    assert "Secure" not in session_header

    token = _cookie_value(csrf_header)
    assert verify_csrf_token(token, raw.rpartition(".")[0])
    assert not verify_csrf_token(token, "another-binding")


@pytest.mark.parametrize("secure", [True, False])
def test_secure_flag_follows_the_argument_for_both_cookies(signing_env, secure):
    response = Response()
    set_session_cookie(response, _Request("GET", "/"), "session-a.sig", secure=secure)

    for name in (SESSION_COOKIE, CSRF_COOKIE):
        header = _cookie_header(response, name)
        assert header is not None
        assert ("Secure" in header) is secure


def test_clear_session_cookie_expires_only_the_session(signing_env):
    response = Response()
    clear_session_cookie(response)

    headers = response.headers.getlist("set-cookie")
    assert len(headers) == 1
    header = headers[0]
    assert header.startswith(f'{SESSION_COOKIE}="";')
    assert "Max-Age=0" in header
    assert "Path=/" in header
    assert "HttpOnly" not in header
    assert "Secure" not in header
    assert _cookie_header(response, CSRF_COOKIE) is None


def test_session_cookie_header_matches_the_old_call_site(signing_env, monkeypatch):
    """Pin the pre-refactor header string: the extraction changes no attribute."""
    monkeypatch.setattr(settings, "session_ttl_hours", 12)
    response = Response()
    set_session_cookie(response, _Request("GET", "/"), "fixed-token", secure=False)

    assert _cookie_header(response, SESSION_COOKIE) == (
        "ampy3_session=fixed-token; HttpOnly; Max-Age=43200; Path=/; SameSite=lax"
    )


def test_session_cookie_is_only_written_through_the_helpers():
    src = Path(__file__).resolve().parents[1] / "src"
    pattern = re.compile(r"(?:set|delete)_cookie\(\s*SESSION_COOKIE")
    offenders = [
        path.relative_to(src).as_posix()
        for path in sorted(src.rglob("*.py"))
        if path != src / "app" / "auth" / "csrf.py"
        and pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, offenders
