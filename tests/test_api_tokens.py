"""API-token contract: format, storage, scopes, bearer auth and middleware."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import Response
from sqlalchemy import select

from app import main
from app.auth import api_tokens as token_auth
from app.auth.api_tokens import TokenPrincipal
from app.auth.dependencies import CurrentUser
from app.core.api_tokens import (
    TOKEN_PREFIX,
    bearer_plaintext,
    generate_token,
    hash_token,
    is_csrf_never_exempt_path,
    is_token_forbidden_path,
    normalize_scopes,
    scopes_allow_method,
)
from app.core.errors import ForbiddenError, NotFoundError, ValidationFailedError
from app.models import ApiToken, Config
from app.services import api_tokens as token_service
from app.settings import settings

OWNER = "owner-1"


@pytest.fixture(autouse=True)
def _hermetic_middleware(monkeypatch):
    """No audit DB writes from middleware rejections in these tests."""
    monkeypatch.setattr(main, "log_security_event", AsyncMock())


def _request(method="GET", path="/api/v1/playlists/", cookies=None, headers=None, configured=True):
    state = SimpleNamespace(configured=configured)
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


def _principal(scopes=("read", "write"), token_id=7):
    return TokenPrincipal(
        id=token_id,
        owner_id=OWNER,
        name="laptop",
        scopes=tuple(scopes),
        expires_at=datetime.now(UTC) + timedelta(days=30),
    )


async def _seed_owner(session, owner_id=OWNER):
    session.add(Config(key="owner_plex_user_id", value=owner_id))
    await session.commit()


async def _seed_token(session, **overrides):
    defaults = {
        "owner_id": OWNER,
        "name": "laptop",
        "token_hash": hash_token("amp_seeded"),
        "scopes": ["read"],
        "expires_at": datetime.now(UTC) + timedelta(days=30),
    }
    defaults.update(overrides)
    row = ApiToken(**defaults)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


# -- pure helpers -------------------------------------------------------


def test_generated_tokens_are_prefixed_random_and_256_bit():
    first, second = generate_token(), generate_token()
    assert first.startswith(TOKEN_PREFIX)
    assert first != second
    # token_urlsafe(32) carries 32 bytes; the URL-safe alphabet may pad.
    assert len(first) >= len(TOKEN_PREFIX) + 43


def test_hash_is_sha256_hex_and_never_the_plaintext():
    plaintext = generate_token()
    digest = hash_token(plaintext)
    assert digest == hashlib.sha256(plaintext.encode()).hexdigest()
    assert len(digest) == 64 and digest != plaintext
    assert hash_token(plaintext) == digest


def test_normalize_scopes_default_dedupe_order_and_reject():
    assert normalize_scopes(None) == ["read"]
    assert normalize_scopes([]) == ["read"]
    assert normalize_scopes(["write", "read", "write"]) == ["read", "write"]
    assert normalize_scopes(["write"]) == ["write"]
    with pytest.raises(ValueError):
        normalize_scopes(["admin"])
    with pytest.raises(ValueError):
        normalize_scopes("read")


def test_scope_method_rule():
    assert scopes_allow_method(["read"], "GET")
    assert scopes_allow_method(["read"], "HEAD")
    assert not scopes_allow_method(["read"], "POST")
    assert scopes_allow_method(["write"], "GET")  # write implies read
    assert scopes_allow_method(["write"], "DELETE")
    assert not scopes_allow_method([], "GET")


def test_bearer_parsing():
    assert bearer_plaintext({"authorization": "Bearer amp_abc"}) == "amp_abc"
    assert bearer_plaintext({"authorization": "bearer   amp_abc  "}) == "amp_abc"
    assert bearer_plaintext({"authorization": "Bearer"}) == ""
    assert bearer_plaintext({"authorization": "Basic abc"}) is None
    assert bearer_plaintext({}) is None


@pytest.mark.parametrize(
    ("path", "method", "forbidden"),
    [
        ("/api/v1/playlists/", "GET", False),
        ("/api/v1/syncs/", "POST", False),
        ("/api/v1/audit/logs", "GET", False),
        ("/api/auth/me", "GET", False),
        ("/api/auth/me", "POST", True),
        ("/api/auth/logout", "POST", True),
        ("/api/auth/plex/login", "GET", True),
        ("/api/auth/oidc/callback", "GET", True),
        ("/api/v1/settings/", "GET", True),
        ("/api/v1/settings/setup-status", "GET", True),
        ("/api/v1/settings/trusted-cas", "GET", True),
        ("/api/v1/settings/trusted-cas", "POST", True),
        ("/api/v1/settings/trusted-cas/7", "DELETE", True),
        ("/api/v1/integrations", "GET", True),
        ("/api/v1/sources/test", "POST", True),
        ("/api/v1/targets/test", "POST", True),
        ("/api/v1/tokens", "GET", True),
        ("/api/v1/tokens/3", "DELETE", True),
        ("/api/v1/ws/syncs", "GET", True),
        ("/api/v1/settingsevil", "GET", False),
    ],
)
def test_forbidden_path_matrix(path, method, forbidden):
    assert is_token_forbidden_path(path, method) is forbidden


def test_csrf_never_exempt_paths():
    for path in (
        "/api/auth/plex/login",
        "/api/auth/plex/callback",
        "/api/auth/oidc/login",
        "/api/auth/oidc/callback",
        "/api/auth/logout",
        "/api/v1/settings/setup",
        "/api/v1/settings/rotate-secret-key",
    ):
        assert is_csrf_never_exempt_path(path), path
    assert not is_csrf_never_exempt_path("/api/v1/syncs/")


# -- service: mint/list/revoke/rotate -----------------------------------


async def test_create_stores_only_hash_and_defaults(session):
    created = await token_service.create_token(session, owner_id=OWNER, name="  laptop  ")
    assert created.token.startswith(TOKEN_PREFIX)
    assert created.name == "laptop"
    assert created.scopes == ("read",)
    delta = created.expires_at - datetime.now(UTC)
    assert timedelta(days=89) < delta <= timedelta(days=90)

    row = (await session.execute(select(ApiToken))).scalar_one()
    assert row.token_hash == hash_token(created.token)
    assert row.token_hash != created.token
    assert row.owner_id == OWNER
    assert row.scopes == ["read"]
    assert row.revoked_at is None


async def test_create_validates_expiry_and_name(session):
    now = datetime.now(UTC)
    with pytest.raises(ValidationFailedError, match="timezone"):
        await token_service.create_token(
            session, owner_id=OWNER, name="x", expires_at=datetime(2030, 1, 1)
        )
    with pytest.raises(ValidationFailedError, match="future"):
        await token_service.create_token(
            session, owner_id=OWNER, name="x", expires_at=now - timedelta(minutes=1)
        )
    with pytest.raises(ValidationFailedError, match="365"):
        await token_service.create_token(
            session, owner_id=OWNER, name="x", expires_at=now + timedelta(days=366)
        )
    with pytest.raises(ValidationFailedError, match="blank"):
        await token_service.create_token(session, owner_id=OWNER, name="   ")


async def test_list_is_owner_scoped_and_never_returns_secrets(session):
    mine = await token_service.create_token(session, owner_id=OWNER, name="mine")
    await token_service.create_token(session, owner_id="other", name="theirs")

    views = await token_service.list_tokens(session, owner_id=OWNER)
    assert [view.name for view in views] == ["mine"]
    assert views[0].id == mine.id
    assert not hasattr(views[0], "token")
    assert not hasattr(views[0], "token_hash")


async def test_rotation_hints_age_expiry_and_revoked(session):
    created = await token_service.create_token(session, owner_id=OWNER, name="old")
    row = await session.get(ApiToken, created.id)
    row.created_at = datetime.now(UTC) - timedelta(days=91)
    row.expires_at = datetime.now(UTC) + timedelta(days=10)
    await session.commit()

    view = (await token_service.list_tokens(session, owner_id=OWNER))[0]
    assert view.rotation_due is True
    assert set(view.rotation_reasons) == {"age", "expiry"}
    assert view.age_days >= 90
    assert view.days_until_expiry <= 10

    await token_service.revoke_token(session, owner_id=OWNER, token_id=created.id)
    revoked = (await token_service.list_tokens(session, owner_id=OWNER))[0]
    assert revoked.revoked_at is not None
    assert revoked.rotation_due is False


async def test_revoke_is_owner_scoped_and_idempotent(session):
    created = await token_service.create_token(session, owner_id=OWNER, name="x")
    with pytest.raises(NotFoundError):
        await token_service.revoke_token(session, owner_id="other", token_id=created.id)
    await token_service.revoke_token(session, owner_id=OWNER, token_id=created.id)
    first = (await session.get(ApiToken, created.id)).revoked_at
    await token_service.revoke_token(session, owner_id=OWNER, token_id=created.id)
    assert (await session.get(ApiToken, created.id)).revoked_at == first


async def test_rotate_revokes_old_and_returns_new_plaintext_once(session):
    created = await token_service.create_token(session, owner_id=OWNER, name="x", scopes=["write"])
    rotated = await token_service.rotate_token(session, owner_id=OWNER, token_id=created.id)

    old = await session.get(ApiToken, created.id)
    assert old.revoked_at is not None
    assert rotated.id != created.id
    assert rotated.token != created.token
    assert rotated.scopes == ("write",)
    assert rotated.name == "x"

    with pytest.raises(NotFoundError):
        await token_service.rotate_token(session, owner_id=OWNER, token_id=created.id)


async def test_rotate_expired_token_is_not_found(session):
    created = await token_service.create_token(session, owner_id=OWNER, name="x")
    row = await session.get(ApiToken, created.id)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()
    with pytest.raises(NotFoundError):
        await token_service.rotate_token(session, owner_id=OWNER, token_id=created.id)


# -- auth: validate/expire/revoke/owner/last-used -----------------------


async def test_validate_accepts_live_owned_token(session):
    await _seed_owner(session)
    row = await _seed_token(session)
    found = await token_auth.validate_token(session, "amp_seeded")
    assert found is not None and found.id == row.id


async def test_validate_rejects_unknown_expired_revoked_and_wrong_owner(session):
    await _seed_owner(session)
    await _seed_token(session)
    assert await token_auth.validate_token(session, "amp_unknown") is None

    expired = await _seed_token(
        session,
        token_hash=hash_token("amp_expired"),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    assert await token_auth.validate_token(session, "amp_expired") is None

    revoked = await _seed_token(
        session,
        token_hash=hash_token("amp_revoked"),
        revoked_at=datetime.now(UTC),
    )
    assert await token_auth.validate_token(session, "amp_revoked") is None

    foreign = await _seed_token(
        session, owner_id="someone-else", token_hash=hash_token("amp_foreign")
    )
    assert await token_auth.validate_token(session, "amp_foreign") is None

    # An owner reset (row deleted) invalidates every token immediately.
    owner_row = (
        await session.execute(select(Config).where(Config.key == "owner_plex_user_id"))
    ).scalar_one()
    await session.delete(owner_row)
    await session.commit()
    assert await token_auth.validate_token(session, "amp_seeded") is None
    assert expired.id and revoked.id and foreign.id


async def test_last_used_at_is_throttled_to_one_minute(session):
    await _seed_owner(session)
    row = await _seed_token(session)

    first = await token_auth.authenticate_token(session, "amp_seeded")
    assert first is not None
    await session.refresh(row)
    stamp = row.last_used_at
    assert stamp is not None

    # Within the throttle window the write is skipped.
    await token_auth.authenticate_token(session, "amp_seeded")
    await session.refresh(row)
    assert row.last_used_at == stamp

    # Older than a minute: refreshed.
    row.last_used_at = datetime.now(UTC) - timedelta(minutes=2)
    await session.commit()
    await token_auth.authenticate_token(session, "amp_seeded")
    await session.refresh(row)
    assert row.last_used_at > stamp


async def test_last_used_failure_never_fails_the_request(session, monkeypatch):
    await _seed_owner(session)
    await _seed_token(session)

    async def boom():
        raise RuntimeError("db write failed")

    monkeypatch.setattr(session, "commit", boom)
    principal = await token_auth.authenticate_token(session, "amp_seeded")
    assert principal is not None
    assert principal.owner_id == OWNER


async def test_authenticate_bearer_uses_the_session_factory(session_factory, monkeypatch):
    monkeypatch.setattr(token_auth, "AsyncSessionLocal", session_factory)
    async with session_factory() as db:
        db.add(Config(key="owner_plex_user_id", value=OWNER))
        db.add(
            ApiToken(
                owner_id=OWNER,
                name="laptop",
                token_hash=hash_token("amp_factory"),
                scopes=["read"],
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        await db.commit()

    principal = await token_auth.authenticate_bearer("amp_factory")
    assert principal is not None and principal.owner_id == OWNER
    assert await token_auth.authenticate_bearer("amp_wrong") is None


# -- middleware: bearer precedence, scopes, CSRF, forbidden paths -------


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)


@pytest.fixture
def auth_off(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)


async def test_invalid_bearer_is_401_and_never_falls_back_to_cookie(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=None))
    reached = []

    async def call_next(req):
        reached.append(req)
        return Response(status_code=200)

    request = _request(cookies={"ampy3_session": "session.sig"})
    request.headers["authorization"] = "Bearer amp_invalid"
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 401
    assert reached == []
    assert response.headers["cache-control"] == "no-store"


async def test_valid_bearer_read_passes_and_sets_token_identity(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=_principal(["read"])))
    seen = {}

    async def call_next(req):
        seen["user"] = req.state.user
        return Response(status_code=200)

    request = _request(headers={"authorization": "Bearer amp_ok"})
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 200
    assert seen["user"]["auth_method"] == "token"
    assert seen["user"]["plex_user_id"] == OWNER
    assert seen["user"]["api_token_id"] == 7
    assert seen["user"]["token_scopes"] == ["read"]
    assert response.headers["cache-control"] == "no-store"


async def test_read_token_cannot_post(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=_principal(["read"])))
    reached = []

    async def call_next(req):
        reached.append(req)
        return Response(status_code=200)

    request = _request(
        method="POST", path="/api/v1/syncs/", headers={"authorization": "Bearer amp_ok"}
    )
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 403
    assert json.loads(response.body)["code"] == "insufficient_scope"
    assert reached == []


async def test_valid_bearer_waives_csrf_on_writes(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=_principal(["write"])))
    reached = []

    async def call_next(req):
        reached.append(req)
        return Response(status_code=200)

    request = _request(
        method="POST", path="/api/v1/syncs/", headers={"authorization": "Bearer amp_ok"}
    )
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 200
    assert len(reached) == 1


async def test_invalid_bearer_does_not_waive_csrf(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=None))
    request = _request(
        method="POST", path="/api/v1/syncs/", headers={"authorization": "Bearer amp_invalid"}
    )
    response = await main.session_middleware(request, _call_next)
    assert response.status_code == 401


async def test_valid_bearer_on_forbidden_paths_is_403(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=_principal(["write"])))
    for path in (
        "/api/v1/settings/",
        "/api/v1/settings/trusted-cas",
        "/api/v1/integrations",
        "/api/v1/tokens",
        "/api/v1/sources/test",
        "/api/v1/targets/test",
        "/api/auth/logout",
        "/api/auth/plex/login",
    ):
        request = _request(
            method="POST"
            if path
            not in (
                "/api/v1/settings/",
                "/api/v1/settings/trusted-cas",
                "/api/v1/integrations",
                "/api/v1/tokens",
                "/api/auth/plex/login",
            )
            else "GET",
            path=path,
            headers={"authorization": "Bearer amp_ok"},
        )
        if path == "/api/auth/plex/login":
            request.method = "GET"
        response = await main.session_middleware(request, _call_next)
        assert response.status_code == 403, path
        assert json.loads(response.body)["code"] == "scope_forbidden", path


async def test_valid_bearer_can_read_auth_me(monkeypatch, auth_on):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=_principal(["read"])))
    reached = []

    async def call_next(req):
        reached.append(req)
        return Response(status_code=200)

    request = _request(path="/api/auth/me", headers={"authorization": "Bearer amp_ok"})
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 200
    assert len(reached) == 1


async def test_auth_off_invalid_bearer_fails_closed(monkeypatch, auth_off):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=None))
    reached = []

    async def call_next(req):
        reached.append(req)
        return Response(status_code=200)

    request = _request(headers={"authorization": "Bearer amp_invalid"})
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 401
    assert reached == []


async def test_auth_off_valid_bearer_is_honoured(monkeypatch, auth_off):
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=_principal(["read"])))
    seen = {}

    async def call_next(req):
        seen["user"] = req.state.user
        return Response(status_code=200)

    request = _request(headers={"authorization": "Bearer amp_ok"})
    response = await main.session_middleware(request, call_next)
    assert response.status_code == 200
    assert seen["user"]["auth_method"] == "token"


async def test_auth_off_without_bearer_keeps_stub(monkeypatch, auth_off):
    reached = []

    async def call_next(req):
        reached.append(req)
        return Response(status_code=200)

    response = await main.session_middleware(_request(), call_next)
    assert response.status_code == 200
    assert len(reached) == 1


# -- management dependency and endpoints -------------------------------


async def _owner_user(session_id="sess-1", owner=OWNER, method="session"):
    return CurrentUser(
        plex_user_id=owner,
        username=owner,
        session_id=session_id,
        auth_method=method,
        api_token_id=3 if method == "token" else None,
    )


async def test_require_owner_session_rejects_auth_off(session, monkeypatch):
    from app.api.tokens import require_owner_session

    monkeypatch.setattr(settings, "require_auth", False)
    with pytest.raises(ForbiddenError):
        await require_owner_session(await _owner_user(), session)


async def test_require_owner_session_rejects_token_and_non_owner(session, monkeypatch):
    from app.api.tokens import require_owner_session

    monkeypatch.setattr(settings, "require_auth", True)
    await _seed_owner(session)
    with pytest.raises(ForbiddenError):
        await require_owner_session(await _owner_user(method="token"), session)
    with pytest.raises(ForbiddenError):
        await require_owner_session(await _owner_user(owner="someone-else"), session)
    with pytest.raises(ForbiddenError):
        await require_owner_session(await _owner_user(session_id=None), session)


async def test_require_owner_session_accepts_the_owner(session, monkeypatch):
    from app.api.tokens import require_owner_session

    monkeypatch.setattr(settings, "require_auth", True)
    await _seed_owner(session)
    user = await require_owner_session(await _owner_user(), session)
    assert user.plex_user_id == OWNER


async def test_token_endpoints_mint_list_rotate_and_revoke(session, monkeypatch):
    from app.api import tokens as tokens_api

    monkeypatch.setattr(tokens_api, "log_event", AsyncMock())
    user = await _owner_user()

    created = await tokens_api.create_api_token(
        tokens_api.ApiTokenCreate(name="cli", scopes=["write"]), user, session
    )
    assert created.token.startswith(TOKEN_PREFIX)
    assert created.scopes == ["write"]  # stored as requested; write implies read at authz

    listed = await tokens_api.list_api_tokens(user, session)
    assert [item.id for item in listed] == [created.id]
    assert listed[0].rotation_due is False

    rotated = await tokens_api.rotate_api_token(created.id, user, session, None)
    assert rotated.id != created.id
    assert rotated.token != created.token

    response = await tokens_api.revoke_api_token(rotated.id, user, session)
    assert response.status_code == 204
    listed = await tokens_api.list_api_tokens(user, session)
    assert listed[0].revoked_at is not None

    event_types = [call.args[0] for call in tokens_api.log_event.await_args_list]
    assert event_types == ["api_token.created", "api_token.rotated", "api_token.revoked"]


async def test_token_endpoints_never_log_the_plaintext(session, monkeypatch):
    from app.api import tokens as tokens_api

    monkeypatch.setattr(tokens_api, "log_event", AsyncMock())
    user = await _owner_user()
    created = await tokens_api.create_api_token(
        tokens_api.ApiTokenCreate(name="cli"), user, session
    )

    logged = repr(tokens_api.log_event.await_args_list)
    assert created.token not in logged
    assert hash_token(created.token) not in logged
