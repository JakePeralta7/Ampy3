"""OpenID Connect authorization-code client for the single-owner sign-in.

Authlib owns the OIDC protocol mechanics: discovery metadata loading, PKCE
S256 challenge derivation, authorization-URL parameter encoding, the token
exchange, JWKS retrieval and id_token signature/claim validation. This
module keeps only the app policy around them: the HMAC-signed state cookie,
issuer pinning, the discovery endpoint/algorithm allowlist, the groups gate
and the synthetic owner identity.

No web-framework types are imported here (routes/cookies live in the API
layer), and every outbound provider call goes through the client factory the
tests replace with an in-memory transport. Optional OIDC is configured
through UI-owned runtime settings in the config table (see
``app.settings`` / ``LEGACY_ENV_IMPORT_KEYS``); when disabled it makes
zero outbound calls.

Security posture:

- Discovery is fetched from the configured issuer and its issuer claim
  must match before any endpoint is trusted; required endpoints and the
  RS256/RS384/RS512 signing-algorithm allowlist are validated.
- PKCE is always S256; the signed state cookie binds the callback to the
  browser that started the flow (HMAC-SHA256, 5-minute expiry).
- id_tokens are verified against the issuer JWKS by Authlib under the
  RS256-family allowlist, then iss/aud/azp/exp/nbf/iat/sub/nonce are
  checked (with a bounded clock-skew leeway).
- Userinfo, when advertised, is fetched and merged display-only without
  overriding id_token claims; failures fail closed and a subject mismatch
  is rejected. The allowed-groups gate reads id_token claims only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import httpx
from authlib.integrations.base_client.async_openid import AsyncOpenIDMixin
from authlib.integrations.httpx_client import AsyncOAuth2Client, OAuthError
from authlib.oauth2.rfc6749.parameters import prepare_grant_uri
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core import CodeIDToken
from joserfc.errors import (
    BadSignatureError,
    ClaimError,
    DecodeError,
    ExpiredTokenError,
    InvalidClaimError,
    InvalidKeyIdError,
    InvalidPayloadError,
    JoseError,
    MissingAlgorithmError,
    UnsupportedAlgorithmError,
)

from app.core.tls import tls_verify

OIDC_STATE_COOKIE = "ampy3_oidc_state"
STATE_MAX_AGE_SECONDS = 300
SCOPES = "openid profile email"
ALLOWED_ID_TOKEN_ALGS = frozenset({"RS256", "RS384", "RS512"})
_CLAIM_LEEWAY_SECONDS = 60.0
_HTTP_TIMEOUT_SECONDS = 10.0

_INJECTED_NOW: ContextVar[float | None] = ContextVar("ampy3_oidc_now", default=None)


class OidcError(Exception):
    """The provider flow failed; fail closed."""


class OidcDiscoveryError(OidcError):
    """The discovery document could not be fetched or trusted."""


class OidcTokenError(OidcError):
    """The token/userinfo exchange failed."""


class InvalidIdTokenError(OidcError):
    """An id_token failed signature or claims validation."""


@dataclass(frozen=True)
class OidcDiscoveryDoc:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None
    metadata: dict[str, Any]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_pkce_pair() -> tuple[str, str]:
    """A PKCE (verifier, S256 challenge) pair."""
    verifier = _b64url(secrets.token_bytes(32))
    return verifier, create_s256_code_challenge(verifier)


def encode_state_cookie(payload: Mapping[str, str], secret: bytes, *, now: float) -> str:
    """Sign a state-cookie payload (state, verifier, nonce, next) with exp."""
    body: dict[str, Any] = {**payload, "exp": int(now) + STATE_MAX_AGE_SECONDS}
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    return f"{_b64url(raw)}.{signature}"


def decode_state_cookie(value: str, secret: bytes, *, now: float) -> dict[str, Any] | None:
    """Verify signature and expiry; None for any malformed/expired cookie."""
    encoded, separator, signature = value.partition(".")
    if not separator or not encoded or not signature:
        return None
    try:
        raw = _b64url_decode(encoded)
    except ValueError:
        return None
    expected = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    # Non-ASCII signature: coded rejection (None), not the TypeError
    # compare_digest raises on non-ASCII str. Expected hex is always ASCII,
    # so the constant-time compare runs for legitimate input.
    if not signature.isascii() or not hmac.compare_digest(signature, expected):
        return None
    try:
        body: Any = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    exp = body.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool) or now >= exp:
        return None
    return body


class _SessionProxy:
    """Non-closing async context manager for Authlib's session protocol."""

    def __init__(self, client: _Ampy3OidcClient) -> None:
        self._client = client

    async def __aenter__(self) -> _Ampy3OidcClient:
        return self._client

    async def __aexit__(self, *args: object) -> None:
        return None


class _Ampy3IdToken(CodeIDToken):
    """Authlib ID-token claims with Ampy3's documented semantics.

    Ampy3 does not require ``iat``, rejects non-numeric ``nbf``/``iat`` (the
    Authlib/joserfc default), and keeps the nonce comparison constant-time
    and ASCII-only.
    """

    ESSENTIAL_CLAIMS = ["iss", "sub", "aud", "exp"]

    def validate(self, now: float | None = None, leeway: float = 0) -> None:
        injected = _INJECTED_NOW.get()
        if now is None and injected is not None:
            now = injected
        super().validate(now=now, leeway=leeway)

    def validate_azp(self) -> None:
        # Ampy3 keeps its stricter pre-Authlib rule: a present azp (even a
        # falsy one) must equal the client id, and multiple audiences always
        # require one. Authlib alone skips a falsy azp.
        aud = self.get("aud")
        if isinstance(aud, str):
            audiences = [aud]
        elif isinstance(aud, list):
            audiences = aud
        else:
            audiences = []
        if (len(audiences) > 1 or "azp" in self) and self.get("azp") != self.params.get(
            "client_id"
        ):
            raise InvalidClaimError("azp")

    def validate_nonce(self) -> None:
        expected = self.params.get("nonce")
        claim = self.get("nonce")
        if (
            not isinstance(expected, str)
            or not expected
            or not expected.isascii()
            or not isinstance(claim, str)
            or not claim.isascii()
            or not hmac.compare_digest(claim, expected)
        ):
            raise InvalidClaimError("nonce")


class _Ampy3OidcClient(AsyncOpenIDMixin, AsyncOAuth2Client):
    """Authlib async OIDC client fed by app-owned metadata and transport."""

    def __init__(
        self,
        *,
        server_metadata: Mapping[str, Any] | None = None,
        server_metadata_url: str | None = None,
        **kwargs: Any,
    ) -> None:
        self._server_metadata_url = server_metadata_url
        self.server_metadata: dict[str, Any] = dict(server_metadata or {})
        super().__init__(**kwargs)

    async def load_server_metadata(self) -> dict[str, Any]:
        if self._server_metadata_url and "_loaded_at" not in self.server_metadata:
            resp = await self.request("GET", self._server_metadata_url, withhold_token=True)
            resp.raise_for_status()
            metadata = resp.json()
            if not isinstance(metadata, dict):
                raise OidcDiscoveryError("discovery document is not a JSON object")
            self.server_metadata.update(metadata)
            self.server_metadata["_loaded_at"] = time.time()
        return self.server_metadata

    def _get_session(self) -> _SessionProxy:
        return _SessionProxy(self)

    async def fetch_jwk_set(self, force: bool = False) -> dict[str, Any]:
        # The JWKS for this flow was already fetched by fetch_jwks; an
        # unknown kid fails validation instead of a second network fetch
        # (key rotation is picked up on the next login anyway).
        jwk_set = self.server_metadata.get("jwks")
        if jwk_set is not None:
            return jwk_set
        return await super().fetch_jwk_set(force=force)


def _make_transport() -> httpx.AsyncBaseTransport | None:
    """Provider transport (test seam: monkeypatched to an httpx.MockTransport)."""
    return None


def _make_client(
    *,
    server_metadata: Mapping[str, Any] | None = None,
    server_metadata_url: str | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
    jwks: Mapping[str, Any] | None = None,
    token: Mapping[str, Any] | None = None,
) -> _Ampy3OidcClient:
    metadata = dict(server_metadata or {})
    if jwks is not None:
        metadata["jwks"] = dict(jwks)
    return _Ampy3OidcClient(
        server_metadata=metadata,
        server_metadata_url=server_metadata_url,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        code_challenge_method="S256",
        token_endpoint_auth_method=("client_secret_post" if client_secret else "none"),
        token=dict(token) if token is not None else None,
        transport=_make_transport(),
        timeout=_HTTP_TIMEOUT_SECONDS,
        verify=tls_verify(),
    )


def _doc_metadata(doc: OidcDiscoveryDoc) -> dict[str, Any]:
    metadata = dict(doc.metadata)
    metadata.update(
        {
            "issuer": doc.issuer,
            "authorization_endpoint": doc.authorization_endpoint,
            "token_endpoint": doc.token_endpoint,
            "jwks_uri": doc.jwks_uri,
        }
    )
    if doc.userinfo_endpoint is not None:
        metadata["userinfo_endpoint"] = doc.userinfo_endpoint
    else:
        metadata.pop("userinfo_endpoint", None)
    return metadata


async def fetch_discovery(issuer_url: str) -> OidcDiscoveryDoc:
    """Fetch and issuer-validate the discovery document.

    No caching: each login/callback fetches fresh documents and keys, so
    rotation and test isolation need no invalidation logic. Login volume is
    human-paced, so this is not a load concern.
    """
    issuer = issuer_url.rstrip("/")
    url = f"{issuer}/.well-known/openid-configuration"
    try:
        async with _make_client(server_metadata_url=url) as client:
            metadata = await client.load_server_metadata()
    except OidcDiscoveryError:
        raise
    except (httpx.HTTPError, OAuthError, ValueError, TypeError, KeyError) as exc:
        raise OidcDiscoveryError(f"request to {url} failed: {exc}") from exc
    doc_issuer = metadata.get("issuer")
    if not isinstance(doc_issuer, str) or doc_issuer.rstrip("/") != issuer:
        raise OidcDiscoveryError("discovery issuer does not match the configured issuer")
    endpoints: dict[str, str] = {}
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        value = metadata.get(key)
        if not isinstance(value, str) or not value:
            raise OidcDiscoveryError(f"discovery document is missing {key}")
        endpoints[key] = value
    userinfo = metadata.get("userinfo_endpoint")
    if "id_token_signing_alg_values_supported" in metadata:
        supported = metadata.get("id_token_signing_alg_values_supported")
        if not isinstance(supported, list) or not any(
            isinstance(alg, str) and alg in ALLOWED_ID_TOKEN_ALGS for alg in supported
        ):
            raise OidcDiscoveryError("discovery offers no allowed id_token signing algorithm")
    return OidcDiscoveryDoc(
        issuer=doc_issuer.rstrip("/"),
        authorization_endpoint=endpoints["authorization_endpoint"],
        token_endpoint=endpoints["token_endpoint"],
        jwks_uri=endpoints["jwks_uri"],
        userinfo_endpoint=userinfo if isinstance(userinfo, str) and userinfo else None,
        metadata=metadata,
    )


def build_authorize_url(
    doc: OidcDiscoveryDoc,
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    challenge: str,
) -> str:
    """Build the authorization request URL with Authlib's grant encoder."""
    return prepare_grant_uri(
        doc.authorization_endpoint,
        client_id=client_id,
        response_type="code",
        redirect_uri=redirect_uri,
        scope=SCOPES,
        state=state,
        nonce=nonce,
        code_challenge=challenge,
        code_challenge_method="S256",
    )


def _raise_on_token_http_error(response: httpx.Response) -> httpx.Response:
    if response.status_code >= 400:
        response.raise_for_status()
    return response


async def exchange_code(
    doc: OidcDiscoveryDoc,
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str,
) -> dict[str, Any]:
    """Exchange the authorization code (client secret stays server-side)."""
    try:
        async with _make_client(
            server_metadata=_doc_metadata(doc),
            client_id=client_id,
            client_secret=client_secret or None,
            redirect_uri=redirect_uri,
        ) as client:
            client.register_compliance_hook("access_token_response", _raise_on_token_http_error)
            token = await client.fetch_token(
                doc.token_endpoint,
                grant_type="authorization_code",
                code=code,
                code_verifier=code_verifier,
                redirect_uri=redirect_uri,
            )
    except OAuthError as exc:
        raise OidcTokenError("token endpoint returned an error response") from exc
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise OidcTokenError(f"token exchange failed: {exc}") from exc
    return dict(token)


async def fetch_jwks(doc: OidcDiscoveryDoc) -> dict[str, Any]:
    """Fetch the issuer JWKS document named by discovery."""
    try:
        async with _make_client(server_metadata=_doc_metadata(doc)) as client:
            jwks = await client.fetch_jwk_set()
    except (httpx.HTTPError, OAuthError, ValueError, TypeError, KeyError) as exc:
        raise OidcTokenError(f"JWKS request failed: {exc}") from exc
    if not isinstance(jwks, Mapping) or not isinstance(jwks.get("keys"), list) or not jwks["keys"]:
        raise OidcTokenError("JWKS document has no keys")
    return dict(jwks)


async def fetch_userinfo(doc: OidcDiscoveryDoc, access_token: str) -> dict[str, Any]:
    """Fetch userinfo claims with the access token (display data only)."""
    if doc.userinfo_endpoint is None:
        raise OidcTokenError("provider has no userinfo endpoint")
    try:
        async with _make_client(
            server_metadata=_doc_metadata(doc),
            token={"access_token": access_token, "token_type": "Bearer"},
        ) as client:
            userinfo = await client.userinfo()
    except (httpx.HTTPError, OAuthError, ValueError, TypeError, KeyError) as exc:
        raise OidcTokenError(f"userinfo request failed: {exc}") from exc
    return dict(userinfo)


async def merge_userinfo(
    doc: OidcDiscoveryDoc,
    claims: Mapping[str, Any],
    access_token: str | None,
) -> dict[str, Any]:
    """Fetch userinfo when advertised and merge non-authoritative claims.

    id_token claims always win (``setdefault``). A fetch failure raises
    OidcTokenError (caller fails closed). The userinfo ``sub``, when
    present, must match the id_token subject. ``groups`` is never taken
    from userinfo: the allowed-groups gate reads validated id_token claims
    only.
    """
    merged: dict[str, Any] = dict(claims)
    if doc.userinfo_endpoint is None:
        return merged
    if not isinstance(access_token, str) or not access_token:
        return merged
    userinfo = await fetch_userinfo(doc, access_token)
    userinfo_sub = userinfo.get("sub")
    if userinfo_sub is not None and userinfo_sub != claims.get("sub"):
        raise OidcTokenError("userinfo subject does not match id_token subject")
    for key, value in userinfo.items():
        if key == "groups":
            continue
        merged.setdefault(key, value)
    return merged


def _check_id_token_header(token: str) -> None:
    header_segment, separator, _rest = token.partition(".")
    if not separator or not header_segment:
        raise InvalidIdTokenError("malformed id_token")
    try:
        header: Any = json.loads(_b64url_decode(header_segment))
    except ValueError as exc:
        raise InvalidIdTokenError("malformed id_token header") from exc
    if not isinstance(header, dict):
        raise InvalidIdTokenError("malformed id_token header")
    alg = header.get("alg")
    # isinstance guards against attacker-shaped JSON headers (list/dict/None
    # alg), which would otherwise raise TypeError from the set membership.
    if not isinstance(alg, str) or alg not in ALLOWED_ID_TOKEN_ALGS:
        raise InvalidIdTokenError("id_token algorithm is not allowed")


def _issuer_matches(expected: str) -> Any:
    def validate(claims: Mapping[str, Any], value: Any) -> bool:
        return isinstance(value, str) and value.rstrip("/") == expected.rstrip("/")

    return validate


def _non_empty_string(claims: Mapping[str, Any], value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _claims_options(issuer: str, client_id: str) -> dict[str, Any]:
    return {
        "iss": {"validate": _issuer_matches(issuer)},
        "aud": {"values": [client_id]},
        "sub": {"validate": _non_empty_string},
    }


def _as_invalid_id_token(exc: BaseException) -> InvalidIdTokenError:
    if isinstance(exc, ExpiredTokenError):
        return InvalidIdTokenError("id_token is expired or has no exp")
    if isinstance(exc, ClaimError):
        claim = exc.claim
        if claim == "exp":
            return InvalidIdTokenError("id_token is expired or has no exp")
        if claim == "iss":
            return InvalidIdTokenError("id_token issuer mismatch")
        if claim == "aud":
            if "array of StringOrURI" in exc.description:
                return InvalidIdTokenError("id_token has no usable aud claim")
            return InvalidIdTokenError("id_token audience mismatch")
        if claim == "azp":
            return InvalidIdTokenError("id_token azp mismatch")
        if claim == "nbf":
            return InvalidIdTokenError("id_token is not yet valid")
        if claim == "iat":
            return InvalidIdTokenError("id_token was issued in the future")
        if claim == "nonce":
            return InvalidIdTokenError("id_token nonce mismatch")
        if claim == "sub":
            return InvalidIdTokenError("id_token has no subject")
        return InvalidIdTokenError(f"id_token claim rejected: {claim}")
    if isinstance(exc, (DecodeError, InvalidPayloadError)):
        return InvalidIdTokenError(f"malformed id_token: {exc}")
    if isinstance(
        exc,
        (
            BadSignatureError,
            InvalidKeyIdError,
            ValueError,
            TypeError,
            KeyError,
        ),
    ):
        return InvalidIdTokenError(f"id_token signature verification failed: {exc}")
    if isinstance(exc, (MissingAlgorithmError, UnsupportedAlgorithmError)):
        return InvalidIdTokenError("id_token algorithm is not allowed")
    if isinstance(exc, JoseError):
        return InvalidIdTokenError(f"id_token validation failed: {exc}")
    return InvalidIdTokenError(f"id_token validation failed: {exc}")


async def validate_id_token(
    token: str,
    doc: OidcDiscoveryDoc,
    *,
    nonce: str,
    client_id: str,
    now: float,
    leeway: float = _CLAIM_LEEWAY_SECONDS,
    jwks: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify signature (issuer JWKS, RS256-family) and claims; return them.

    now is injected (epoch seconds) so tests need no wall-clock sleeps;
    the leeway absorbs ordinary issuer/client clock skew.
    """
    if not nonce or not isinstance(nonce, str) or not nonce.isascii():
        raise InvalidIdTokenError("id_token nonce mismatch")
    _check_id_token_header(token)
    # An explicit jwks document is the host's test seam; production always
    # fetches fresh keys from discovery.
    key_set: Mapping[str, Any] = await fetch_jwks(doc) if jwks is None else jwks
    claims_options = _claims_options(doc.issuer, client_id)
    injected = _INJECTED_NOW.set(now)
    try:
        async with _make_client(
            server_metadata=_doc_metadata(doc),
            client_id=client_id,
            jwks=key_set,
        ) as client:
            client.server_metadata["id_token_signing_alg_values_supported"] = sorted(
                ALLOWED_ID_TOKEN_ALGS
            )
            claims = await client.parse_id_token(
                {"id_token": token},
                nonce=nonce,
                claims_options=claims_options,
                claims_cls=_Ampy3IdToken,
                leeway=leeway,
            )
    except (OAuthError, JoseError, ValueError, TypeError, KeyError) as exc:
        raise _as_invalid_id_token(exc) from exc
    finally:
        _INJECTED_NOW.reset(injected)
    if claims is None:
        raise InvalidIdTokenError("malformed id_token")
    return dict(claims)


def groups_allowed(
    claims: Mapping[str, Any],
    allowed_groups: str | Iterable[str] | None,
) -> bool:
    """Whether validated id_token claims satisfy the optional groups gate.

    ``allowed_groups`` is a comma-separated string (or an iterable of
    group names); blank/empty means any authenticated subject is allowed.
    Claims ``groups`` must be a list of strings -- anything else is
    treated as empty (denied when an allowlist is configured).
    """
    if isinstance(allowed_groups, str):
        allowed = {group.strip() for group in allowed_groups.split(",") if group.strip()}
    elif allowed_groups is None:
        allowed = set()
    else:
        allowed = {str(group).strip() for group in allowed_groups if str(group).strip()}
    if not allowed:
        return True
    raw_groups = claims.get("groups")
    if not isinstance(raw_groups, list) or not all(isinstance(item, str) for item in raw_groups):
        return False
    return bool(set(raw_groups) & allowed)


def oidc_owner_identity(issuer: str, subject: str) -> str:
    """Synthetic stable identity key for an OIDC owner subject.

    Stored as ``owner_plex_user_id`` (and used as the session user id) so
    OIDC reuses the single-owner session machinery without exposing the
    raw subject as an identifier: ``oidc:`` + first 32 hex chars of
    SHA-256(issuer + NUL + subject).
    """
    digest = hashlib.sha256(f"{issuer}\x00{subject}".encode()).hexdigest()
    return f"oidc:{digest[:32]}"
