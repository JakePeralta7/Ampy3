"""Tests for the optional OIDC single sign-on foundation.

Covers UI-owned settings/config semantics, the state-cookie HMAC key
helper, PKCE, state cookie round-trip/tamper/expiry, discovery validation,
id_token validation (generated RSA keys + fake JWKS), token/userinfo
exchange through the fake HTTP client seam, groups gate, and the synthetic
owner identity helper. No real network calls are made.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from joserfc import jwt as jose_jwt
from joserfc.jwk import OctKey, RSAKey

from src.app.auth import oidc
from src.app.constants import ENV_ONLY_CONFIG_KEYS
from src.app.services import crypto as crypto_mod
from src.app.settings import Settings
from src.app.settings import settings as process_settings

ISSUER = "https://issuer.example.test"
CLIENT_ID = "ampy3-web"
CLIENT_SECRET = "fake-client-secret-for-tests"
REDIRECT_URI = "https://ampy3.example.test/api/auth/oidc/callback"
KID = "fake-issuer-key-1"
NOW = 1_700_000_000.0
SECRET = b"s" * 32

OIDC_KEYS = (
    "oidc_enabled",
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_redirect_uri",
    "oidc_allowed_groups",
)


@pytest.fixture(autouse=True)
def _clean_oidc_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in OIDC_KEYS:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.upper(), raising=False)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _install_http(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        oidc,
        "_make_http_client",
        lambda: httpx.AsyncClient(transport=transport, timeout=10.0),
    )


def _discovery_metadata(**overrides: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "jwks_uri": f"{ISSUER}/jwks.json",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "id_token_signing_alg_values_supported": ["RS256"],
    }
    for key, value in overrides.items():
        if value is _MISSING:
            metadata.pop(key, None)
        else:
            metadata[key] = value
    return metadata


_MISSING = object()


class FakeOidcKeys:
    def __init__(self) -> None:
        self.key = RSAKey.generate_key(2048)
        self.wrong_key = RSAKey.generate_key(2048)

    @property
    def jwks(self) -> dict[str, Any]:
        public = self.key.as_dict(private=False)
        public.update({"kid": KID, "use": "sig"})
        return {"keys": [public]}

    def claims(self, **overrides: Any) -> dict[str, Any]:
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "sub-unit-0001",
            "nonce": "nonce-unit",
            "iat": int(NOW) - 10,
            "exp": int(NOW) + 300,
        }
        claims.update(overrides)
        return claims

    def sign(
        self,
        claims: dict[str, Any],
        *,
        alg: str = "RS256",
        key: Any = None,
        header_kid: str = KID,
    ) -> str:
        header = {"alg": alg, "typ": "JWT"}
        if header_kid:
            header["kid"] = header_kid
        return jose_jwt.encode(
            header,
            claims,
            self.key if key is None else key,
            algorithms=[alg],
        )


@pytest.fixture(scope="module")
def keys() -> FakeOidcKeys:
    return FakeOidcKeys()


@pytest.fixture
def doc() -> oidc.OidcDiscoveryDoc:
    return oidc.OidcDiscoveryDoc(
        issuer=ISSUER,
        authorization_endpoint=f"{ISSUER}/authorize",
        token_endpoint=f"{ISSUER}/token",
        jwks_uri=f"{ISSUER}/jwks.json",
        userinfo_endpoint=f"{ISSUER}/userinfo",
        metadata=_discovery_metadata(),
    )


async def _validate(
    token: str,
    doc: oidc.OidcDiscoveryDoc,
    keys: FakeOidcKeys,
    *,
    nonce: str = "nonce-unit",
    client_id: str = CLIENT_ID,
    now: float = NOW,
    leeway: float = 60,
    jwks: Any = _MISSING,
) -> dict[str, Any]:
    resolved_jwks = keys.jwks if jwks is _MISSING else jwks
    return await oidc.validate_id_token(
        token,
        doc,
        nonce=nonce,
        client_id=client_id,
        now=now,
        leeway=leeway,
        jwks=resolved_jwks,
    )


# --- settings / env-only config matrix ---------------------------------------


class TestOidcSettings:
    def test_defaults_are_disabled_and_blank(self) -> None:
        s = Settings()
        assert s.oidc_enabled is False
        assert s.oidc_issuer_url == ""
        assert s.oidc_client_id == ""
        assert s.oidc_client_secret == ""
        assert s.oidc_redirect_uri == ""
        assert s.oidc_allowed_groups == ""
        assert s.oidc_configured is False

    def test_configured_requires_enabled_and_three_required_values(self) -> None:
        base = {
            "oidc_enabled": True,
            "oidc_issuer_url": ISSUER,
            "oidc_client_id": CLIENT_ID,
            "oidc_redirect_uri": REDIRECT_URI,
        }
        assert Settings(**base).oidc_configured is True
        # Public PKCE client: no client_secret required.
        assert Settings(**base, oidc_client_secret="").oidc_configured is True
        # Disabled overrides everything.
        assert Settings(**{**base, "oidc_enabled": False}).oidc_configured is False
        for missing in ("oidc_issuer_url", "oidc_client_id", "oidc_redirect_uri"):
            partial = {**base, missing: ""}
            assert Settings(**partial).oidc_configured is False
            whitespace = {**base, missing: "   "}
            assert Settings(**whitespace).oidc_configured is False

    def test_string_values_are_stripped_and_blank_equals_unset(self) -> None:
        s = Settings(
            oidc_enabled=True,
            oidc_issuer_url="  https://issuer.example.test/  ",
            oidc_client_id="  ampy3-web ",
            oidc_client_secret=" secret ",
            oidc_redirect_uri=" https://ampy3.example.test/cb ",
            oidc_allowed_groups=" owners , admins ",
        )
        assert s.oidc_issuer_url == "https://issuer.example.test/"
        assert s.oidc_client_id == "ampy3-web"
        assert s.oidc_client_secret == "secret"
        assert s.oidc_redirect_uri == "https://ampy3.example.test/cb"
        assert s.oidc_allowed_groups == "owners , admins"
        # Assignment validation strips too.
        s.oidc_issuer_url = "   "
        assert s.oidc_issuer_url == ""
        assert s.oidc_configured is False

    def test_env_vars_are_not_live_oidc_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # OIDC is UI-owned now: legacy env vars are imported once into the
        # config table at startup, never read live by Settings.
        monkeypatch.setenv("OIDC_ENABLED", "true")
        monkeypatch.setenv("OIDC_ISSUER_URL", f" {ISSUER} ")
        monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setenv("OIDC_REDIRECT_URI", REDIRECT_URI)
        monkeypatch.setenv("OIDC_ALLOWED_GROUPS", "owners,admins")
        s = Settings()
        assert s.oidc_enabled is False
        assert s.oidc_issuer_url == ""
        assert s.oidc_client_id == ""
        assert s.oidc_client_secret == ""
        assert s.oidc_redirect_uri == ""
        assert s.oidc_allowed_groups == ""
        assert s.oidc_configured is False

    def test_oidc_urls_are_validated(self) -> None:
        from pydantic import ValidationError

        base = {
            "oidc_enabled": False,
            "oidc_client_id": CLIENT_ID,
        }
        with pytest.raises(ValidationError):
            Settings(**base, oidc_issuer_url="not-a-url")
        with pytest.raises(ValidationError):
            Settings(**base, oidc_redirect_uri="javascript:alert(1)")
        # Blank equals unset.
        assert Settings(**base, oidc_issuer_url="   ").oidc_issuer_url == ""

    def test_all_six_keys_are_not_env_only(self) -> None:
        assert not (set(OIDC_KEYS) & ENV_ONLY_CONFIG_KEYS)

    def test_db_overrides_set_oidc_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.app.services import crypto as crypto_mod

        master = "k" * 32
        monkeypatch.setattr(process_settings, "secret_key", master)
        crypto_mod.reset_crypto_caches()
        encrypted_secret = crypto_mod.encrypt_token_with_key(CLIENT_SECRET, master)
        try:
            s = Settings(
                secret_key=master,
                oidc_enabled=False,
                oidc_issuer_url="",
                oidc_client_id="",
                oidc_client_secret="",
                oidc_redirect_uri="",
                oidc_allowed_groups="",
            )
            s.load_overrides(
                {
                    "oidc_enabled": "true",
                    "oidc_issuer_url": ISSUER,
                    "oidc_client_id": CLIENT_ID,
                    "oidc_client_secret": encrypted_secret,
                    "oidc_redirect_uri": REDIRECT_URI,
                    "oidc_allowed_groups": "owners",
                }
            )
            assert s.oidc_enabled is True
            assert s.oidc_configured is True
            assert s.oidc_issuer_url == ISSUER
            assert s.oidc_client_id == CLIENT_ID
            assert s.oidc_client_secret == CLIENT_SECRET
            assert s.oidc_redirect_uri == REDIRECT_URI
            assert s.oidc_allowed_groups == "owners"
        finally:
            crypto_mod.reset_crypto_caches()

    def test_oidc_keys_are_user_editable_settings(self) -> None:
        from src.app.constants import sensitive_config_keys
        from src.app.services.settings_service import user_config_keys

        editable = set(user_config_keys())
        assert set(OIDC_KEYS) <= editable
        sensitive = set(sensitive_config_keys())
        assert "oidc_client_secret" in sensitive
        for key in set(OIDC_KEYS) - {"oidc_client_secret"}:
            assert key not in sensitive


# --- crypto key helper -------------------------------------------------------


class TestOidcStateSigningKey:
    def test_key_is_stable_32_bytes_and_domain_separated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(process_settings, "secret_key", "k" * 32)
        monkeypatch.setattr(crypto_mod, "_OIDC_STATE_KEY", None)
        crypto_mod.reset_crypto_caches()
        key1 = crypto_mod.get_oidc_state_signing_key()
        key2 = crypto_mod.get_oidc_state_signing_key()
        assert key1 == key2
        assert len(key1) == 32
        other_keys = {
            crypto_mod.get_session_signing_key(),
            crypto_mod.get_csrf_signing_key(),
            crypto_mod.get_pin_binding_key(),
        }
        assert key1 not in other_keys

    def test_secret_change_rederives_and_reset_keeps_the_same_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(process_settings, "secret_key", "a" * 32)
        monkeypatch.setattr(crypto_mod, "_OIDC_STATE_KEY", None)
        first = crypto_mod.get_oidc_state_signing_key()
        # The cache is keyed by the master secret: another secret can never
        # reuse this context's derived key, even without an explicit reset.
        monkeypatch.setattr(process_settings, "secret_key", "b" * 32)
        second = crypto_mod.get_oidc_state_signing_key()
        assert second != first
        crypto_mod.reset_crypto_caches()
        assert crypto_mod.get_oidc_state_signing_key() == second

    def test_empty_secret_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(process_settings, "secret_key", "")
        monkeypatch.setattr(crypto_mod, "_OIDC_STATE_KEY", None)
        with pytest.raises(RuntimeError):
            crypto_mod.get_oidc_state_signing_key()


# --- PKCE / state cookie / authorize URL -------------------------------------


class TestPkceAndStateCookie:
    def test_pkce_pair_uses_s256(self) -> None:
        verifier, challenge = oidc.new_pkce_pair()
        assert verifier.isascii() and challenge.isascii()
        assert "=" not in verifier and "=" not in challenge
        expected = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        assert challenge == expected
        assert len(verifier) >= 43
        assert oidc.new_pkce_pair() != (verifier, challenge)

    def test_state_cookie_roundtrip(self) -> None:
        payload = {"state": "st", "verifier": "v", "nonce": "n", "next": "/inbox"}
        cookie = oidc.encode_state_cookie(payload, SECRET, now=1000.0)
        decoded = oidc.decode_state_cookie(cookie, SECRET, now=1001.0)
        assert decoded is not None
        assert decoded["state"] == "st"
        assert decoded["verifier"] == "v"
        assert decoded["nonce"] == "n"
        assert decoded["next"] == "/inbox"
        assert decoded["exp"] == 1000 + oidc.STATE_MAX_AGE_SECONDS

    def test_state_cookie_tamper_wrong_key_and_non_ascii(self) -> None:
        cookie = oidc.encode_state_cookie(
            {"state": "st", "verifier": "v", "nonce": "n", "next": "/"}, SECRET, now=1000.0
        )
        assert oidc.decode_state_cookie(cookie[:-2] + "xx", SECRET, now=1001.0) is None
        assert oidc.decode_state_cookie(cookie, b"x" * 32, now=1001.0) is None
        # Non-ASCII signature: coded rejection (None), not TypeError/500.
        assert oidc.decode_state_cookie(cookie[:-2] + "\u00e9\u00e9", SECRET, now=1001.0) is None
        # Tampered encoded body with the original signature is rejected.
        encoded, _, signature = cookie.partition(".")
        tampered_body = _b64url(b'{"exp":999999999,"state":"evil"}')
        assert oidc.decode_state_cookie(f"{tampered_body}.{signature}", SECRET, now=1001.0) is None
        assert oidc.decode_state_cookie(encoded + "é." + signature, SECRET, now=1001.0) is None

    def test_state_cookie_expiry_boundary(self) -> None:
        cookie = oidc.encode_state_cookie({"state": "st"}, SECRET, now=1000.0)
        assert oidc.decode_state_cookie(cookie, SECRET, now=1299.9) is not None
        assert oidc.decode_state_cookie(cookie, SECRET, now=1300.0) is None
        assert oidc.decode_state_cookie(cookie, SECRET, now=1301.0) is None

    def test_state_cookie_malformed(self) -> None:
        assert oidc.decode_state_cookie("", SECRET, now=1000.0) is None
        assert oidc.decode_state_cookie("garbage", SECRET, now=1000.0) is None
        assert oidc.decode_state_cookie(".abc", SECRET, now=1000.0) is None
        assert oidc.decode_state_cookie("abc.", SECRET, now=1000.0) is None
        encoded = _b64url(b"not-json")
        sig = hmac.new(SECRET, b"not-json", hashlib.sha256).hexdigest()
        assert oidc.decode_state_cookie(f"{encoded}.{sig}", SECRET, now=1000.0) is None
        # Non-dict JSON body is rejected even with a valid signature.
        raw = b"[1,2]"
        sig_list = hmac.new(SECRET, raw, hashlib.sha256).hexdigest()
        assert oidc.decode_state_cookie(f"{_b64url(raw)}.{sig_list}", SECRET, now=1000.0) is None

    def test_build_authorize_url(self, doc: oidc.OidcDiscoveryDoc) -> None:
        url = oidc.build_authorize_url(
            doc,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            state="state-1",
            nonce="nonce-1",
            challenge="challenge-1",
        )
        parts = urlsplit(url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ISSUER}/authorize"
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        assert query == {
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "scope": oidc.SCOPES,
            "state": "state-1",
            "nonce": "nonce-1",
            "code_challenge": "challenge-1",
            "code_challenge_method": "S256",
        }


# --- discovery validation matrix ---------------------------------------------


class TestDiscovery:
    async def test_success_and_trailing_slash_normalization(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json=_discovery_metadata())

        _install_http(monkeypatch, handler)
        doc = await oidc.fetch_discovery(ISSUER + "/")
        assert seen == [f"{ISSUER}/.well-known/openid-configuration"]
        assert doc.issuer == ISSUER
        assert doc.authorization_endpoint == f"{ISSUER}/authorize"
        assert doc.token_endpoint == f"{ISSUER}/token"
        assert doc.jwks_uri == f"{ISSUER}/jwks.json"
        assert doc.userinfo_endpoint == f"{ISSUER}/userinfo"

    async def test_userinfo_absent_or_empty_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for override in (_MISSING, "", None):
            _install_http(
                monkeypatch,
                lambda request, override=override: httpx.Response(
                    200, json=_discovery_metadata(userinfo_endpoint=override)
                ),
            )
            doc = await oidc.fetch_discovery(ISSUER)
            assert doc.userinfo_endpoint is None

    async def test_issuer_mismatch_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for bad_issuer in (
            "https://evil-issuer.example.test",
            "https://issuer.example.test/other",
            "",
            None,
        ):
            _install_http(
                monkeypatch,
                lambda request, bad_issuer=bad_issuer: httpx.Response(
                    200, json=_discovery_metadata(issuer=bad_issuer)
                ),
            )
            with pytest.raises(oidc.OidcDiscoveryError):
                await oidc.fetch_discovery(ISSUER)

    @pytest.mark.parametrize(
        "endpoint",
        ["authorization_endpoint", "token_endpoint", "jwks_uri"],
    )
    async def test_required_endpoints_must_be_present_strings(
        self, monkeypatch: pytest.MonkeyPatch, endpoint: str
    ) -> None:
        for bad in (_MISSING, "", None, 123):
            _install_http(
                monkeypatch,
                lambda request, endpoint=endpoint, bad=bad: httpx.Response(
                    200, json=_discovery_metadata(**{endpoint: bad})
                ),
            )
            with pytest.raises(oidc.OidcDiscoveryError):
                await oidc.fetch_discovery(ISSUER)

    @pytest.mark.parametrize(
        ("supported", "ok"),
        [
            (["RS256"], True),
            (["RS384"], True),
            (["RS512"], True),
            (["ES256", "RS512"], True),
            (["ES256", "PS256"], False),
            ([], False),
            (None, False),
            ("RS256", False),
        ],
    )
    async def test_signing_alg_family_validation(
        self, monkeypatch: pytest.MonkeyPatch, supported: Any, ok: bool
    ) -> None:
        payload = _discovery_metadata(id_token_signing_alg_values_supported=supported)
        _install_http(monkeypatch, lambda request: httpx.Response(200, json=payload))
        if ok:
            doc = await oidc.fetch_discovery(ISSUER)
            assert doc.issuer == ISSUER
        else:
            with pytest.raises(oidc.OidcDiscoveryError):
                await oidc.fetch_discovery(ISSUER)

    async def test_alg_key_absent_from_discovery_is_allowed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        payload = _discovery_metadata(id_token_signing_alg_values_supported=_MISSING)
        _install_http(monkeypatch, lambda request: httpx.Response(200, json=payload))
        doc = await oidc.fetch_discovery(ISSUER)
        assert doc.issuer == ISSUER

    async def test_http_and_json_failures_raise_discovery_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        responses = [
            httpx.Response(500, text="boom"),
            httpx.Response(200, content=b"not json"),
            httpx.Response(200, json=["not", "an", "object"]),
        ]
        for response in responses:
            _install_http(monkeypatch, lambda request, response=response: response)
            with pytest.raises(oidc.OidcDiscoveryError):
                await oidc.fetch_discovery(ISSUER)

    async def test_missing_httpx_fails_coded_not_import_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "httpx", None)
        with pytest.raises(oidc.OidcDiscoveryError):
            await oidc.fetch_discovery(ISSUER)
        with pytest.raises(oidc.OidcTokenError):
            await oidc.fetch_jwks(
                oidc.OidcDiscoveryDoc(
                    issuer=ISSUER,
                    authorization_endpoint=f"{ISSUER}/authorize",
                    token_endpoint=f"{ISSUER}/token",
                    jwks_uri=f"{ISSUER}/jwks.json",
                    userinfo_endpoint=None,
                    metadata=_discovery_metadata(),
                )
            )
        with pytest.raises(oidc.OidcTokenError):
            await oidc.exchange_code(
                oidc.OidcDiscoveryDoc(
                    issuer=ISSUER,
                    authorization_endpoint=f"{ISSUER}/authorize",
                    token_endpoint=f"{ISSUER}/token",
                    jwks_uri=f"{ISSUER}/jwks.json",
                    userinfo_endpoint=None,
                    metadata=_discovery_metadata(),
                ),
                code="c",
                code_verifier="v",
                redirect_uri=REDIRECT_URI,
                client_id=CLIENT_ID,
                client_secret="",
            )


# --- id_token validation -----------------------------------------------------


class TestValidateIdToken:
    async def test_success_all_allowed_algorithms(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        for alg in ("RS256", "RS384", "RS512"):
            token = keys.sign(keys.claims(), alg=alg)
            claims = await _validate(token, doc, keys)
            assert claims["sub"] == "sub-unit-0001"
            assert claims["nonce"] == "nonce-unit"

    async def test_accepts_aud_list_with_matching_azp(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        token = keys.sign(keys.claims(aud=["other", CLIENT_ID], azp=CLIENT_ID), alg="RS384")
        claims = await _validate(token, doc, keys)
        assert claims["sub"] == "sub-unit-0001"
        # Single audience with matching azp also accepted.
        token_single_azp = keys.sign(keys.claims(azp=CLIENT_ID))
        assert (await _validate(token_single_azp, doc, keys))["sub"] == "sub-unit-0001"

    async def test_issuer_trailing_slash_is_normalized(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        token = keys.sign(keys.claims(iss=ISSUER + "/"))
        assert (await _validate(token, doc, keys))["sub"] == "sub-unit-0001"

    @pytest.mark.parametrize(
        "claims_overrides",
        [
            {"azp": "other"},
            {"azp": None},
        ],
    )
    async def test_multi_audience_requires_matching_azp(
        self,
        doc: oidc.OidcDiscoveryDoc,
        keys: FakeOidcKeys,
        claims_overrides: dict[str, Any],
    ) -> None:
        token = keys.sign(keys.claims(aud=[CLIENT_ID, "other"], **claims_overrides))
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token, doc, keys)

    @pytest.mark.parametrize(
        "claims_overrides",
        [
            {"iss": "https://evil-issuer.example.test"},
            {"iss": None},
            {"aud": "some-other-client"},
            {"aud": []},
            {"aud": 5},
            {"azp": "other"},
            {"azp": None},
            {"exp": int(NOW) - 3600},
            {"exp": int(NOW) - 61, "leeway": 60},
            {"exp": None},
            {"exp": True},
            {"nbf": int(NOW) + 3600},
            {"nbf": int(NOW) + 61},
            {"nbf": "soon"},
            {"iat": int(NOW) + 3600},
            {"iat": int(NOW) + 61},
            {"iat": "now"},
            {"sub": None},
            {"sub": ""},
            {"sub": 123},
            {"nonce": "not-the-sent-nonce"},
            {"nonce": None},
            {"nonce": "nonce-\u00e9"},
        ],
    )
    async def test_each_claim_failure_rejected(
        self,
        doc: oidc.OidcDiscoveryDoc,
        keys: FakeOidcKeys,
        claims_overrides: dict[str, Any],
    ) -> None:
        overrides = dict(claims_overrides)
        leeway = float(overrides.pop("leeway", 60))
        token = keys.sign(keys.claims(**overrides))
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token, doc, keys, leeway=leeway)

    async def test_leeway_boundaries_and_custom_leeway(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        # exp exactly 60s in the past is still accepted at default leeway.
        token = keys.sign(keys.claims(exp=int(NOW) - 60))
        assert (await _validate(token, doc, keys))["sub"] == "sub-unit-0001"
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token, doc, keys, leeway=0)
        # nbf up to +60s future and iat up to +60s future accepted.
        nbf_token = keys.sign(keys.claims(nbf=int(NOW) + 60))
        assert (await _validate(nbf_token, doc, keys))["sub"] == "sub-unit-0001"
        iat_token = keys.sign(keys.claims(iat=int(NOW) + 60))
        assert (await _validate(iat_token, doc, keys))["sub"] == "sub-unit-0001"

    async def test_malformed_and_signature_failures(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        bad_tokens = [
            "",
            "not-a-jwt",
            "!!!.payload.sig",
            f"{_b64url(b'not-json')}.payload.sig",
            f"{_b64url(b'[1]')}.payload.sig",
            keys.sign(keys.claims(), key=keys.wrong_key),
            keys.sign(keys.claims(), header_kid="no-such-key"),
            keys.sign(keys.claims(), alg="RS256", key=keys.wrong_key, header_kid=KID),
            keys.sign(keys.claims(), alg="PS256"),
        ]
        for token in bad_tokens:
            with pytest.raises(oidc.InvalidIdTokenError):
                await _validate(token, doc, keys)

    async def test_non_string_unhashable_alg_header_rejected_as_invalid_id_token(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        # Attacker-controlled JSON header with a list/dict/non-string alg
        # must fail closed as InvalidIdTokenError, never leak TypeError
        # ("unhashable type") into a 500. Rejected before signature decode.
        for bad_alg in (["RS256"], {"alg": "RS256"}, 123, None):
            header = _b64url(json.dumps({"alg": bad_alg, "kid": KID}).encode("utf-8"))
            token = f"{header}.{_b64url(b'{}')}.fake-signature"
            with pytest.raises(oidc.InvalidIdTokenError):
                await _validate(token, doc, keys)

    async def test_hs256_rejected(self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys) -> None:
        oct_key = OctKey.import_key(b"0123456789abcdef0123456789abcdef")
        token = keys.sign(keys.claims(), alg="HS256", key=oct_key)
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token, doc, keys)

    async def test_non_ascii_expected_nonce_rejected(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys
    ) -> None:
        token = keys.sign(keys.claims(nonce="nonce-\u00e9"))
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token, doc, keys, nonce="nonce-\u00e9")
        token2 = keys.sign(keys.claims(nonce="nonce-unit"))
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token2, doc, keys, nonce="")
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(token2, doc, keys, nonce="nonce-\u00e9")

    async def test_fetches_jwks_from_discovery_when_not_supplied(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json=keys.jwks)

        _install_http(monkeypatch, handler)
        token = keys.sign(keys.claims())
        claims = await oidc.validate_id_token(
            token, doc, nonce="nonce-unit", client_id=CLIENT_ID, now=NOW
        )
        assert claims["sub"] == "sub-unit-0001"
        assert seen == [doc.jwks_uri]


# --- exchange / JWKS / userinfo via fake HTTP seam ---------------------------


class TestExchangeAndUserinfo:
    async def test_exchange_code_sends_client_secret_post_when_set(
        self, doc: oidc.OidcDiscoveryDoc, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: list[dict[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "POST"
            assert str(request.url) == doc.token_endpoint
            form = {
                key: values[0] for key, values in parse_qs(request.content.decode("utf-8")).items()
            }
            captured.append(form)
            return httpx.Response(
                200, json={"access_token": "at", "id_token": "idt", "token_type": "Bearer"}
            )

        _install_http(monkeypatch, handler)
        result = await oidc.exchange_code(
            doc,
            code="code-1",
            code_verifier="verifier-1",
            redirect_uri=REDIRECT_URI,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
        )
        assert result["access_token"] == "at"
        assert captured == [
            {
                "grant_type": "authorization_code",
                "code": "code-1",
                "redirect_uri": REDIRECT_URI,
                "client_id": CLIENT_ID,
                "code_verifier": "verifier-1",
                "client_secret": CLIENT_SECRET,
            }
        ]

    async def test_exchange_code_omits_secret_for_public_pkce_client(
        self, doc: oidc.OidcDiscoveryDoc, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: list[dict[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(
                {
                    key: values[0]
                    for key, values in parse_qs(request.content.decode("utf-8")).items()
                }
            )
            return httpx.Response(200, json={"id_token": "idt"})

        _install_http(monkeypatch, handler)
        await oidc.exchange_code(
            doc,
            code="code-1",
            code_verifier="verifier-1",
            redirect_uri=REDIRECT_URI,
            client_id=CLIENT_ID,
            client_secret="",
        )
        assert "client_secret" not in captured[0]

    async def test_exchange_code_failures_raise_token_error(
        self, doc: oidc.OidcDiscoveryDoc, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        responses = [
            httpx.Response(400, json={"error": "invalid_grant"}),
            httpx.Response(200, json={"error": "invalid_grant"}),
            httpx.Response(200, json=["not", "object"]),
            httpx.Response(200, content=b"not json"),
        ]
        for response in responses:
            _install_http(monkeypatch, lambda request, response=response: response)
            with pytest.raises(oidc.OidcTokenError):
                await oidc.exchange_code(
                    doc,
                    code="c",
                    code_verifier="v",
                    redirect_uri=REDIRECT_URI,
                    client_id=CLIENT_ID,
                    client_secret="",
                )

    async def test_fetch_jwks_success_and_failures(
        self, doc: oidc.OidcDiscoveryDoc, keys: FakeOidcKeys, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_http(monkeypatch, lambda request: httpx.Response(200, json=keys.jwks))
        assert await oidc.fetch_jwks(doc) == keys.jwks

        for response in (
            httpx.Response(500, text="boom"),
            httpx.Response(200, json={"keys": []}),
            httpx.Response(200, json={"keys": "nope"}),
            httpx.Response(200, json={"no_keys": []}),
            httpx.Response(200, json=[]),
        ):
            _install_http(monkeypatch, lambda request, response=response: response)
            with pytest.raises(oidc.OidcTokenError):
                await oidc.fetch_jwks(doc)

    async def test_fetch_userinfo_sends_bearer_and_fails_closed(
        self, doc: oidc.OidcDiscoveryDoc, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen_auth: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_auth.append(request.headers.get("authorization"))
            return httpx.Response(200, json={"sub": "sub-unit-0001", "email": "a@example.test"})

        _install_http(monkeypatch, handler)
        claims = await oidc.fetch_userinfo(doc, "access-1")
        assert claims["email"] == "a@example.test"
        assert seen_auth == ["Bearer access-1"]

        no_userinfo = oidc.OidcDiscoveryDoc(
            issuer=doc.issuer,
            authorization_endpoint=doc.authorization_endpoint,
            token_endpoint=doc.token_endpoint,
            jwks_uri=doc.jwks_uri,
            userinfo_endpoint=None,
            metadata=doc.metadata,
        )
        with pytest.raises(oidc.OidcTokenError):
            await oidc.fetch_userinfo(no_userinfo, "access-1")

        _install_http(monkeypatch, lambda request: httpx.Response(401, json={"error": "bad"}))
        with pytest.raises(oidc.OidcTokenError):
            await oidc.fetch_userinfo(doc, "access-1")

    async def test_merge_userinfo_merges_without_overriding_id_token(
        self, doc: oidc.OidcDiscoveryDoc, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "sub": "sub-unit-0001",
                    "name": "Userinfo Name",
                    "email": "userinfo@example.test",
                    "groups": ["owners"],
                },
            )

        _install_http(monkeypatch, handler)
        claims = {
            "sub": "sub-unit-0001",
            "name": "IdToken Name",
            "nonce": "n",
        }
        merged = await oidc.merge_userinfo(doc, claims, "access-1")
        assert merged["name"] == "IdToken Name"
        assert merged["email"] == "userinfo@example.test"
        assert merged["nonce"] == "n"
        # Groups are never merged from userinfo: the gate is id_token-only.
        assert "groups" not in merged

    async def test_merge_userinfo_disabled_or_no_access_token_is_noop(
        self, doc: oidc.OidcDiscoveryDoc
    ) -> None:
        claims = {"sub": "sub-unit-0001"}
        no_userinfo = oidc.OidcDiscoveryDoc(
            issuer=doc.issuer,
            authorization_endpoint=doc.authorization_endpoint,
            token_endpoint=doc.token_endpoint,
            jwks_uri=doc.jwks_uri,
            userinfo_endpoint=None,
            metadata=doc.metadata,
        )
        assert await oidc.merge_userinfo(no_userinfo, claims, "access") == claims
        assert await oidc.merge_userinfo(doc, claims, None) == claims
        assert await oidc.merge_userinfo(doc, claims, "") == claims

    async def test_merge_userinfo_sub_mismatch_and_fetch_failure_fail_closed(
        self, doc: oidc.OidcDiscoveryDoc, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_http(
            monkeypatch,
            lambda request: httpx.Response(
                200, json={"sub": "sub-other-9999", "email": "x@example.test"}
            ),
        )
        with pytest.raises(oidc.OidcTokenError):
            await oidc.merge_userinfo(doc, {"sub": "sub-unit-0001"}, "access-1")

        _install_http(monkeypatch, lambda request: httpx.Response(500, text="boom"))
        with pytest.raises(oidc.OidcTokenError):
            await oidc.merge_userinfo(doc, {"sub": "sub-unit-0001"}, "access-1")


# --- allowed groups + owner identity -----------------------------------------


class TestGroupsAndOwnerIdentity:
    def test_blank_allowlist_allows_any_subject(self) -> None:
        for allowed in ("", "   ", " , ", None, []):
            assert oidc.groups_allowed({}, allowed) is True
            assert oidc.groups_allowed({"groups": ["anything"]}, allowed) is True

    def test_groups_claim_is_list_of_strings_only(self) -> None:
        claims = {"groups": ["owners", "admins"]}
        assert oidc.groups_allowed(claims, "owners") is True
        assert oidc.groups_allowed(claims, " owners , devs ") is True
        assert oidc.groups_allowed(claims, ["admins"]) is True
        assert oidc.groups_allowed(claims, "devs") is False
        # Missing / wrong type / mixed list are treated as empty (denied).
        assert oidc.groups_allowed({}, "owners") is False
        assert oidc.groups_allowed({"groups": "owners"}, "owners") is False
        assert oidc.groups_allowed({"groups": None}, "owners") is False
        assert oidc.groups_allowed({"groups": ["owners", 1]}, "owners") is False
        assert oidc.groups_allowed({"groups": []}, "owners") is False

    def test_oidc_owner_identity_is_deterministic_and_domain_separated(self) -> None:
        expected = "oidc:" + hashlib.sha256(f"{ISSUER}\x00sub-unit-0001".encode()).hexdigest()[:32]
        identity = oidc.oidc_owner_identity(ISSUER, "sub-unit-0001")
        assert identity == expected
        assert identity == oidc.oidc_owner_identity(ISSUER, "sub-unit-0001")
        assert identity.startswith("oidc:")
        assert len(identity) == len("oidc:") + 32
        assert identity != oidc.oidc_owner_identity(ISSUER, "sub-other-0002")
        assert identity != oidc.oidc_owner_identity("https://other.example.test", "sub-unit-0001")
        # NUL delimiter avoids concatenation ambiguity.
        assert oidc.oidc_owner_identity("ab", "c") != oidc.oidc_owner_identity("a", "bc")

    def test_module_has_no_fastapi_import(self) -> None:
        from pathlib import Path

        source = Path(oidc.__file__).read_text(encoding="utf-8")
        assert "fastapi" not in source.lower()
