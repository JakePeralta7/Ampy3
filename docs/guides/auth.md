# Auth

By default Ampy3 has **no authentication** — anyone who can reach the host can use it. This is fine for `localhost`, but the moment you expose the API beyond your machine you should turn Plex SSO on, and you may additionally enable optional OIDC sign-in for the single owner.

## Enabling Plex SSO

Plex SSO is enabled through the setup wizard on first boot and can be changed later from **Settings → Config**. The deployment environment can also supply these values (Compose forwards them to the container):

```bash
REQUIRE_AUTH=true
APP_URL=https://ampy3.example.com
SECRET_KEY=$(openssl rand -hex 32)        # required, see below
SESSION_TTL_HOURS=72                      # default is 168 (1 week)
APP_ENV=production
```

The Plex client identifier is generated and persisted automatically in the `config` table.

Restart the API for the changes to take effect.

!!! danger "`SECRET_KEY` must be set"
    `SECRET_KEY` is required whenever `APP_ENV=production` **or** `REQUIRE_AUTH=true` — an empty key makes the app refuse to start (fail-closed). It also keys at-rest token encryption. Generate a fresh 32-byte hex string per deployment and never commit it; rotating it invalidates stored encrypted tokens.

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

Ampy3 can optionally accept an OpenID Connect (OIDC) authorization-code sign-in for the same single owner. OIDC is **off by default** and is configured exclusively through environment variables on the `web` service. All six keys are in `ENV_ONLY_CONFIG_KEYS`: they are never stored in the `config` table, never editable or visible in the Settings UI, and changes take effect only after a container restart. `REQUIRE_AUTH` and Plex SSO are unchanged.

| Environment variable | Default | Meaning |
|----------------------|---------|---------|
| `OIDC_ENABLED` | `false` | Enables OIDC when true **and** the required fields below are non-blank. |
| `OIDC_ISSUER_URL` | empty | Issuer base URL; discovery is fetched from `<issuer>/.well-known/openid-configuration` and the discovered `issuer` must match. |
| `OIDC_CLIENT_ID` | empty | OIDC client ID. |
| `OIDC_CLIENT_SECRET` | empty | Optional client secret for confidential clients; leave blank for public PKCE clients. |
| `OIDC_REDIRECT_URI` | empty | Registered callback URL, for example `https://ampy3.example.test/api/auth/oidc/callback`. |
| `OIDC_ALLOWED_GROUPS` | empty | Comma-separated allowed group names. Blank allows any authenticated subject; when set, the group allowlist is evaluated solely from the validated `id_token` `groups` claim. |

`settings.oidc_configured` is true only when `OIDC_ENABLED` is true and `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, and `OIDC_REDIRECT_URI` are all non-blank; `OIDC_CLIENT_SECRET` is optional. With OIDC disabled (the compose default), `GET /api/auth/oidc/config` returns `{"enabled": false}`, the login and callback endpoints answer 404 when authentication is required (or redirect to `/` when `REQUIRE_AUTH=false`), and no outbound provider calls are made.

### OIDC flow

- `GET /api/auth/oidc/config` — public probe returning `{"enabled": bool}`; it is also reachable while the instance is unconfigured so the login page can decide whether to show the OIDC action.
- `GET /api/auth/oidc/login` — redirects to the issuer's authorization endpoint with PKCE `S256`, a fresh `state` and `nonce`, and a signed HttpOnly `ampy3_oidc_state` cookie with a 5-minute TTL (`SameSite=Lax`, `Path=/`; `Secure` in production, when `REQUIRE_AUTH=true`, when `APP_URL` is HTTPS, or behind a trusted HTTPS proxy). The optional `next` query parameter accepts only an absolute local path (default `/`). Responses: 404 when OIDC is not configured, 503 when the instance has no usable `SECRET_KEY`, 502 when discovery fails or its issuer mismatches.
- `GET /api/auth/oidc/callback` — verifies the signed state cookie and its `state` value, exchanges the code (sending `OIDC_CLIENT_SECRET` only when non-blank), and validates the `id_token` against the issuer JWKS using only RS256/RS384/RS512 (issuer, audience/`azp`, expiry/`nbf`/`iat`, subject, and nonce checked with bounded clock-skew leeway). When advertised, userinfo is fetched for display fields only and never overrides `id_token` claims; the `groups` gate reads the validated `id_token` claims only. Success creates the normal `ampy3_session` and CSRF cookies and redirects to the validated local `next` path (default `/`).

The state cookie is cleared on every callback outcome. Failures redirect to:

- `/login?error=oidc_invalid_state` — missing, tampered, or expired state cookie/state.
- `/login?error=oidc_failed` — provider error, discovery/token/userinfo failure, or `id_token` validation failure.
- `/login?error=oidc_not_authorized` — subject not in `OIDC_ALLOWED_GROUPS` or identity is not the stored owner.

### Single-owner binding with OIDC

Ampy3 remains single-owner. OIDC is a second way to prove the owner's identity, not a multi-user login:

- OIDC can **claim** ownership only when no owner is registered yet. The claim is atomic and stores `owner_plex_user_id` as a synthetic `oidc:<32 hex>` identifier (SHA-256 of issuer + NUL + subject) together with `owner_oidc_issuer` and `owner_oidc_subject`.
- If an owner already exists, OIDC is accepted only when the issuer and subject both exactly match the stored `owner_oidc_issuer` / `owner_oidc_subject`. A Plex-owned instance rejects OIDC logins (no auto-linking by email or name), and an OIDC-owned instance rejects Plex logins (the existing non-owner behaviour). Ownership is never granted from token claims.
- An OIDC owner session has an empty `plex_token`. Plex-profile endpoints that require a token fail cleanly with an error (for example `GET /api/auth/plex/resources` reports no Plex token available) rather than using claims as a Plex token.
- Logout via `POST /api/auth/logout` is local to Ampy3: it revokes the Ampy3 session and clears its cookies without ending the issuer's own session.

## Sessions

Sessions are stored server-side in the `user_sessions` table (created via Alembic). The cookie carries a random session ID signed with HMAC-SHA256 — actual session data (including the Plex token) lives in the database and is loaded on each request.

- **HttpOnly** — never accessible to JavaScript
- **Secure** — set automatically when `REQUIRE_AUTH=true` or `APP_ENV=production`
- **SameSite=Lax** — cross-origin POSTs from the React UI still work
- **TTL = `SESSION_TTL_HOURS`** — defaults to 1 week

Logout via `POST /api/auth/logout` revokes the session server-side and clears the cookie. See [`destroy_session`][app.auth.tokens.destroy_session].

## CORS

When `REQUIRE_AUTH=true`, only the `APP_URL` origin is allowed by CORS. The React frontend running on the same host works fine; a frontend hosted on a different origin needs its URL added to the allowlist (or proxied through the same host).

When `REQUIRE_AUTH=false`, CORS is `*` — convenient for development, dangerous in production.

## Dependencies

`get_current_user` (`app.auth.dependencies`) is the FastAPI dependency that protects every route. Routes that need authentication declare:

```python
from src.app.auth.dependencies import get_current_user

@router.get("/me")
async def me(user: dict = Depends(get_current_user)): ...
```

If `REQUIRE_AUTH=false`, the dependency is a no-op pass-through that returns a synthetic admin user. This keeps the routes uniform across both modes.

## Where to look next

- [`app.auth`][app.auth] — full auth package
- [`app.auth.router`][app.auth.router] — Plex SSO routes and owner claim helpers
- [`app.auth.oidc_router`][app.auth.oidc_router] — optional OIDC config/login/callback routes
- [`app.auth.oidc`][app.auth.oidc] — OIDC discovery, PKCE/state, token validation, groups gate
- [`app.auth.tokens`][app.auth.tokens] — session create/destroy/verify
- [`app.auth.dependencies`][app.auth.dependencies] — `get_current_user`, `SESSION_COOKIE`
- [Configuration](../getting-started/configuration.md#section-auth-plex-sso) — env var reference