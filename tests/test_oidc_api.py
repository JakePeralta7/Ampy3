"""Backend integration tests for optional OIDC sign-in routes and owner binding.

All provider HTTP calls go through the ``oidc._make_http_client`` test seam
with an in-memory ``httpx.MockTransport``; state cookies are signed with the
real crypto helper and the session/owner/audit rows live in a temporary
SQLite database. No real network or external services are contacted.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import time
from contextlib import suppress
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

from src import main
from src.app.auth import oidc
from src.app.auth import plex as plex_auth_module
from src.app.auth import router as auth_router
from src.app.auth import tokens as tokens_module
from src.app.auth.csrf import CSRF_COOKIE, CSRF_HEADER
from src.app.auth.dependencies import SESSION_COOKIE, _to_current_user, get_current_user
from src.app.auth.oidc import OIDC_STATE_COOKIE, STATE_MAX_AGE_SECONDS, oidc_owner_identity
from src.app.auth.oidc_router import _validate_next
from src.app.db import Base
from src.app.models import AuditLog, Config, UserSession
from src.app.services import audit as audit_module
from src.app.services import crypto as crypto_module
from src.app.services import owner as owner_module
from src.app.settings import settings

ISSUER = "https://issuer.example.test"
CLIENT_ID = "ampy3-web"
CLIENT_SECRET = "fake-client-secret-for-tests"
REDIRECT_URI = "https://ampy3.example.test/api/auth/oidc/callback"
KID = "fake-issuer-key-1"
SUBJECT = "sub-owner-0001"
OTHER_SUBJECT = "sub-other-0002"

_MISSING = object()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class FakeOidcKeys:
    def __init__(self) -> None:
        self.key = RSAKey.generate_key(2048)
        self.wrong_key = RSAKey.generate_key(2048)

    @property
    def jwks(self) -> dict[str, Any]:
        public = self.key.as_dict(private=False)
        public.update({"kid": KID, "use": "sig"})
        return {"keys": [public]}

    def sign(self, claims: dict[str, Any], *, key: Any = None) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": KID}
        return jose_jwt.encode(
            header, claims, self.key if key is None else key, algorithms=["RS256"]
        )


@pytest.fixture(scope="module")
def keys() -> FakeOidcKeys:
    return FakeOidcKeys()


def _claims(nonce: str, *, subject: str = SUBJECT, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": subject,
        "nonce": nonce,
        "iat": int(time.time()) - 10,
        "exp": int(time.time()) + 300,
        "preferred_username": "alice",
        "email": "alice@example.test",
        "groups": ["owners"],
    }
    for key in drop:
        claims.pop(key, None)
    return claims


class FakeProvider:
    def __init__(self, keys: FakeOidcKeys) -> None:
        self.keys = keys
        self.calls: list[tuple[str, str]] = []
        self.token_forms: list[dict[str, str]] = []
        self.userinfo_calls = 0
        self.discovery_status = 200
        self.metadata_overrides: dict[str, Any] = {}
        self.token_status = 200
        self.token_payload: dict[str, Any] | None = None
        self.jwks_status = 200
        self.userinfo_status = 200
        self.userinfo_payload: dict[str, Any] | None = None
        self.id_token = ""
        self.subject = SUBJECT

    def sign_claims(self, claims: dict[str, Any], *, key: Any = None) -> str:
        self.subject = str(claims.get("sub", ""))
        self.id_token = self.keys.sign(claims, key=self.keys.wrong_key if key == "wrong" else key)
        return self.id_token

    def set_token_payload(self, payload: dict[str, Any] | None) -> None:
        self.token_payload = payload

    async def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append((request.method, url))
        if url == f"{ISSUER}/.well-known/openid-configuration":
            if self.discovery_status != 200:
                return httpx.Response(self.discovery_status, json={"error": "unavailable"})
            metadata: dict[str, Any] = {
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "jwks_uri": f"{ISSUER}/jwks.json",
                "userinfo_endpoint": f"{ISSUER}/userinfo",
                "id_token_signing_alg_values_supported": ["RS256"],
            }
            metadata.update(self.metadata_overrides)
            return httpx.Response(200, json=metadata)
        if url == f"{ISSUER}/token":
            self.token_forms.append(
                {k: values[0] for k, values in parse_qs(request.content.decode()).items()}
            )
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "server_error"})
            if self.token_payload is not None:
                return httpx.Response(200, json=self.token_payload)
            return httpx.Response(
                200,
                json={
                    "id_token": self.id_token,
                    "access_token": "fake-access-token",
                    "token_type": "Bearer",
                },
            )
        if url == f"{ISSUER}/jwks.json":
            if self.jwks_status != 200:
                return httpx.Response(self.jwks_status, json={"error": "unavailable"})
            return httpx.Response(200, json=self.keys.jwks)
        if url == f"{ISSUER}/userinfo":
            self.userinfo_calls += 1
            if self.userinfo_status != 200:
                return httpx.Response(self.userinfo_status, json={"error": "unavailable"})
            payload = self.userinfo_payload
            if payload is None:
                payload = {
                    "sub": self.subject,
                    "name": "Alice Owner",
                    "email": "alice@example.test",
                    "picture": "https://img.example.test/avatar.png",
                }
            return httpx.Response(200, json=payload)
        return httpx.Response(404, json={"error": "not_found"})


@pytest.fixture
async def oidc_db(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'oidc-api.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(owner_module, "AsyncSessionLocal", factory)
    monkeypatch.setattr(tokens_module, "AsyncSessionLocal", factory)
    monkeypatch.setattr(audit_module, "AsyncSessionLocal", factory)
    yield factory
    await engine.dispose()


@pytest.fixture
def oidc_settings(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "app_url", "http://testserver")
    monkeypatch.setattr(settings, "behind_proxy", False)
    monkeypatch.setattr(settings, "trusted_proxies", [])
    monkeypatch.setattr(settings, "session_ttl_hours", 24)
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer_url", ISSUER)
    monkeypatch.setattr(settings, "oidc_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "oidc_client_secret", CLIENT_SECRET)
    monkeypatch.setattr(settings, "oidc_redirect_uri", REDIRECT_URI)
    monkeypatch.setattr(settings, "oidc_allowed_groups", "")
    crypto_module.reset_crypto_caches()
    yield settings
    crypto_module.reset_crypto_caches()


@pytest.fixture
def provider(keys, monkeypatch):
    fake = FakeProvider(keys)
    transport = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(
        oidc,
        "_make_http_client",
        lambda: httpx.AsyncClient(transport=transport, timeout=10.0),
    )
    return fake


@pytest.fixture
def configured_app():
    state = main.app.state
    try:
        old = state.configured
        had_old = True
    except AttributeError:
        old = None
        had_old = False
    state.configured = True
    yield state
    if had_old:
        state.configured = old
    else:
        with suppress(AttributeError, KeyError):
            del state.configured


@pytest.fixture
async def client(oidc_settings, oidc_db, provider, configured_app):
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as c:
        yield c


def _make_configured_false(state) -> None:
    state.configured = False


def _set_cookie_headers(response: httpx.Response, name: str) -> list[str]:
    return [h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}=")]


def _state_cookie_header(response: httpx.Response) -> str:
    headers = _set_cookie_headers(response, OIDC_STATE_COOKIE)
    assert headers, "expected a state cookie Set-Cookie header"
    return headers[0]


def _state_cookie_value(response: httpx.Response) -> str:
    pair = _state_cookie_header(response).split(";", 1)[0]
    return pair.split("=", 1)[1]


def _assert_state_cookie_cleared(response: httpx.Response) -> None:
    headers = _set_cookie_headers(response, OIDC_STATE_COOKIE)
    assert headers, "callback outcome must include a state-cookie clear header"
    assert any("max-age=0" in h.lower() for h in headers)


async def _start_login(
    client: httpx.AsyncClient, next_path: str | None = None
) -> tuple[dict[str, str], dict[str, Any], httpx.Response]:
    params = {"next": next_path} if next_path is not None else None
    response = await client.get("/api/auth/oidc/login", params=params)
    assert response.status_code == 302
    parsed = urlsplit(response.headers["location"])
    query = {k: values[0] for k, values in parse_qs(parsed.query).items()}
    cookie = _state_cookie_value(response)
    key = crypto_module.get_oidc_state_signing_key()
    payload = oidc.decode_state_cookie(cookie, key, now=time.time())
    assert payload is not None
    return query, payload, response


async def _callback(
    client: httpx.AsyncClient, query: dict[str, str], **params: str
) -> httpx.Response:
    request_params = {"code": "fake-code", "state": query["state"]}
    request_params.update(params)
    return await client.get("/api/auth/oidc/callback", params=request_params)


async def _successful_callback(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    *,
    subject: str = SUBJECT,
    drop: tuple[str, ...] = (),
    claim_overrides: dict[str, Any] | None = None,
    next_path: str | None = None,
) -> tuple[httpx.Response, dict[str, str], dict[str, Any]]:
    query, payload, _ = await _start_login(client, next_path=next_path)
    claims = _claims(query["nonce"], subject=subject, drop=drop)
    if claim_overrides:
        claims.update(claim_overrides)
    provider.sign_claims(claims)
    response = await _callback(client, query)
    return response, query, payload


async def _config_rows(factory) -> dict[str, str]:
    async with factory() as db:
        rows = (await db.execute(select(Config))).scalars().all()
        return {row.key: row.value for row in rows}


async def _audit_events(factory) -> list[AuditLog]:
    async with factory() as db:
        return list((await db.execute(select(AuditLog))).scalars().all())


async def _session_rows(factory) -> list[UserSession]:
    async with factory() as db:
        return list((await db.execute(select(UserSession))).scalars().all())


async def _seed_config(factory, **values: str) -> None:
    async with factory() as db:
        for key, value in values.items():
            db.add(Config(key=key, value=value))
        await db.commit()


# ── Config probe / default-off no-op ────────────────────────────────────


async def test_default_off_config_probe_false_and_no_outbound_calls(
    client, oidc_settings, provider, monkeypatch
):
    monkeypatch.setattr(settings, "oidc_enabled", False)
    monkeypatch.setattr(settings, "oidc_issuer_url", "")
    monkeypatch.setattr(settings, "oidc_client_id", "")
    monkeypatch.setattr(settings, "oidc_client_secret", "")
    monkeypatch.setattr(settings, "oidc_redirect_uri", "")
    monkeypatch.setattr(settings, "oidc_allowed_groups", "")

    def _forbidden_client() -> Any:
        pytest.fail("OIDC endpoint attempted an outbound HTTP call while disabled")

    monkeypatch.setattr(oidc, "_make_http_client", _forbidden_client)

    config = await client.get("/api/auth/oidc/config")
    assert config.status_code == 200
    assert config.json() == {"enabled": False}

    login = await client.get("/api/auth/oidc/login")
    assert login.status_code == 404
    assert login.headers["content-type"] == "application/problem+json"
    assert login.json()["detail"] == "OIDC is not configured"
    assert login.json()["code"] == "not_found"
    assert not _set_cookie_headers(login, OIDC_STATE_COOKIE)

    callback = await client.get("/api/auth/oidc/callback")
    assert callback.status_code == 404
    assert callback.headers["content-type"] == "application/problem+json"
    assert callback.json()["detail"] == "OIDC is not configured"
    assert callback.json()["code"] == "not_found"
    _assert_state_cookie_cleared(callback)
    assert provider.calls == []


async def test_config_probe_enabled_requires_configured_settings(
    client, oidc_settings, monkeypatch
):
    enabled = await client.get("/api/auth/oidc/config")
    assert enabled.status_code == 200
    assert enabled.json() == {"enabled": True}

    # Enabled but missing a required field is not usable -> probe false.
    monkeypatch.setattr(settings, "oidc_redirect_uri", "")
    disabled = await client.get("/api/auth/oidc/config")
    assert disabled.status_code == 200
    assert disabled.json() == {"enabled": False}

    monkeypatch.setattr(settings, "oidc_redirect_uri", REDIRECT_URI)
    monkeypatch.setattr(settings, "oidc_enabled", False)
    disabled_again = await client.get("/api/auth/oidc/config")
    assert disabled_again.status_code == 200
    assert disabled_again.json() == {"enabled": False}


async def test_config_probe_public_while_unconfigured_and_only_it_is_allowlisted(
    client, oidc_settings, configured_app, monkeypatch
):
    monkeypatch.setattr(settings, "oidc_enabled", False)
    _make_configured_false(configured_app)

    config = await client.get("/api/auth/oidc/config")
    assert config.status_code == 200
    assert config.json() == {"enabled": False}

    login = await client.get("/api/auth/oidc/login")
    assert login.status_code == 401
    callback = await client.get("/api/auth/oidc/callback")
    assert callback.status_code == 401


# ── Login flow ──────────────────────────────────────────────────────────


async def test_login_redirect_cookie_flags_and_pkce_state(client, provider):
    query, payload, response = await _start_login(client, next_path="/playlists/42?tab=1")

    location = urlsplit(response.headers["location"])
    assert response.status_code == 302
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{ISSUER}/authorize"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == REDIRECT_URI
    assert query["response_type"] == "code"
    assert query["scope"] == "openid profile email"
    assert query["code_challenge_method"] == "S256"
    assert query["state"] and query["nonce"]
    assert query["state"] != query["nonce"]
    expected_challenge = _b64url(hashlib.sha256(payload["verifier"].encode()).digest())
    assert query["code_challenge"] == expected_challenge
    assert payload["state"] == query["state"]
    assert payload["nonce"] == query["nonce"]
    assert payload["next"] == "/playlists/42?tab=1"
    assert payload["verifier"]

    header = _state_cookie_header(response).lower()
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "secure" in header
    assert "path=/" in header
    assert f"max-age={STATE_MAX_AGE_SECONDS}" in header
    assert provider.calls == [("GET", f"{ISSUER}/.well-known/openid-configuration")]


@pytest.mark.parametrize(
    "next_value",
    [
        "https://evil.example.test/x",
        "//evil.example.test/x",
        "http://evil.example.test",
        "/\\evil.example.test",
        "\\\\evil.example.test",
        "/ok\r\nX-Injected: 1",
        "/ok\x00trailing",
        "/login",
        "/login?error=oidc_failed",
        "/api/auth/oidc/callback",
        "/api/auth/oidc/login?next=/",
        "/api/auth/oidc",
        "/api/auth/oidcevil",
    ],
)
async def test_login_rejects_unsafe_next_values(client, provider, next_value):
    query, payload, _ = await _start_login(client, next_path=next_value)
    assert payload["next"] == "/"
    assert _validate_next(next_value) == "/"


async def test_login_valid_next_and_default_next(client, provider):
    _, payload, _ = await _start_login(client, next_path="/dashboard")
    assert payload["next"] == "/dashboard"
    _, default_payload, _ = await _start_login(client)
    assert default_payload["next"] == "/"


async def test_login_require_auth_false_redirects_without_flow(client, oidc_settings, provider):
    oidc_settings.require_auth = False
    login = await client.get("/api/auth/oidc/login", params={"next": "/playlists"})
    assert login.status_code == 307
    assert login.headers["location"] == "/"
    assert not _set_cookie_headers(login, OIDC_STATE_COOKIE)

    callback = await client.get(
        "/api/auth/oidc/callback",
        params={"code": "fake-code", "state": "fake-state"},
        headers={"Cookie": f"{OIDC_STATE_COOKIE}=anything"},
    )
    assert callback.status_code == 307
    assert callback.headers["location"] == "/"
    _assert_state_cookie_cleared(callback)
    assert provider.calls == []


async def test_login_unconfigured_instance_no_secret_returns_503(client, oidc_settings, provider):
    oidc_settings.secret_key = ""
    response = await client.get("/api/auth/oidc/login")
    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "service_unavailable"
    assert "detail" in response.json()
    assert provider.calls == []


async def test_login_discovery_failure_returns_502_without_secrets(client, provider, caplog):
    provider.discovery_status = 500
    with caplog.at_level(logging.WARNING):
        response = await client.get("/api/auth/oidc/login")
    assert response.status_code == 502
    assert response.json()["detail"] == "OIDC provider unavailable"
    assert response.json()["code"] == "upstream_unavailable"
    assert not _set_cookie_headers(response, OIDC_STATE_COOKIE)
    assert CLIENT_SECRET not in caplog.text
    assert provider.calls == [("GET", f"{ISSUER}/.well-known/openid-configuration")]


async def test_login_discovery_issuer_mismatch_returns_502(client, provider):
    provider.metadata_overrides = {"issuer": "https://other-issuer.example.test"}
    response = await client.get("/api/auth/oidc/login")
    assert response.status_code == 502
    assert response.json()["detail"] == "OIDC provider unavailable"


# ── Callback success / session / CSRF / me ──────────────────────────────


async def test_callback_success_claims_owner_creates_session_csrf_and_me(
    client, oidc_settings, oidc_db, provider
):
    provider.userinfo_payload = {
        "sub": SUBJECT,
        "name": "Alice Owner",
        "email": "alice@example.test",
        "picture": "https://img.example.test/avatar.png",
    }
    response, query, state_payload = await _successful_callback(
        client,
        provider,
        drop=("preferred_username", "email"),
        next_path="/playlists/42",
    )

    assert response.status_code == 307
    assert response.headers["location"] == "/playlists/42"
    _assert_state_cookie_cleared(response)

    session_headers = _set_cookie_headers(response, SESSION_COOKIE)
    assert len(session_headers) == 1
    session_header_lower = session_headers[0].lower()
    assert "httponly" in session_header_lower
    assert "samesite=lax" in session_header_lower
    assert "secure" in session_header_lower
    assert "path=/" in session_header_lower
    assert f"max-age={oidc_settings.session_ttl_hours * 3600}" in session_header_lower
    assert _set_cookie_headers(response, CSRF_COOKIE)

    form = provider.token_forms[-1]
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "fake-code"
    assert form["code_verifier"] == state_payload["verifier"]
    assert form["redirect_uri"] == REDIRECT_URI
    assert form["client_id"] == CLIENT_ID
    assert form["client_secret"] == CLIENT_SECRET
    assert provider.userinfo_calls == 1

    expected_owner = oidc_owner_identity(ISSUER, SUBJECT)
    config_rows = await _config_rows(oidc_db)
    assert config_rows["owner_plex_user_id"] == expected_owner
    assert config_rows["owner_oidc_issuer"] == ISSUER
    assert config_rows["owner_oidc_subject"] == SUBJECT
    assert "owner_plex_token" not in config_rows

    audit_events = await _audit_events(oidc_db)
    by_type = {event.event_type: event for event in audit_events}
    assert by_type["owner_registered"].resource_id == expected_owner
    assert by_type["owner_registered"].actor_user_id is None
    assert by_type["login"].actor_user_id == expected_owner
    assert by_type["login"].resource_id == expected_owner

    sessions = await _session_rows(oidc_db)
    assert len(sessions) == 1
    assert sessions[0].plex_user_id == expected_owner
    assert sessions[0].plex_token == ""
    assert sessions[0].username == "Alice Owner"
    assert sessions[0].email == "alice@example.test"
    assert sessions[0].thumb == "https://img.example.test/avatar.png"

    # The issued session cookie round-trips with an empty Plex token.
    session_cookie = response.cookies[SESSION_COOKIE]
    signing_key = crypto_module.get_session_signing_key()
    session_data = await tokens_module.verify_session(session_cookie, signing_key)
    assert session_data is not None
    assert session_data["plex_token"] == ""
    current = _to_current_user(session_data)
    assert current.plex_token == ""
    assert current.plex_user_id == expected_owner

    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json() == {
        "plex_user_id": expected_owner,
        "username": "Alice Owner",
        "email": "alice@example.test",
        "thumb": "https://img.example.test/avatar.png",
        "require_auth": True,
    }

    # GET auth endpoints are CSRF-exempt, but mutating /api requests are not.
    csrf_token = client.cookies[CSRF_COOKIE]
    forged = await client.post("/api/auth/logout")
    assert forged.status_code == 403
    logout = await client.post("/api/auth/logout", headers={CSRF_HEADER: csrf_token})
    assert logout.status_code == 200
    after_logout = await client.get("/api/auth/me")
    assert after_logout.status_code == 401


async def test_repeat_oidc_login_succeeds_and_reuses_owner(client, oidc_db, provider):
    first, _, _ = await _successful_callback(client, provider)
    assert first.status_code == 307
    first_owner = await _config_rows(oidc_db)
    first_session_cookie = first.cookies[SESSION_COOKIE]

    second, _, _ = await _successful_callback(client, provider)
    assert second.status_code == 307
    assert second.headers["location"] == "/"
    _assert_state_cookie_cleared(second)
    assert second.cookies[SESSION_COOKIE] != first_session_cookie

    second_owner = await _config_rows(oidc_db)
    assert second_owner["owner_plex_user_id"] == first_owner["owner_plex_user_id"]
    assert second_owner["owner_oidc_issuer"] == ISSUER
    assert second_owner["owner_oidc_subject"] == SUBJECT

    events = [event.event_type for event in await _audit_events(oidc_db)]
    assert events.count("owner_registered") == 1
    assert events.count("login") == 2
    assert len(await _session_rows(oidc_db)) == 1


async def test_different_oidc_subject_rejected_when_oidc_owns(client, oidc_db, provider):
    owner_id = oidc_owner_identity(ISSUER, SUBJECT)
    await _seed_config(
        oidc_db,
        owner_plex_user_id=owner_id,
        owner_oidc_issuer=ISSUER,
        owner_oidc_subject=SUBJECT,
    )

    response, _, _ = await _successful_callback(client, provider, subject=OTHER_SUBJECT)
    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=oidc_not_authorized"
    _assert_state_cookie_cleared(response)
    assert not _set_cookie_headers(response, SESSION_COOKIE)

    rows = await _config_rows(oidc_db)
    assert rows == {
        "owner_plex_user_id": owner_id,
        "owner_oidc_issuer": ISSUER,
        "owner_oidc_subject": SUBJECT,
    }
    assert await _session_rows(oidc_db) == []
    events = [event.event_type for event in await _audit_events(oidc_db)]
    assert "login_rejected" in events
    assert "owner_registered" not in events


async def test_plex_owned_instance_rejects_oidc_without_claiming(client, oidc_db, provider):
    await _seed_config(oidc_db, owner_plex_user_id="plex-owner-42")

    response, _, _ = await _successful_callback(client, provider)
    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=oidc_not_authorized"
    _assert_state_cookie_cleared(response)
    assert not _set_cookie_headers(response, SESSION_COOKIE)

    rows = await _config_rows(oidc_db)
    assert rows == {"owner_plex_user_id": "plex-owner-42"}
    assert await _session_rows(oidc_db) == []
    events = [event.event_type for event in await _audit_events(oidc_db)]
    assert "owner_registered" not in events
    assert "login_rejected" in events


# ── Plex callback still rejects a non-Plex owner ────────────────────────


class _FakeValkey:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def eval(self, script, numkeys, *keys_and_args):
        key = keys_and_args[0]
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    async def set(self, key, value, ex=None):
        self.store[key] = value
        return True

    async def get(self, key):
        return self.store.get(key)

    async def getdel(self, key):
        return self.store.pop(key, None)

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
        return len(keys)


class _FakePlexResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return dict(self._payload)


class _FakePlexClient:
    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, params=None, headers=None):
        if "/pins/" in url:
            return _FakePlexResponse({"clientIdentifier": "client-id", "authToken": "plex-token"})
        assert url.endswith("/user")
        return _FakePlexResponse({"id": 99, "username": "plexuser", "email": None, "thumb": None})


def _plex_callback_request() -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/auth/plex/callback",
        "headers": [
            (b"host", b"testserver"),
            (b"cookie", b"plex_pin_data=123:ABCD"),
        ],
        "client": ("203.0.113.5", 1234),
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


async def test_oidc_owned_instance_rejects_plex_callback(oidc_settings, oidc_db, monkeypatch):
    owner_id = oidc_owner_identity(ISSUER, SUBJECT)
    await _seed_config(
        oidc_db,
        owner_plex_user_id=owner_id,
        owner_oidc_issuer=ISSUER,
        owner_oidc_subject=SUBJECT,
    )
    fake_valkey = _FakeValkey()
    monkeypatch.setattr(
        auth_router.ValkeyService, "get_instance", classmethod(lambda cls: fake_valkey)
    )
    monkeypatch.setattr(auth_router, "_get_client_id", AsyncMock(return_value="client-id"))
    monkeypatch.setattr(plex_auth_module.httpx, "AsyncClient", _FakePlexClient)
    await auth_router._store_pin_binding(fake_valkey, "client-id", 123, "ABCD")

    response = await auth_router.plex_callback(_plex_callback_request())

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=not_authorized"
    rows = await _config_rows(oidc_db)
    assert rows == {
        "owner_plex_user_id": owner_id,
        "owner_oidc_issuer": ISSUER,
        "owner_oidc_subject": SUBJECT,
    }
    assert await _session_rows(oidc_db) == []


# ── Allowed groups (id_token claims only) ───────────────────────────────


async def test_allowed_groups_allow_uses_id_token_claim(client, oidc_settings, oidc_db, provider):
    oidc_settings.oidc_allowed_groups = "owners,admins"
    provider.userinfo_payload = {"sub": SUBJECT, "groups": ["someone-else"]}
    response, _, _ = await _successful_callback(
        client, provider, claim_overrides={"groups": ["admins"]}
    )
    assert response.status_code == 307
    assert response.headers["location"] == "/"
    assert (await _config_rows(oidc_db))["owner_oidc_subject"] == SUBJECT


async def test_allowed_groups_denies_from_id_token_before_userinfo(
    client, oidc_settings, oidc_db, provider
):
    oidc_settings.oidc_allowed_groups = "owners"
    # Userinfo claims an allowed group; only the id_token groups claim counts.
    provider.userinfo_payload = {"sub": SUBJECT, "groups": ["owners"]}

    scenarios: list[tuple[tuple[str, ...], dict[str, Any]]] = [
        (("groups",), {}),
        ((), {"groups": "owners"}),
        ((), {"groups": ["other"]}),
        ((), {"groups": ["owners", 1]}),
        ((), {"groups": []}),
    ]
    for drop, overrides in scenarios:
        query, _, _ = await _start_login(client)
        claims = _claims(query["nonce"], drop=drop)
        claims.update(overrides)
        provider.sign_claims(claims)
        response = await _callback(client, query)
        assert response.status_code == 307
        assert response.headers["location"] == "/login?error=oidc_not_authorized"
        _assert_state_cookie_cleared(response)
        assert not _set_cookie_headers(response, SESSION_COOKIE)

    assert provider.userinfo_calls == 0
    assert await _config_rows(oidc_db) == {}
    assert await _session_rows(oidc_db) == []


# ── Callback state validation ───────────────────────────────────────────


async def _request_with_state_cookie(
    path: str,
    *,
    params: dict[str, str],
    state_cookie: str | None,
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    headers = dict(extra_headers or {})
    if state_cookie is not None:
        headers["Cookie"] = f"{OIDC_STATE_COOKIE}={state_cookie}"
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as raw_client:
        return await raw_client.get(path, params=params, headers=headers)


async def test_callback_invalid_state_missing_mismatched_tampered_expired(
    client, oidc_db, provider
):
    # Missing cookie and state param.
    missing = await _request_with_state_cookie(
        "/api/auth/oidc/callback",
        params={"code": "fake-code", "state": "whatever"},
        state_cookie=None,
    )
    assert missing.status_code == 307
    assert missing.headers["location"] == "/login?error=oidc_invalid_state"
    _assert_state_cookie_cleared(missing)
    assert provider.calls == []

    query, payload, login_response = await _start_login(client)
    calls_after_login = list(provider.calls)
    valid_cookie = _state_cookie_value(login_response)

    # Missing state query param.
    no_state = await _request_with_state_cookie(
        "/api/auth/oidc/callback",
        params={"code": "fake-code"},
        state_cookie=valid_cookie,
    )
    assert no_state.headers["location"] == "/login?error=oidc_invalid_state"
    _assert_state_cookie_cleared(no_state)

    # State param mismatch.
    mismatch = await _request_with_state_cookie(
        "/api/auth/oidc/callback",
        params={"code": "fake-code", "state": "wrong-state"},
        state_cookie=valid_cookie,
    )
    assert mismatch.headers["location"] == "/login?error=oidc_invalid_state"
    _assert_state_cookie_cleared(mismatch)

    # Tampered signature.
    tampered = await _request_with_state_cookie(
        "/api/auth/oidc/callback",
        params={"code": "fake-code", "state": query["state"]},
        state_cookie=valid_cookie[:-2] + "xx",
    )
    assert tampered.headers["location"] == "/login?error=oidc_invalid_state"
    _assert_state_cookie_cleared(tampered)

    # Expired signed cookie.
    key = crypto_module.get_oidc_state_signing_key()
    expired_value = oidc.encode_state_cookie(
        {
            "state": "s-expired",
            "verifier": "v",
            "nonce": "n",
            "next": "/",
        },
        key,
        now=time.time() - STATE_MAX_AGE_SECONDS - 100,
    )
    expired = await _request_with_state_cookie(
        "/api/auth/oidc/callback",
        params={"code": "fake-code", "state": "s-expired"},
        state_cookie=expired_value,
    )
    assert expired.headers["location"] == "/login?error=oidc_invalid_state"
    _assert_state_cookie_cleared(expired)

    # Cookie signed with a different key.
    wrong_key = oidc.encode_state_cookie(
        {"state": query["state"], "verifier": "v", "nonce": "n", "next": "/"},
        b"x" * 32,
        now=time.time(),
    )
    wrong_sig = await _request_with_state_cookie(
        "/api/auth/oidc/callback",
        params={"code": "fake-code", "state": query["state"]},
        state_cookie=wrong_key,
    )
    assert wrong_sig.headers["location"] == "/login?error=oidc_invalid_state"
    _assert_state_cookie_cleared(wrong_sig)

    assert provider.calls == calls_after_login
    assert provider.token_forms == []
    assert await _config_rows(oidc_db) == {}
    assert await _session_rows(oidc_db) == []


# ── Provider / token / JWKS / userinfo failure paths ────────────────────


async def test_callback_provider_failures_redirect_oidc_failed(client, oidc_db, provider, caplog):
    results: list[httpx.Response] = []

    with caplog.at_level(logging.WARNING):
        # Token endpoint HTTP failure.
        query, _, _ = await _start_login(client)
        provider.sign_claims(_claims(query["nonce"]))
        provider.token_status = 500
        results.append(await _callback(client, query))
        provider.token_status = 200

        # Token endpoint error JSON.
        query, _, _ = await _start_login(client)
        provider.sign_claims(_claims(query["nonce"]))
        provider.set_token_payload({"error": "invalid_grant"})
        results.append(await _callback(client, query))
        provider.set_token_payload(None)

        # Token response missing id_token.
        query, _, _ = await _start_login(client)
        provider.sign_claims(_claims(query["nonce"]))
        provider.set_token_payload({"access_token": "fake-access-token"})
        results.append(await _callback(client, query))
        provider.set_token_payload(None)

        # Provider authorization error parameter.
        query, _, _ = await _start_login(client)
        results.append(
            await client.get(
                "/api/auth/oidc/callback",
                params={"error": "access_denied", "state": query["state"]},
            )
        )

        # Missing authorization code.
        query, _, _ = await _start_login(client)
        results.append(
            await client.get(
                "/api/auth/oidc/callback",
                params={"state": query["state"]},
            )
        )

    for response in results:
        assert response.status_code == 307
        assert response.headers["location"] == "/login?error=oidc_failed"
        _assert_state_cookie_cleared(response)
        assert not _set_cookie_headers(response, SESSION_COOKIE)

    assert CLIENT_SECRET not in caplog.text
    assert "fake-code" not in caplog.text
    assert await _config_rows(oidc_db) == {}
    assert await _session_rows(oidc_db) == []


async def test_callback_id_token_and_jwks_failures_redirect_oidc_failed(client, oidc_db, provider):
    results: list[httpx.Response] = []

    # Wrong nonce.
    query, _, _ = await _start_login(client)
    provider.sign_claims(_claims("wrong-nonce"))
    results.append(await _callback(client, query))

    # Wrong signing key.
    query, _, _ = await _start_login(client)
    provider.sign_claims(_claims(query["nonce"]), key="wrong")
    results.append(await _callback(client, query))

    # JWKS endpoint failure during validate_id_token (OidcTokenError).
    query, _, _ = await _start_login(client)
    provider.sign_claims(_claims(query["nonce"]))
    provider.jwks_status = 500
    results.append(await _callback(client, query))
    provider.jwks_status = 200

    for response in results:
        assert response.status_code == 307
        assert response.headers["location"] == "/login?error=oidc_failed"
        _assert_state_cookie_cleared(response)
        assert not _set_cookie_headers(response, SESSION_COOKIE)

    assert await _config_rows(oidc_db) == {}
    assert await _session_rows(oidc_db) == []


async def test_callback_userinfo_failure_redirects_oidc_failed_without_claiming(
    client, oidc_db, provider
):
    query, _, _ = await _start_login(client)
    provider.sign_claims(_claims(query["nonce"]))
    provider.userinfo_status = 500
    response = await _callback(client, query)

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=oidc_failed"
    _assert_state_cookie_cleared(response)
    assert not _set_cookie_headers(response, SESSION_COOKIE)
    assert provider.userinfo_calls == 1
    assert await _config_rows(oidc_db) == {}
    assert await _session_rows(oidc_db) == []


# ── Owner claim race ────────────────────────────────────────────────────


async def test_owner_claim_race_same_identity_succeeds(client, oidc_db, provider, monkeypatch):
    original = auth_router._try_register_oidc_owner

    async def racing_register(owner_id: str, issuer: str, subject: str) -> bool:
        async with oidc_db() as db:
            db.add(Config(key="owner_plex_user_id", value=owner_id))
            db.add(Config(key="owner_oidc_issuer", value=issuer))
            db.add(Config(key="owner_oidc_subject", value=subject))
            await db.commit()
        return await original(owner_id, issuer, subject)

    monkeypatch.setattr(auth_router, "_try_register_oidc_owner", racing_register)

    response, _, _ = await _successful_callback(client, provider)
    assert response.status_code == 307
    assert response.headers["location"] == "/"

    expected_owner = oidc_owner_identity(ISSUER, SUBJECT)
    rows = await _config_rows(oidc_db)
    assert rows["owner_plex_user_id"] == expected_owner
    assert rows["owner_oidc_issuer"] == ISSUER
    assert rows["owner_oidc_subject"] == SUBJECT
    assert len(await _session_rows(oidc_db)) == 1
    events = [event.event_type for event in await _audit_events(oidc_db)]
    assert events.count("owner_registered") == 0
    assert events.count("login") == 1


async def test_owner_claim_race_other_identity_rejects(client, oidc_db, provider, monkeypatch):
    original = auth_router._try_register_oidc_owner
    winner_id = oidc_owner_identity(ISSUER, OTHER_SUBJECT)

    async def racing_register(owner_id: str, issuer: str, subject: str) -> bool:
        async with oidc_db() as db:
            db.add(Config(key="owner_plex_user_id", value=winner_id))
            db.add(Config(key="owner_oidc_issuer", value=ISSUER))
            db.add(Config(key="owner_oidc_subject", value=OTHER_SUBJECT))
            await db.commit()
        return await original(owner_id, issuer, subject)

    monkeypatch.setattr(auth_router, "_try_register_oidc_owner", racing_register)

    response, _, _ = await _successful_callback(client, provider)
    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=oidc_not_authorized"
    _assert_state_cookie_cleared(response)
    assert not _set_cookie_headers(response, SESSION_COOKIE)
    rows = await _config_rows(oidc_db)
    assert rows["owner_plex_user_id"] == winner_id
    assert rows["owner_oidc_subject"] == OTHER_SUBJECT
    assert await _session_rows(oidc_db) == []


async def test_owner_claim_race_plex_owner_wins_rejects(client, oidc_db, provider, monkeypatch):
    original = auth_router._try_register_oidc_owner

    async def racing_register(owner_id: str, issuer: str, subject: str) -> bool:
        async with oidc_db() as db:
            db.add(Config(key="owner_plex_user_id", value="plex-race-winner"))
            await db.commit()
        return await original(owner_id, issuer, subject)

    monkeypatch.setattr(auth_router, "_try_register_oidc_owner", racing_register)

    response, _, _ = await _successful_callback(client, provider)
    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=oidc_not_authorized"
    rows = await _config_rows(oidc_db)
    assert rows == {"owner_plex_user_id": "plex-race-winner"}
    assert await _session_rows(oidc_db) == []


# ── Empty plex_token round-trip ─────────────────────────────────────────


async def test_empty_plex_token_roundtrip_current_user(session_factory, monkeypatch):
    signing_key = b"z" * 32
    cookie = await tokens_module.create_session(
        user_data={
            "plex_user_id": "oidc:empty-token-test",
            "username": "owner",
            "email": None,
            "thumb": None,
        },
        plex_token="",
        secret=signing_key,
        ttl_hours=1,
    )
    data = await tokens_module.verify_session(cookie, signing_key)
    assert data is not None
    assert data["plex_token"] == ""
    assert data["plex_user_id"] == "oidc:empty-token-test"

    monkeypatch.setattr(settings, "require_auth", True)
    request = SimpleNamespace(state=SimpleNamespace(user=data), app=main.app)
    current = get_current_user(request)
    assert current.plex_token == ""
    assert current.plex_user_id == "oidc:empty-token-test"
