"""Plex PIN callback binding, callback rate limiting, trusted-proxy right-walk.

Hermetic like the other security tests: handlers are called directly with
fakes for Valkey and plex.tv (httpx), no database or network.
"""

import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from src.app.auth import plex as plex_auth_module
from src.app.auth import router as auth_router
from src.app.core.trusted_proxies import forwarded_proto, resolve_client_ip
from src.app.settings import settings as process_settings

TRUSTED = ["10.0.0.0/8"]


class FakeValkey:
    """In-memory Valkey double: key/value store plus counting eval()."""

    def __init__(self, fail=False, fail_on_set=False):
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.counts: dict[str, int] = {}
        self.evals: list[tuple[str, int, str, int]] = []
        self.fail = fail
        self.fail_on_set = fail_on_set

    async def eval(self, script, numkeys, *keys_and_args):
        if self.fail:
            raise RuntimeError("valkey down")
        key, window = keys_and_args[0], keys_and_args[1]
        self.evals.append((script, numkeys, key, window))
        self.counts[key] = self.counts.get(key, 0) + 1
        if self.counts[key] == 1:
            self.ttls[key] = window
        return self.counts[key]

    async def set(self, key, value, ex=None):
        if self.fail or self.fail_on_set:
            raise RuntimeError("valkey down")
        self.store[key] = value
        self.ttls[key] = ex
        return True

    async def get(self, key):
        if self.fail:
            raise RuntimeError("valkey down")
        return self.store.get(key)

    async def getdel(self, key):
        if self.fail:
            raise RuntimeError("valkey down")
        return self.store.pop(key, None)

    async def delete(self, *keys):
        if self.fail:
            raise RuntimeError("valkey down")
        for key in keys:
            self.store.pop(key, None)
        return len(keys)


class FakePlexResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return dict(self._payload)


class RecordingPlexClient:
    """httpx.AsyncClient double recording every plex.tv call."""

    calls: list = []
    pin_payload = {"id": 123, "code": "ABCD"}
    exchange_payload = {"clientIdentifier": "client-id", "authToken": "tok123"}
    user_payload = {"id": 42, "username": "owner", "email": "o@example.com", "thumb": None}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, url, params=None, headers=None):
        type(self).calls.append(("POST", url))
        return FakePlexResponse(self.pin_payload)

    async def get(self, url, params=None, headers=None):
        type(self).calls.append(("GET", url, params))
        if "/pins/" in url:
            return FakePlexResponse(self.exchange_payload)
        assert url.endswith("/user")
        return FakePlexResponse(self.user_payload)


def make_request(ip="203.0.113.5", path="/api/auth/plex/callback", headers=None, cookies=None):
    raw_headers = [(b"host", b"testserver")]
    for name, value in (headers or {}).items():
        raw_headers.append((name.lower().encode(), value.encode()))
    if cookies:
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_header.encode()))
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": raw_headers,
        "client": (ip, 1234),
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


@pytest.fixture
def pin_env(monkeypatch):
    fake = FakeValkey()
    RecordingPlexClient.calls = []
    monkeypatch.setattr(process_settings, "require_auth", True)
    monkeypatch.setattr(process_settings, "behind_proxy", False)
    monkeypatch.setattr(process_settings, "trusted_proxies", [])
    monkeypatch.setattr(process_settings, "secret_key", "a" * 32)
    monkeypatch.setattr(auth_router, "_get_client_id", AsyncMock(return_value="client-id"))
    monkeypatch.setattr(plex_auth_module.httpx, "AsyncClient", RecordingPlexClient)
    monkeypatch.setattr(
        auth_router.ValkeyService,
        "get_instance",
        classmethod(lambda cls: fake),
    )
    monkeypatch.setattr(auth_router, "log_event", AsyncMock())
    return fake


async def seed_binding(fake, pin_id=123, pin_code="ABCD", client_id="client-id"):
    await auth_router._store_pin_binding(fake, client_id, pin_id, pin_code)


def callback_request(pin_code="ABCD", pin_id=123, ip="203.0.113.5"):
    return make_request(ip=ip, cookies={"plex_pin_data": f"{pin_id}:{pin_code}"})


# ── PIN creation stores the server-side binding ─────────────────────────


async def test_login_stores_hashed_pin_binding_with_ttl(pin_env):
    response = await auth_router.plex_login(make_request(path="/api/auth/plex/login"))

    assert response.status_code == 307
    key = auth_router._pin_binding_key(123)
    # HMAC-SHA256 under the domain-separated PIN-binding key (Task 11),
    # not a bare SHA-256 of the low-entropy PIN code.
    from src.app.services.crypto import get_pin_binding_key

    expected = hmac.new(get_pin_binding_key(), b"client-id:123:ABCD", hashlib.sha256).hexdigest()
    assert pin_env.store[key] == expected
    assert pin_env.store[key] != hashlib.sha256(b"client-id:123:ABCD").hexdigest()
    assert pin_env.ttls[key] == auth_router.PIN_BINDING_TTL_SECONDS == 900
    # The plaintext code is never stored server-side.
    assert "ABCD" not in pin_env.store[key]
    assert f"Max-Age={auth_router.PIN_BINDING_TTL_SECONDS}" in response.headers["set-cookie"]


async def test_login_fails_closed_when_binding_store_breaks(pin_env):
    pin_env.fail_on_set = True

    response = await auth_router.plex_login(make_request(path="/api/auth/plex/login"))

    assert response.status_code == 503
    assert "Unable to start Plex login" in json.loads(response.body)["detail"]
    assert auth_router._pin_binding_key(123) not in pin_env.store


# ── Callback binding verification (single-use, pre-plex.tv) ─────────────


async def test_callback_without_server_entry_rejected_without_plex_call(pin_env):
    response = await auth_router.plex_callback(callback_request(pin_id=999, pin_code="NOPE"))

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=invalid_pin"
    assert RecordingPlexClient.calls == []


async def test_wrong_code_consumes_entry_and_correct_code_after_is_rejected(pin_env):
    await seed_binding(pin_env)
    key = auth_router._pin_binding_key(123)

    wrong = await auth_router.plex_callback(callback_request(pin_code="WRONG"))
    assert wrong.headers["location"] == "/login?error=invalid_pin"
    assert RecordingPlexClient.calls == []
    # Any attempt consumes the entry, wrong code included.
    assert key not in pin_env.store

    correct_after = await auth_router.plex_callback(callback_request(pin_code="ABCD"))
    assert correct_after.headers["location"] == "/login?error=invalid_pin"
    assert RecordingPlexClient.calls == []


async def test_callback_bound_to_other_client_id_rejected(pin_env):
    await seed_binding(pin_env, client_id="other-instance")

    response = await auth_router.plex_callback(callback_request(pin_code="ABCD"))

    assert response.headers["location"] == "/login?error=invalid_pin"
    assert RecordingPlexClient.calls == []
    assert auth_router._pin_binding_key(123) not in pin_env.store


async def test_callback_with_valid_binding_reaches_plex_and_succeeds(pin_env, monkeypatch):
    await seed_binding(pin_env)
    monkeypatch.setattr(auth_router, "_get_owner_id", AsyncMock(return_value="42"))
    monkeypatch.setattr(auth_router, "create_session", AsyncMock(return_value="sess.sig"))
    monkeypatch.setattr(auth_router, "get_session_signing_key", lambda: b"x" * 32)

    response = await auth_router.plex_callback(callback_request(pin_code="ABCD"))

    assert response.status_code == 307
    assert response.headers["location"] == "/"
    assert [call[1] for call in RecordingPlexClient.calls][0].endswith("/pins/123")
    assert len(RecordingPlexClient.calls) == 2
    assert auth_router._pin_binding_key(123) not in pin_env.store
    # The login audit row is attributed to the user explicitly (the
    # callback runs pre-session, so context attribution would be NULL).
    login_calls = [
        c for c in auth_router.log_event.await_args_list if c.args and c.args[0] == "login"
    ]
    assert login_calls and login_calls[0].kwargs.get("actor_user_id") == "42"


async def test_consume_binding_non_ascii_code_is_mismatch_not_error(pin_env):
    await seed_binding(pin_env)

    assert await auth_router._consume_pin_binding(pin_env, "client-id", 123, "ÅBCdé") is False
    assert auth_router._pin_binding_key(123) not in pin_env.store


async def test_callback_missing_pin_cookie_redirects_without_limiter(pin_env):
    response = await auth_router.plex_callback(make_request())

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=missing_pin"
    assert pin_env.evals == []
    assert RecordingPlexClient.calls == []


# ── Callback rate limiting ──────────────────────────────────────────────


async def test_callback_fails_closed_when_valkey_down(pin_env):
    pin_env.store[auth_router._pin_binding_key(123)] = auth_router._pin_binding_digest(
        "client-id", 123, "ABCD"
    )
    pin_env.fail = True

    response = await auth_router.plex_callback(callback_request())

    assert response.status_code == 503
    assert "Rate limiter unavailable" in json.loads(response.body)["detail"]
    assert RecordingPlexClient.calls == []


async def test_callback_pin_id_limiter_blocks_after_n_attempts(pin_env):
    await seed_binding(pin_env)
    max_attempts = auth_router.PIN_CALLBACK_ID_MAX_ATTEMPTS

    for _ in range(max_attempts):
        response = await auth_router.plex_callback(callback_request(pin_code="WRONG"))
        assert response.status_code == 307

    blocked = await auth_router.plex_callback(callback_request(pin_code="WRONG"))
    assert blocked.status_code == 429
    assert "Too many PIN callback attempts" in json.loads(blocked.body)["detail"]
    assert RecordingPlexClient.calls == []
    assert pin_env.counts["ampy3:pin-callback-id:123"] == max_attempts + 1


async def test_callback_ip_limiter_blocks_after_n_attempts(pin_env):
    max_attempts = auth_router.PIN_CALLBACK_IP_MAX_ATTEMPTS

    for i in range(max_attempts):
        response = await auth_router.plex_callback(
            callback_request(pin_id=1000 + i, pin_code="WRONG")
        )
        assert response.status_code == 307

    blocked = await auth_router.plex_callback(callback_request(pin_id=2000, pin_code="WRONG"))
    assert blocked.status_code == 429
    assert RecordingPlexClient.calls == []
    assert pin_env.counts["ampy3:pin-callback-ip:203.0.113.5"] == max_attempts + 1


# ── Trusted-proxy right-walk ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "behind_proxy", "expected"),
    [
        # Direct untrusted peer: forwarded header is spoofable, ignore it.
        ("203.0.113.9", "1.2.3.4", True, "203.0.113.9"),
        # Behind-proxy off: peer is used as-is.
        ("10.0.0.2", "203.0.113.5", False, "10.0.0.2"),
        # Trusted peer, no chain: peer itself.
        ("10.0.0.2", None, True, "10.0.0.2"),
        # Single trusted proxy appending the real client.
        ("10.0.0.2", "203.0.113.5, 10.0.0.1", True, "203.0.113.5"),
        # Appending proxies: client spoofed 1.2.3.4 on the left; the first
        # untrusted hop from the right (203.0.113.5) is the real client.
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", True, "203.0.113.5"),
        # Every hop trusted: leftmost entry is the original client.
        ("10.0.0.2", "10.0.0.1, 10.0.0.3", True, "10.0.0.1"),
    ],
)
def test_resolve_client_ip_right_walk(peer, forwarded_for, behind_proxy, expected):
    assert (
        resolve_client_ip(peer, forwarded_for, behind_proxy=behind_proxy, trusted_proxies=TRUSTED)
        == expected
    )


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "forwarded_proto_header", "expected"),
    [
        # Spoofed leftmost https ignored: real client (203...) used http.
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", "https, http, http", "http"),
        # Real client used https even though its spoofed entry says http.
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", "http, https, http", "https"),
        # Direct untrusted peer cannot set the proto at all.
        ("203.0.113.9", "1.2.3.4", "https", None),
        # All hops trusted: leftmost hop's proto.
        ("10.0.0.2", "10.0.0.1, 10.0.0.3", "https, http", "https"),
        # Shorter proto chain than XFF chain: clamp to the last proto.
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", "https", "https"),
    ],
)
def test_forwarded_proto_right_walk(peer, forwarded_for, forwarded_proto_header, expected):
    assert (
        forwarded_proto(
            peer,
            forwarded_proto_header,
            behind_proxy=True,
            trusted_proxies=TRUSTED,
            forwarded_for=forwarded_for,
        )
        == expected
    )


async def test_login_rate_limit_key_uses_right_walk_ip(pin_env, monkeypatch):
    monkeypatch.setattr(process_settings, "behind_proxy", True)
    monkeypatch.setattr(process_settings, "trusted_proxies", TRUSTED)

    appended = make_request(
        ip="10.0.0.2",
        path="/api/auth/plex/login",
        headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.5, 10.0.0.1"},
    )
    assert (await auth_router.plex_login(appended)).status_code == 307

    direct = make_request(
        ip="198.51.100.7",
        path="/api/auth/plex/login",
        headers={"X-Forwarded-For": "1.2.3.4"},
    )
    assert (await auth_router.plex_login(direct)).status_code == 307

    keys = [key for _, _, key, _ in pin_env.evals]
    assert "ampy3:pin-attempts:203.0.113.5" in keys
    assert "ampy3:pin-attempts:198.51.100.7" in keys
    assert "ampy3:pin-attempts:1.2.3.4" not in keys


def test_cookie_secure_uses_first_untrusted_hop_proto(pin_env, monkeypatch):
    monkeypatch.setattr(process_settings, "app_env", "development")
    monkeypatch.setattr(process_settings, "require_auth", False)
    monkeypatch.setattr(process_settings, "behind_proxy", True)
    monkeypatch.setattr(process_settings, "trusted_proxies", TRUSTED)

    spoofed_https_real_http = make_request(
        ip="10.0.0.2",
        headers={
            "X-Forwarded-For": "9.9.9.9, 203.0.113.5, 10.0.0.1",
            "X-Forwarded-Proto": "https, http, http",
        },
    )
    assert auth_router._cookie_secure(spoofed_https_real_http) is False

    real_https = make_request(
        ip="10.0.0.2",
        headers={
            "X-Forwarded-For": "9.9.9.9, 203.0.113.5, 10.0.0.1",
            "X-Forwarded-Proto": "http, https, http",
        },
    )
    assert auth_router._cookie_secure(real_https) is True

    # Direct untrusted peer still cannot influence the flag.
    untrusted = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.9"),
        headers={"x-forwarded-proto": "https", "x-forwarded-for": "1.2.3.4"},
    )
    assert auth_router._cookie_secure(untrusted) is False
