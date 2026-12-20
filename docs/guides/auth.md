# Auth

By default Ampy3 has **no authentication** — anyone who can reach the host can use it. This is fine for `localhost`, but the moment you expose the API beyond your machine you should turn Plex SSO on, and you may additionally enable optional OIDC sign-in for the single owner.

Runtime auth settings are **UI-owned** and stored in the PostgreSQL `config` table. Edit them in the setup wizard (first boot) and **Settings** afterwards; environment variables are bootstrap only (see [Configuration](../getting-started/configuration.md)).

## Enabling Plex SSO

Plex SSO is enabled through the setup wizard on first boot and can be changed later from **Settings → Security** (`require_auth`). The settings involved are:

| Setting | Where | Default | Meaning |
|---------|-------|---------|---------|
| `require_auth` | Settings → Security / setup wizard | `false` | Require a signed-in Plex SSO or OIDC session. |
| `app_url` | Settings → Server | `http://localhost:8000` | Public origin used for OAuth redirects and CORS. Validated and normalized to `scheme://host[:port]`. Legacy `APP_URL` in the deployment environment is imported once only when no stored value exists and is ignored afterwards; the stored UI value wins. |
| `plex_client_id` | Settings → Server | generated | Plex application client identifier. |
| `session_ttl_hours` | Settings → Infrastructure | `168` (1 week) | Session lifetime in hours (1–8760). |
| `secret_key` | Setup wizard; rotate from Settings → Security | generated at setup | Master key for session signing and at-rest encryption (≥32 characters). Stored in the DB, optionally wrapped by the bootstrap `AMPY3_SECRET_WRAP_KEY`. |

Changes to these settings apply immediately after saving; no container restart is required. The master key is setup-owned and stored in the database (optionally wrapped by the bootstrap `AMPY3_SECRET_WRAP_KEY`); the legacy `SECRET_KEY` environment variable is no longer live configuration and is ignored with a names-only warning. Startup fails closed when a configured instance has no usable ≥32-character master key in the config table. Never commit a real key; rotating it invalidates stored encrypted tokens unless re-encrypted as part of rotation.

## How the flow works

[`app.auth.router`][app.auth.router] implements Plex's PIN-based forwarding flow:

```mermaid
sequenceDiagram
    participant Browser
    participant Ampy3 as Ampy3 API
    participant Plex as plex.tv

    Browser->>Ampy3: GET /api/auth/plex/login
    Ampy3->>Plex: POST /api/v2/pins
    Plex-->>Ampy3: pin_id, pin_code
    Ampy3-->>Browser: 302 → plex.tv/auth#?...&forwardUrl=/api/auth/plex/callback
    Browser->>Plex: user enters PIN on plex.tv
    Plex-->>Browser: redirect with authToken
    Browser->>Ampy3: GET /api/auth/plex/callback (PIN cookie)
    Ampy3->>Plex: GET /api/v2/pins/{id}
    Plex-->>Ampy3: authToken
    Ampy3->>Plex: GET /api/v2/user
    Plex-->>Ampy3: user profile
    Ampy3-->>Browser: Set session cookie, redirect to /
```

### Single-owner model

The **first** user to log in is registered as the **owner**. Subsequent logins from a different Plex user are rejected (logged to the audit log). This is intentional — Ampy3 is a personal media tool, not a multi-tenant SaaS.

If you need to reset ownership (lost account, etc.):

```bash
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 \
    -c "DELETE FROM config WHERE key IN ('owner_plex_user_id', 'owner_plex_token', 'owner_oidc_issuer', 'owner_oidc_subject');"
```

The next login becomes the new owner.

## Optional OIDC sign-in

Ampy3 can optionally accept an OpenID Connect (OIDC) authorization-code sign-in for the same single owner. OIDC is **off by default** and is configured in **Settings → Security → SSO / OpenID Connect**. The six settings are stored in the PostgreSQL `config` table and apply immediately after saving; no container restart is required. `require_auth` and Plex SSO are unchanged.

| Setting (UI) | Default | Meaning |
|--------------|---------|---------|
| Enabled (`oidc_enabled`) | `false` | Enables OIDC when true **and** the required fields below are non-blank. |
| Issuer URL (`oidc_issuer_url`) | empty | Issuer base URL; discovery is fetched from `<issuer>/.well-known/openid-configuration` and the discovered `issuer` must match. Must be an absolute http(s) URL. |
| Client ID (`oidc_client_id`) | empty | OIDC client ID. |
| Client Secret (`oidc_client_secret`) | empty | Optional client secret for confidential clients; leave blank for public PKCE clients. Write-only: stored encrypted at rest and never returned to the browser. Leaving the field blank keeps the stored secret, typing a value replaces it, and **Clear stored client secret on save** removes it. |
| Redirect URI (`oidc_redirect_uri`) | empty | Registered callback URL, for example `https://ampy3.example.test/api/auth/oidc/callback`. Must be an absolute http(s) URL. |
| Allowed Groups (`oidc_allowed_groups`) | empty | Comma-separated allowed group names. Blank allows any authenticated subject; when set, the group allowlist is evaluated solely from the validated `id_token` `groups` claim. |

Legacy `OIDC_*` environment variables are deprecated: each is imported once at startup only when the corresponding stored row is absent (the secret is encrypted at rest), with a names-only warning, and is ignored afterwards. Clearing the stored secret in the UI keeps an empty row so the environment cannot resurrect it. Compose no longer forwards `OIDC_*` variables.

`settings.oidc_configured` is true only when OIDC is enabled and the issuer URL, client ID, and redirect URI are all non-blank; the client secret is optional. With OIDC disabled (the default), `GET /api/auth/oidc/config` returns `{"enabled": false}`, the login and callback endpoints answer 404 when authentication is required (or redirect to `/` when `require_auth=false`), and no outbound provider calls are made.

### OIDC flow

- `GET /api/auth/oidc/config` — public probe returning `{"enabled": bool}`; it is also reachable while the instance is unconfigured so the login page can decide whether to show the OIDC action.
- `GET /api/auth/oidc/login` — redirects to the issuer's authorization endpoint with PKCE `S256`, a fresh `state` and `nonce`, and a signed HttpOnly `ampy3_oidc_state` cookie with a 5-minute TTL (`SameSite=Lax`, `Path=/`; `Secure` in production, when `require_auth=true`, when the app URL is HTTPS, or behind a trusted HTTPS proxy). The optional `next` query parameter accepts only an absolute local path (default `/`). Responses: 404 when OIDC is not configured, 503 when the instance has no usable master key, 502 when discovery fails or its issuer mismatches.
- `GET /api/auth/oidc/callback` — verifies the signed state cookie and its `state` value, exchanges the code (sending the configured client secret only when non-blank), and validates the `id_token` against the issuer JWKS using only RS256/RS384/RS512 (issuer, audience/`azp`, expiry/`nbf`/`iat`, subject, and nonce checked with bounded clock-skew leeway). When advertised, userinfo is fetched for display fields only and never overrides `id_token` claims; the `groups` gate reads the validated `id_token` claims only. Success creates the normal `ampy3_session` and CSRF cookies and redirects to the validated local `next` path (default `/`).

The state cookie is cleared on every callback outcome. Failures redirect to:

- `/login?error=oidc_invalid_state` — missing, tampered, or expired state cookie/state.
- `/login?error=oidc_failed` — provider error, discovery/token/userinfo failure, or `id_token` validation failure.
- `/login?error=oidc_not_authorized` — subject not in the allowed groups or identity is not the stored owner.

### Single-owner binding with OIDC

Ampy3 remains single-owner. OIDC is a second way to prove the owner's identity, not a multi-user login:

- OIDC can **claim** ownership only when no owner is registered yet. The claim is atomic and stores `owner_plex_user_id` as a synthetic `oidc:<32 hex>` identifier (SHA-256 of issuer + NUL + subject) together with `owner_oidc_issuer` and `owner_oidc_subject`.
- If an owner already exists, OIDC is accepted only when the issuer and subject both exactly match the stored `owner_oidc_issuer` / `owner_oidc_subject`. A Plex-owned instance rejects OIDC logins (no auto-linking by email or name), and an OIDC-owned instance rejects Plex logins (the existing non-owner behaviour). Ownership is never granted from token claims.
- An OIDC owner session has an empty `plex_token`. Plex-profile endpoints that require a token fail cleanly with an error (for example `GET /api/auth/plex/resources` reports no Plex token available) rather than using claims as a Plex token.
- Logout via `POST /api/auth/logout` is local to Ampy3: it revokes the Ampy3 session and clears its cookies without ending the issuer's own session.

## API tokens

Programmatic clients can use bearer API tokens on the same `/api/v1` API.
Tokens are hashed at rest, scoped (`read`/`write`), expiring and revocable, and
are managed only from an owner session in **Settings -> API Tokens**. They
cannot call settings, integrations, credential tests, token management or the
auth lifecycle (except `GET /api/auth/me`). See [API tokens](api-tokens.md) for
the full rules.

## Sessions

Sessions are stored server-side in the `user_sessions` table (created via Alembic). The cookie carries a random session ID signed with HMAC-SHA256 — actual session data (including the Plex token) lives in the database and is loaded on each request.

- **HttpOnly** — never accessible to JavaScript
- **Secure** — set automatically when `require_auth=true`, `APP_ENV=production`, the app URL is HTTPS, or the request arrives through a trusted HTTPS proxy
- **SameSite=Lax** — cross-origin POSTs from the React UI still work
- **TTL = `session_ttl_hours`** — defaults to 1 week (editable in Settings → Infrastructure)

Logout via `POST /api/auth/logout` revokes the session server-side and clears the cookie. See [`destroy_session`][app.auth.tokens.destroy_session].

## CORS

When `require_auth=true`, only the configured **App URL** origin (Settings → Server) is allowed by CORS. The React frontend running on the same host works fine; a frontend hosted on a different origin needs its URL added to the allowlist (or proxied through the same host).

When `require_auth=false`, CORS is `*` — convenient for development, dangerous in production.

## Dependencies

`get_current_user` (`app.auth.dependencies`) is the FastAPI dependency that protects every route. Routes that need authentication declare:

```python
from src.app.auth.dependencies import get_current_user


@router.get("/me")
async def me(user: dict = Depends(get_current_user)): ...
```

If `require_auth=false`, the dependency is a no-op pass-through that returns a synthetic admin user. This keeps the routes uniform across both modes.

## Where to look next

- [`app.auth`][app.auth] — full auth package
- [`app.auth.router`][app.auth.router] — Plex SSO routes and owner claim helpers
- [`app.auth.oidc_router`][app.auth.oidc_router] — optional OIDC config/login/callback routes
- [`app.auth.oidc`][app.auth.oidc] — OIDC discovery, PKCE/state, token validation, groups gate
- [`app.auth.tokens`][app.auth.tokens] — session create/destroy/verify
- [`app.auth.dependencies`][app.auth.dependencies] — `get_current_user`, `SESSION_COOKIE`
- [Configuration](../getting-started/configuration.md#section-auth-plex-sso) — bootstrap env vs UI-owned settings
