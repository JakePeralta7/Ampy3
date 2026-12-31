# API tokens

Ampy3 can issue bearer API tokens for scripts, CLI tools and other clients that
cannot hold a browser session. Tokens live on the existing versioned `/api/v1`
contract; there is no second API major or parallel token-only namespace, and
session-only routes keep working exactly as before. Each token is a
single-owner credential with coarse scopes, matching Ampy3's personal
single-owner deployment model; there is no role model.

## Managing tokens

Open **Settings -> API Tokens** in the web UI. Management is deliberately
limited to a real owner session with CSRF protection:

- API tokens can never list, mint, rotate or revoke tokens.
- When `require_auth=false` the management page and `/api/v1/tokens` are
  unavailable (403); otherwise anyone who could reach an open instance could
  mint a credential that survives enabling authentication.
- A token is bound to the owner identity (`owner_plex_user_id`) that existed
  when it was minted. Resetting ownership invalidates every old token on its
  next request.

Creating a token returns its plaintext exactly once. Copy it immediately into a
secret manager or environment variable: Ampy3 stores only a SHA-256 digest and
cannot show or recover it later. The UI never writes the plaintext to
localStorage, sessionStorage or the URL.

## Format and storage

- Prefix `amp_` followed by 32 random bytes (256 bits), URL-safe encoded.
- Stored only as a SHA-256 hex digest with a unique index; never logged,
  audited, returned by a read endpoint or placed in error details.

## Scopes

| Scope | Grants |
|-------|--------|
| `read` | Safe methods (`GET`, `HEAD`, `OPTIONS`). Default. |
| `write` | Read plus unsafe methods (`POST`, `PUT`, `PATCH`, `DELETE`). |

Every unsafe request needs `write`; a read token gets `403 insufficient_scope`.
Server-side enforcement is the authorization boundary; the OpenAPI contract
documents the schemes for clients but is not the enforcement point.

## Expiry, rotation and revocation

- Expiry is required: 90 days by default, at most 365 days. There is no
  never-expires option.
- The token list flags rotation when a token is older than 90 days, expires
  within 30 days, or has already expired.
- **Rotate** mints a replacement with the same name and scopes and revokes the
  old token atomically via `POST /api/v1/tokens/{id}/rotate`; the new plaintext
  is shown once. Create-new-then-revoke-old remains available as well.
- **Revoke** takes effect immediately on the next request. Expired and revoked
  tokens stay listed for audit but can no longer authenticate.

## Using a token

```bash
curl -H "Authorization: Bearer $AMPY3_API_TOKEN" \
  https://ampy3.example.test/api/v1/system/version
```

Rules:

- `Authorization: Bearer` is the only accepted carrier. Tokens are never read
  from a query parameter or a cookie.
- A present but invalid, expired or revoked bearer returns a uniform `401` and
  never falls back to the session cookie.
- CSRF is waived only after the bearer validates in the database, and never on
  login, logout, OIDC, setup or master-key rotation.
- Token responses carry `Cache-Control: no-store`.

## Endpoints a token cannot call

Bearer auth is refused (`403 scope_forbidden`) on these families, even with a
`write` token:

- token management (`/api/v1/tokens`)
- settings, configuration and secrets (`/api/v1/settings`)
- integrations (`/api/v1/integrations`)
- source and target credential tests (`/api/v1/sources/test`, `/api/v1/targets/test`)
- websocket tickets and realtime channels (`/api/v1/ws`, including `/api/v1/ws/dashboard`)
- the auth lifecycle: `/api/auth/*` (Plex/OIDC login/callback/resources/setup,
  logout). The single exception is `GET /api/auth/me` with a read scope.

## Auth-off behaviour

When `require_auth=false`:

- Token management is disabled.
- A request without a bearer keeps the local no-auth behaviour.
- A request *with* a bearer is validated fail-closed: an invalid token is a
  `401`, never a grant of the local stub. A valid token is honoured and its
  scopes still apply.

## Contract

The committed OpenAPI snapshot (`contracts/openapi-v1.json`, exported by
`tools/export_openapi.py`) declares `bearerAuth` and `cookieAuth` security
schemes, stable operation IDs and typed 2xx responses. Token operations are
`list_api_tokens`, `create_api_token`, `rotate_api_token` and
`revoke_api_token`.

The shared ecosystem contract is hub ADR 0022; Ampy3's implementation profile
is hub ADR 0033 (both live in the master hub). Ampy3-specific usage remains in
this guide.

See also: [Auth](auth.md).
