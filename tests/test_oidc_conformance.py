"""Conformance matrix for the Authlib-backed OIDC implementation.

Pins the semantics of ``src.app.auth.oidc.validate_id_token`` (algorithm
allowlist, aud/azp rules, exp/nbf/iat leeway boundaries, claim-type handling,
issuer normalization, sub/nonce rules) and the Authlib-driven request
mechanics (discovery, token exchange, JWKS, userinfo) through the
``_make_transport`` seam. The token-validation cases are DB-free and need no
network; the transport cases drive real Authlib clients over an in-memory
``httpx.MockTransport``, never a mocked Authlib.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx
import pytest
from joserfc import jwt as jose_jwt
from joserfc.jwk import OctKey, RSAKey

from src.app.auth import oidc

ISSUER = "https://id.example.test"
CLIENT_ID = "ampy3-web"
REDIRECT_URI = "https://ampy3.example.test/api/auth/oidc/callback"
NONCE = "nonce-conformance"
KID = "conformance-key-1"
NOW = 1_700_000_000.0


class _IssuerKeys:
    def __init__(self) -> None:
        self.key = RSAKey.generate_key(2048)

    @property
    def jwks(self) -> dict[str, Any]:
        public = self.key.as_dict(private=False)
        public.update({"kid": KID, "use": "sig"})
        return {"keys": [public]}

    def sign(
        self,
        claims: Mapping[str, Any],
        *,
        alg: str = "RS256",
        key: Any = None,
        kid: str = KID,
    ) -> str:
        header = {"alg": alg, "typ": "JWT"}
        if kid:
            header["kid"] = kid
        return jose_jwt.encode(
            header,
            dict(claims),
            self.key if key is None else key,
            algorithms=[alg],
        )


@pytest.fixture(scope="module")
def issuer_keys() -> _IssuerKeys:
    return _IssuerKeys()


def _doc() -> oidc.OidcDiscoveryDoc:
    return oidc.OidcDiscoveryDoc(
        issuer=ISSUER,
        authorization_endpoint=f"{ISSUER}/authorize",
        token_endpoint=f"{ISSUER}/token",
        jwks_uri=f"{ISSUER}/jwks.json",
        userinfo_endpoint=f"{ISSUER}/userinfo",
        metadata={},
    )


def _claims(**overrides: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "sub-conformance-1",
        "nonce": NONCE,
        "iat": NOW - 5,
        "exp": NOW + 300,
    }
    claims.update(overrides)
    return claims


async def _validate(
    keys: _IssuerKeys,
    token: str,
    *,
    nonce: str = NONCE,
    client_id: str = CLIENT_ID,
    now: float = NOW,
    leeway: float = 60,
) -> dict[str, Any]:
    return await oidc.validate_id_token(
        token,
        _doc(),
        nonce=nonce,
        client_id=client_id,
        now=now,
        leeway=leeway,
        jwks=keys.jwks,
    )


def _b64url_json(value: Mapping[str, Any]) -> str:
    raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unsigned_token(header: Mapping[str, Any], claims: Mapping[str, Any]) -> str:
    return f"{_b64url_json(header)}.{_b64url_json(claims)}."


# --- algorithm allowlist -----------------------------------------------------


async def test_rs256_rs384_rs512_accepted(issuer_keys: _IssuerKeys) -> None:
    for alg in ("RS256", "RS384", "RS512"):
        claims = await _validate(issuer_keys, issuer_keys.sign(_claims(), alg=alg))
        assert claims["sub"] == "sub-conformance-1"


@pytest.mark.parametrize(
    "header",
    [{"alg": "none"}, {"kid": KID, "typ": "JWT"}, {"alg": "HS256", "kid": KID}],
)
async def test_alg_none_missing_and_confusion_rejected(
    issuer_keys: _IssuerKeys, header: dict[str, Any]
) -> None:
    token = _unsigned_token(header, _claims())
    with pytest.raises(oidc.InvalidIdTokenError, match="algorithm"):
        await _validate(issuer_keys, token)


async def test_hs256_alg_confusion_with_public_key_material_rejected(
    issuer_keys: _IssuerKeys,
) -> None:
    oct_key = OctKey.import_key(b"0123456789abcdef0123456789abcdef")
    token = issuer_keys.sign(_claims(), alg="HS256", key=oct_key)
    with pytest.raises(oidc.InvalidIdTokenError, match="algorithm"):
        await _validate(issuer_keys, token)


async def test_ps256_not_in_allowlist_rejected(issuer_keys: _IssuerKeys) -> None:
    token = issuer_keys.sign(_claims(), alg="PS256")
    with pytest.raises(oidc.InvalidIdTokenError, match="algorithm"):
        await _validate(issuer_keys, token)


@pytest.mark.parametrize("bad_alg", [["RS256"], {"alg": "RS256"}, 123, None])
async def test_unhashable_or_non_string_alg_header_fails_closed(
    issuer_keys: _IssuerKeys, bad_alg: Any
) -> None:
    header = _b64url_json({"alg": bad_alg, "kid": KID})
    token = f"{header}.{_b64url_json({})}.fake-signature"
    with pytest.raises(oidc.InvalidIdTokenError):
        await _validate(issuer_keys, token)


# --- nonce -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("claim", "drop"),
    [
        ("wrong-nonce", False),
        (None, True),
        (123, False),
        ("nonce-\u00e9", False),
    ],
)
async def test_nonce_matrix_rejected(issuer_keys: _IssuerKeys, claim: Any, drop: bool) -> None:
    overrides: dict[str, Any] = {"nonce": claim}
    if drop:
        overrides = {"nonce": None}
    claims = _claims(**overrides)
    if drop:
        claims.pop("nonce")
    with pytest.raises(oidc.InvalidIdTokenError, match="nonce"):
        await _validate(issuer_keys, issuer_keys.sign(claims))


@pytest.mark.parametrize("expected", ["", "nonce-\u00e9"])
async def test_non_ascii_or_empty_expected_nonce_rejected(
    issuer_keys: _IssuerKeys, expected: str
) -> None:
    token = issuer_keys.sign(_claims())
    with pytest.raises(oidc.InvalidIdTokenError, match="nonce"):
        await _validate(issuer_keys, token, nonce=expected)


# --- azp / aud ---------------------------------------------------------------


@pytest.mark.parametrize("azp", [None, "", 123])
async def test_present_azp_must_match_even_when_falsy(issuer_keys: _IssuerKeys, azp: Any) -> None:
    # Ampy3's pre-Authlib rule is deliberately stricter than Authlib's
    # default: a present azp must equal the client id, and a non-string azp
    # never does.
    token = issuer_keys.sign(_claims(azp=azp))
    with pytest.raises(oidc.InvalidIdTokenError, match="azp"):
        await _validate(issuer_keys, token)


async def test_single_matching_azp_accepted(issuer_keys: _IssuerKeys) -> None:
    token = issuer_keys.sign(_claims(azp=CLIENT_ID))
    assert (await _validate(issuer_keys, token))["sub"] == "sub-conformance-1"


async def test_duplicate_audiences_require_azp(issuer_keys: _IssuerKeys) -> None:
    duplicate = _claims(aud=[CLIENT_ID, CLIENT_ID])
    with pytest.raises(oidc.InvalidIdTokenError, match="azp"):
        await _validate(issuer_keys, issuer_keys.sign(duplicate))
    token = issuer_keys.sign({**duplicate, "azp": CLIENT_ID})
    assert (await _validate(issuer_keys, token))["sub"] == "sub-conformance-1"


@pytest.mark.parametrize(
    ("aud", "match"),
    [
        ([], "audience"),
        (["ok", 3], "no usable aud"),
        (123, "no usable aud"),
    ],
)
async def test_aud_shape_matrix(issuer_keys: _IssuerKeys, aud: Any, match: str) -> None:
    with pytest.raises(oidc.InvalidIdTokenError, match=match):
        await _validate(issuer_keys, issuer_keys.sign(_claims(aud=aud)))


# --- exp / nbf / iat ---------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        # Deliberate parity change: Authlib/joserfc rejects exp exactly at
        # now - leeway (<=); the former local validator accepted it.
        ({"exp": NOW - 60}, "expired"),
        ({"exp": NOW - 59.999}, None),
        ({"exp": NOW - 60.001}, "expired"),
        ({"nbf": NOW + 60}, None),
        ({"nbf": NOW + 60.001}, "not yet valid"),
        ({"iat": NOW + 60}, None),
        ({"iat": NOW + 60.001}, "issued in the future"),
    ],
)
async def test_leeway_boundaries(
    issuer_keys: _IssuerKeys, overrides: dict[str, Any], match: str | None
) -> None:
    token = issuer_keys.sign(_claims(**overrides))
    if match is None:
        assert (await _validate(issuer_keys, token))["sub"] == "sub-conformance-1"
    else:
        with pytest.raises(oidc.InvalidIdTokenError, match=match):
            await _validate(issuer_keys, token)


@pytest.mark.parametrize("exp", [True, "9999999999", None])
async def test_exp_must_be_numeric_and_present(issuer_keys: _IssuerKeys, exp: Any) -> None:
    claims = _claims(exp=exp)
    if exp is None:
        claims.pop("exp")
    with pytest.raises(oidc.InvalidIdTokenError, match="expired"):
        await _validate(issuer_keys, issuer_keys.sign(claims))


@pytest.mark.parametrize(("claim", "value"), [("nbf", "soon"), ("iat", "now"), ("iat", True)])
async def test_non_numeric_nbf_iat_rejected(
    issuer_keys: _IssuerKeys, claim: str, value: Any
) -> None:
    # Unlike Plogger, Ampy3 rejects non-numeric nbf/iat instead of ignoring
    # them (its pre-Authlib behavior, kept deliberately).
    token = issuer_keys.sign(_claims(**{claim: value}))
    with pytest.raises(oidc.InvalidIdTokenError):
        await _validate(issuer_keys, token)


async def test_iat_is_optional(issuer_keys: _IssuerKeys) -> None:
    claims = _claims()
    claims.pop("iat")
    assert (await _validate(issuer_keys, issuer_keys.sign(claims)))["sub"] == "sub-conformance-1"


# --- iss / sub ---------------------------------------------------------------


async def test_issuer_trailing_slash_is_normalized(issuer_keys: _IssuerKeys) -> None:
    token = issuer_keys.sign(_claims(iss=ISSUER + "/"))
    assert (await _validate(issuer_keys, token))["iss"] == ISSUER + "/"


@pytest.mark.parametrize("iss", ["https://evil.example.test", None, 123])
async def test_issuer_mismatch_rejected(issuer_keys: _IssuerKeys, iss: Any) -> None:
    with pytest.raises(oidc.InvalidIdTokenError, match="issuer"):
        await _validate(issuer_keys, issuer_keys.sign(_claims(iss=iss)))


@pytest.mark.parametrize("sub", [None, "", 123])
async def test_sub_must_be_a_non_empty_string(issuer_keys: _IssuerKeys, sub: Any) -> None:
    with pytest.raises(oidc.InvalidIdTokenError, match="subject"):
        await _validate(issuer_keys, issuer_keys.sign(_claims(sub=sub)))


# --- malformed / signature ---------------------------------------------------


async def test_wrong_key_and_unknown_kid_rejected(issuer_keys: _IssuerKeys) -> None:
    wrong = RSAKey.generate_key(2048)
    for token in (
        issuer_keys.sign(_claims(), key=wrong),
        issuer_keys.sign(_claims(), kid="no-such-key"),
    ):
        with pytest.raises(oidc.InvalidIdTokenError):
            await _validate(issuer_keys, token)


@pytest.mark.parametrize("token", ["", "not-a-jwt", "!!!.payload.sig"])
async def test_malformed_tokens_rejected(issuer_keys: _IssuerKeys, token: str) -> None:
    with pytest.raises(oidc.InvalidIdTokenError):
        await _validate(issuer_keys, token)


# --- Authlib request mechanics over a real mock transport -------------------


def _wire_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[tuple[str, str, dict[str, Any] | None, dict[str, str] | None]]:
    calls: list[tuple[str, str, dict[str, Any] | None, dict[str, str] | None]] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        data = dict(parse_qsl(request.content.decode("utf-8"))) if request.content else None
        headers = dict(request.headers)
        calls.append(
            (
                request.method,
                str(request.url),
                headers if request.method == "GET" else None,
                data if request.method == "POST" else None,
            )
        )
        return handler(request)

    monkeypatch.setattr(oidc, "_make_transport", lambda: httpx.MockTransport(transport_handler))
    return calls


def _metadata(**overrides: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "jwks_uri": f"{ISSUER}/jwks.json",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "id_token_signing_alg_values_supported": ["RS256"],
    }
    metadata.update(overrides)
    return metadata


async def test_discovery_token_jwks_userinfo_drive_real_authlib(
    monkeypatch: pytest.MonkeyPatch, issuer_keys: _IssuerKeys
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return httpx.Response(200, json=_metadata())
        if url == f"{ISSUER}/token":
            return httpx.Response(
                200,
                json={
                    "id_token": "idt",
                    "access_token": "at",
                    "token_type": "Bearer",
                },
            )
        if url == f"{ISSUER}/jwks.json":
            return httpx.Response(200, json=issuer_keys.jwks)
        if url == f"{ISSUER}/userinfo":
            return httpx.Response(200, json={"sub": "sub-conformance-1"})
        return httpx.Response(404, json={"error": "not_found"})

    calls = _wire_transport(monkeypatch, handler)
    doc = await oidc.fetch_discovery(ISSUER + "/")
    assert doc.issuer == ISSUER

    token = await oidc.exchange_code(
        doc,
        code="code-1",
        code_verifier="verifier-1",
        redirect_uri=REDIRECT_URI,
        client_id=CLIENT_ID,
        client_secret="secret-1",
    )
    assert token["access_token"] == "at"
    token_form = calls[-1][3]
    assert token_form == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": REDIRECT_URI,
        "code_verifier": "verifier-1",
        "client_id": CLIENT_ID,
        "client_secret": "secret-1",
    }

    assert await oidc.fetch_jwks(doc) == issuer_keys.jwks
    userinfo = await oidc.fetch_userinfo(doc, "at")
    assert userinfo == {"sub": "sub-conformance-1"}
    userinfo_call = calls[-1]
    assert userinfo_call[0] == "GET"
    assert userinfo_call[2] is not None
    assert userinfo_call[2]["authorization"] == "Bearer at"


async def test_public_client_token_exchange_keeps_client_id_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "at", "token_type": "Bearer"})

    calls = _wire_transport(monkeypatch, handler)
    doc = oidc.OidcDiscoveryDoc(
        issuer=ISSUER,
        authorization_endpoint=f"{ISSUER}/authorize",
        token_endpoint=f"{ISSUER}/token",
        jwks_uri=f"{ISSUER}/jwks.json",
        userinfo_endpoint=f"{ISSUER}/userinfo",
        metadata=_metadata(),
    )
    await oidc.exchange_code(
        doc,
        code="code-1",
        code_verifier="verifier-1",
        redirect_uri=REDIRECT_URI,
        client_id=CLIENT_ID,
        client_secret="",
    )
    assert calls[-1][3] == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": REDIRECT_URI,
        "code_verifier": "verifier-1",
        "client_id": CLIENT_ID,
    }


async def test_token_endpoint_error_key_always_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for payload in ({"error": "invalid_grant"}, {"error": ""}, {"error": None}):
        _wire_transport(
            monkeypatch,
            lambda request, payload=payload: httpx.Response(200, json=payload),
        )
        with pytest.raises(oidc.OidcTokenError):
            await oidc.exchange_code(
                _doc(),
                code="c",
                code_verifier="v",
                redirect_uri=REDIRECT_URI,
                client_id=CLIENT_ID,
                client_secret="",
            )


async def test_token_endpoint_http_error_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for status in (400, 500):
        _wire_transport(
            monkeypatch,
            lambda request, status=status: httpx.Response(status, json={"error": "server_error"}),
        )
        with pytest.raises(oidc.OidcTokenError):
            await oidc.exchange_code(
                _doc(),
                code="c",
                code_verifier="v",
                redirect_uri=REDIRECT_URI,
                client_id=CLIENT_ID,
                client_secret="",
            )


def test_authorize_url_merges_endpoint_query_and_omits_empty_state() -> None:
    doc = oidc.OidcDiscoveryDoc(
        issuer=ISSUER,
        authorization_endpoint=f"{ISSUER}/authorize?prompt=login",
        token_endpoint=f"{ISSUER}/token",
        jwks_uri=f"{ISSUER}/jwks.json",
        userinfo_endpoint=None,
        metadata={},
    )
    url = oidc.build_authorize_url(
        doc,
        client_id=CLIENT_ID,
        redirect_uri=REDIRECT_URI,
        state="",
        nonce="nonce-1",
        challenge="challenge-1",
    )
    assert url.count("?") == 1
    params = parse_qs(urlsplit(url).query, keep_blank_values=True)
    assert params["prompt"] == ["login"]
    assert params["code_challenge_method"] == ["S256"]
    assert "state" not in params


def test_pkce_pair_is_s256_over_32_random_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed = bytes(range(32))
    monkeypatch.setattr(oidc.secrets, "token_bytes", lambda count: fixed)
    verifier, challenge = oidc.new_pkce_pair()
    assert len(verifier) == 43
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected
