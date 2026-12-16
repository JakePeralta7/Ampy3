"""OpenID Connect authorization-code client for the single-owner sign-in.

This module is pure protocol/HTTP transport: it imports no web-framework
types (routes/cookies live in the API layer), and every outbound provider
call goes through the client factory the tests monkeypatch. Optional OIDC
is configured through UI-owned runtime settings in the config table (see
``src.app.settings`` / ``LEGACY_ENV_IMPORT_KEYS``); when disabled it makes
zero outbound calls.

Security posture:

- Discovery is fetched from the configured issuer and its issuer claim
  must match before any endpoint is trusted; required endpoints and the
  RS256/RS384/RS512 signing-algorithm allowlist are validated.
- PKCE is always S256; the signed state cookie binds the callback to the
  browser that started the flow (HMAC-SHA256, 5-minute expiry).
- id_tokens are verified against the issuer JWKS with joserfc under the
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
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from joserfc import jwt as jose_jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

if TYPE_CHECKING:
    import httpx

OIDC_STATE_COOKIE = "ampy3_oidc_state"
STATE_MAX_AGE_SECONDS = 300
SCOPES = "openid profile email"
ALLOWED_ID_TOKEN_ALGS = frozenset({"RS256", "RS384", "RS512"})
_HTTP_TIMEOUT_SECONDS = 10.0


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


def _require_http(error: type[OidcError]) -> Any:
    """Import httpx lazily, or raise the caller's coded OidcError.

    httpx is a runtime dependency; the lazy import keeps a broken/partial
    install from crashing at import time, failing closed through the
    caller's coded OidcError instead.
    """
    try:
        import httpx
    except ImportError as exc:
        raise error("OIDC provider calls need httpx, absent in this deployment") from exc
    return httpx


def _make_http_client() -> httpx.AsyncClient:
    """Build the provider HTTP client (test seam: monkeypatched in tests)."""
    http = _require_http(OidcError)
    client: httpx.AsyncClient = http.AsyncClient(timeout=_HTTP_TIMEOUT_SECONDS)
    return client


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_pkce_pair() -> tuple[str, str]:
    """A PKCE (verifier, S256 challenge) pair."""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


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


async def _get_json(
    url: str,
    error: type[OidcError],
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """GET url as a JSON object, or raise the given OidcError subclass."""
    http = _require_http(error)
    try:
        async with _make_http_client() as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            parsed: Any = response.json()
    except (http.HTTPError, ValueError) as exc:
        raise error(f"request to {url} failed: {exc}") from exc
    if not isinstance(parsed, dict):
        raise error(f"non-object JSON from {url}")
    return parsed


async def fetch_discovery(issuer_url: str) -> OidcDiscoveryDoc:
    """Fetch and issuer-validate the discovery document.

    No caching: each login/callback fetches fresh documents and keys, so
    rotation and test isolation need no invalidation logic. Login volume is
    human-paced, so this is not a load concern.
    """
    issuer = issuer_url.rstrip("/")
    url = f"{issuer}/.well-known/openid-configuration"
    metadata = await _get_json(url, OidcDiscoveryError)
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
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{doc.authorization_endpoint}?{urlencode(params)}"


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
    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }
    if client_secret:
        form["client_secret"] = client_secret
    http = _require_http(OidcTokenError)
    try:
        async with _make_http_client() as client:
            response = await client.post(doc.token_endpoint, data=form)
            response.raise_for_status()
            parsed: Any = response.json()
    except (http.HTTPError, ValueError) as exc:
        raise OidcTokenError(f"token exchange failed: {exc}") from exc
    if not isinstance(parsed, dict) or parsed.get("error"):
        raise OidcTokenError("token endpoint returned an error response")
    return parsed


async def fetch_jwks(doc: OidcDiscoveryDoc) -> dict[str, Any]:
    """Fetch the issuer JWKS document named by discovery."""
    jwks = await _get_json(doc.jwks_uri, OidcTokenError)
    if not isinstance(jwks.get("keys"), list) or not jwks["keys"]:
        raise OidcTokenError("JWKS document has no keys")
    return jwks


async def fetch_userinfo(doc: OidcDiscoveryDoc, access_token: str) -> dict[str, Any]:
    """Fetch userinfo claims with the access token (display data only)."""
    if doc.userinfo_endpoint is None:
        raise OidcTokenError("provider has no userinfo endpoint")
    return await _get_json(
        doc.userinfo_endpoint,
        OidcTokenError,
        headers={"Authorization": f"Bearer {access_token}"},
    )


def _numeric_claim(claims: Mapping[str, Any], name: str) -> float | None:
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


async def validate_id_token(
    token: str,
    doc: OidcDiscoveryDoc,
    *,
    nonce: str,
    client_id: str,
    now: float,
    leeway: float = 60,
    jwks: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify signature (JWKS, RS256-family) and claims; return the claims.

    Fetches the issuer JWKS from ``doc.jwks_uri`` unless an explicit
    ``jwks`` document is supplied (tests may pass a fake JWKS directly).
    ``now`` is injected (epoch seconds) so tests need no wall-clock sleeps;
    ``leeway`` absorbs ordinary issuer/client clock skew.
    """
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
    if not isinstance(alg, str) or alg not in ALLOWED_ID_TOKEN_ALGS:
        raise InvalidIdTokenError("id_token algorithm is not allowed")
    # An absent jwks argument means the caller passed a discovery doc and
    # has not fetched the key set yet; fetch it from discovery.
    key_set_doc: Mapping[str, Any] = await fetch_jwks(doc) if jwks is None else jwks
    try:
        key_set = KeySet.import_key_set(key_set_doc)  # type: ignore[arg-type]
        decoded = jose_jwt.decode(token, key_set, algorithms=sorted(ALLOWED_ID_TOKEN_ALGS))
    except (JoseError, ValueError, TypeError, KeyError) as exc:
        raise InvalidIdTokenError(f"id_token signature verification failed: {exc}") from exc
    claims: dict[str, Any] = dict(decoded.claims)

    iss = claims.get("iss")
    if not isinstance(iss, str) or iss.rstrip("/") != doc.issuer.rstrip("/"):
        raise InvalidIdTokenError("id_token issuer mismatch")
    aud = claims.get("aud")
    if isinstance(aud, str):
        audiences = [aud]
    elif isinstance(aud, list) and all(isinstance(item, str) for item in aud):
        audiences = list(aud)
    else:
        raise InvalidIdTokenError("id_token has no usable aud claim")
    if client_id not in audiences:
        raise InvalidIdTokenError("id_token audience mismatch")
    # OIDC Core 3.1.3.7: with multiple audiences, or whenever an azp
    # claim is present, the authorized presenter must be this client.
    if (len(audiences) > 1 or "azp" in claims) and claims.get("azp") != client_id:
        raise InvalidIdTokenError("id_token azp mismatch")
    exp = _numeric_claim(claims, "exp")
    if exp is None or now > exp + leeway:
        raise InvalidIdTokenError("id_token is expired or has no exp")
    if "nbf" in claims:
        nbf = _numeric_claim(claims, "nbf")
        if nbf is None or now + leeway < nbf:
            raise InvalidIdTokenError("id_token is not yet valid")
    if "iat" in claims:
        iat = _numeric_claim(claims, "iat")
        if iat is None or iat > now + leeway:
            raise InvalidIdTokenError("id_token was issued in the future")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise InvalidIdTokenError("id_token has no subject")
    nonce_claim = claims.get("nonce")
    # isascii() guards: a non-ASCII nonce claim (attacker/issuer-shaped
    # input) must fail closed as InvalidIdTokenError, never raise
    # compare_digest's TypeError into a 500. Our own nonce is token_urlsafe.
    if (
        not nonce
        or not isinstance(nonce_claim, str)
        or not nonce_claim.isascii()
        or not nonce.isascii()
        or not hmac.compare_digest(nonce_claim, nonce)
    ):
        raise InvalidIdTokenError("id_token nonce mismatch")
    return claims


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
