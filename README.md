# Ampy3

[![CI](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml)

Syncs YouTube Music playlists to Plex or Jellyfin by matching each track against your own library with configurable rule graphs.

## Quick Start

```bash
git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3 && cd Ampy3
# Set DATABASE_USERNAME, DATABASE_PASSWORD, and APP_URL in your environment
docker compose up --build -d
```

If you cloned without `--recurse-submodules`, run `git submodule update --init --recursive`
before building — the frontend imports shared UI source from `web/ui-components` via `@ui`.

Open `http://localhost:8000` — the setup wizard walks you through initial security
configuration and connects your target server.

The API binds to `127.0.0.1` by default, so it is only reachable from this
machine. To expose it to your LAN set `APP_BIND=0.0.0.0` in your environment.

## Authentication

By default Ampy3 has **no authentication** (`REQUIRE_AUTH=false`): anyone who can
reach the host can use it, which is fine on `localhost`. Before exposing an
instance to an untrusted network, enable Plex SSO during the setup wizard (and
change it later from **Settings → Config**). Plex SSO uses Plex's PIN flow and is
unchanged; the setup wizard and Settings UI remain the only configuration path
for Plex SSO and the other database-backed runtime settings.

Ampy3 is single-owner: the first account that signs in becomes the owner, and
other identities are rejected (and audit-logged).

### Optional OIDC sign-in

Ampy3 can also accept an OpenID Connect (OIDC) authorization-code sign-in for
that single owner. OIDC is configured **only through environment variables** on
the `web` service — the six settings below are never stored in the database and
are not visible or editable in the Settings UI. Set them in the host environment
and recreate the container to apply changes.

| Variable | Default | Description |
|----------|---------|-------------|
| `OIDC_ENABLED` | `false` | Turn OIDC sign-in on. OIDC is usable only when this is true **and** `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, and `OIDC_REDIRECT_URI` are non-blank (`oidc_configured`). |
| `OIDC_ISSUER_URL` | empty | Issuer base URL; discovery is fetched from `<issuer>/.well-known/openid-configuration` and its `issuer` must match. |
| `OIDC_CLIENT_ID` | empty | Client ID registered with the provider. |
| `OIDC_CLIENT_SECRET` | empty | Optional client secret (leave blank for public PKCE clients). Never exposed to the browser or stored in the database. |
| `OIDC_REDIRECT_URI` | empty | Callback URL registered with the provider, e.g. `https://ampy3.example.test/api/auth/oidc/callback`. |
| `OIDC_ALLOWED_GROUPS` | empty | Comma-separated allowed group names. Blank allows any authenticated subject; when set, the validated `id_token` `groups` claim must contain one of them. |

With OIDC unset (the compose default), `GET /api/auth/oidc/config` returns
`{"enabled": false}`, `/api/auth/oidc/login` and `/api/auth/oidc/callback` answer
404 when authentication is required (or redirect to `/` when `REQUIRE_AUTH=false`),
and no outbound provider calls are made.

Endpoints:

- `GET /api/auth/oidc/config` — public probe returning `{"enabled": true|false}`.
- `GET /api/auth/oidc/login` — starts the flow (PKCE S256, fresh state and
  nonce, signed `ampy3_oidc_state` cookie with a 5-minute TTL, redirect to the
  issuer; optional `next` must be a local path). Answers 404 when not configured,
  503 when the instance has no usable secret key, and 502 when discovery fails.
- `GET /api/auth/oidc/callback` — validates the signed state and `id_token`
  (issuer JWKS, RS256/RS384/RS512 only, `iss`/`aud`/`azp`/`exp`/`nbf`/`iat`/`sub`/`nonce`),
  optionally merges display-only userinfo, then issues the normal
  `ampy3_session` and CSRF cookies. Failures redirect to
  `/login?error=oidc_invalid_state` (missing/tampered/expired state),
  `/login?error=oidc_failed` (provider or token validation failure), or
  `/login?error=oidc_not_authorized` (non-owner or group denial), and clear the
  state cookie.

Single-owner binding rules:

- OIDC can claim ownership **only when no owner is registered yet**. The atomic
  claim stores a synthetic `owner_plex_user_id` (`oidc:<32 hex>`) plus
  `owner_oidc_issuer` and `owner_oidc_subject`.
- Once an owner exists, OIDC is accepted only for the exact stored issuer +
  subject pair. A Plex-owned instance rejects OIDC logins — there is no
  auto-linking by email, name, or claims — and an OIDC-owned instance rejects
  Plex logins (existing non-owner behaviour). Ownership is never granted from
  token claims.
- OIDC sessions carry an empty Plex token; endpoints that need a Plex token
  answer cleanly (for example, `/api/auth/plex/resources` reports that no Plex
  token is available) instead of treating the session as Plex-authenticated.
- Logout is local to Ampy3: it revokes the Ampy3 session and clears its cookies
  without ending the provider's own session.

## Screenshots

![Plex server setup](screenshots/plex-setup.png)

![Dashboard](screenshots/dashboard.png)

![Syncs](screenshots/syncs.png)

![Adding a sync schedule](screenshots/sync-create.png)

![Explore](screenshots/explore.png)

![Audit log](screenshots/audit.png)

![Settings — Config](screenshots/settings.png)

![Settings — Targets](screenshots/settings-targets.png)

![Settings — Match rules](screenshots/settings-matching.png)

On first launch Ampy3 walks you through selecting your Plex server. Other pages (Dashboard, Syncs, Explore, Audit Log, Settings) unlock once a target server is configured.

## Stack

- **Backend:** Python / FastAPI + Celery workers
- **Frontend:** React / TypeScript / Tailwind
- **Infra:** Docker Compose, PostgreSQL, Valkey (Redis)