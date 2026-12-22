# Ampy3

[![CI](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml)

Syncs YouTube Music playlists to Plex or Jellyfin by matching each track against your own library with configurable rule graphs.

## Quick Start

```bash
git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3 && cd Ampy3
# Set DATABASE_USERNAME and DATABASE_PASSWORD in your environment
# (set App URL in Settings → Server; legacy APP_URL is imported once if absent)
docker compose up --build -d
```

If you cloned without `--recurse-submodules`, run `git submodule update --init --recursive`
before building — the frontend copies its SVG icon set from the `web/icons` submodule.
The shared UI package (`@jakeperalta7/ui-components`, pinned exactly in
`web/package.json`) installs from the public npm registry during `pnpm install`
and needs no registry authentication.

Open `http://localhost:8000` — the setup wizard walks you through initial security
configuration and connects your target server.

The API binds to `127.0.0.1` by default, so it is only reachable from this
machine. To expose it to your LAN set `APP_BIND=0.0.0.0` in your environment.

## Authentication

By default Ampy3 has **no authentication** (`require_auth=false`): anyone who can
reach the host can use it, which is fine on `localhost`. Before exposing an
instance to an untrusted network, enable Plex SSO during the setup wizard (and
change it later from **Settings → Security**). Plex SSO uses Plex's PIN flow and
is unchanged; the setup wizard and Settings UI remain the only configuration
path for Plex SSO and the other database-backed runtime settings.

Ampy3 is single-owner: the first account that signs in becomes the owner, and
other identities are rejected (and audit-logged).

### Optional OIDC sign-in

Ampy3 can also accept an OpenID Connect (OIDC) authorization-code sign-in for
that single owner. OIDC is **off by default** and is configured in the UI under
**Settings → Security → SSO / OpenID Connect**; the six settings are stored in
the database and apply immediately after saving. The client secret is write-only
(stored encrypted at rest; leave blank to keep, type to replace, or explicitly
clear it; never returned to the browser). Legacy `OIDC_*` environment variables
are imported once when the corresponding stored value is absent and ignored
afterwards; Compose forwards no `OIDC_*` variables.

| Setting | Default | Description |
|---------|---------|-------------|
| Enabled (`oidc_enabled`) | `false` | Turn OIDC sign-in on. OIDC is usable only when this is true **and** issuer URL, client ID, and redirect URI are non-blank (`oidc_configured`). |
| Issuer URL (`oidc_issuer_url`) | empty | Issuer base URL; discovery is fetched from `<issuer>/.well-known/openid-configuration` and its `issuer` must match. |
| Client ID (`oidc_client_id`) | empty | Client ID registered with the provider. |
| Client Secret (`oidc_client_secret`) | empty | Optional client secret (leave blank for public PKCE clients). Write-only, encrypted at rest, never returned to the browser. |
| Redirect URI (`oidc_redirect_uri`) | empty | Callback URL registered with the provider, e.g. `https://ampy3.example.test/api/auth/oidc/callback`. |
| Allowed Groups (`oidc_allowed_groups`) | empty | Comma-separated allowed group names. Blank allows any authenticated subject; when set, the validated `id_token` `groups` claim must contain one of them. |

With OIDC disabled (the default), `GET /api/auth/oidc/config` returns
`{"enabled": false}`, `/api/auth/oidc/login` and `/api/auth/oidc/callback` answer
404 when authentication is required (or redirect to `/` when `require_auth=false`),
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

## Optional Dispatch integration

Ampy3 works as a complete standalone app without Dispatch — nothing in setup,
sync schedules, Explore, audit or health/readiness depends on it, and no
Dispatch service is started. If you also run Dispatch, open **Settings →
Connections** to optionally connect a sync target: each connection is
UI-owned (stored in Ampy3's database, no Dispatch environment variables),
uses a write-only encrypted API token and a Dispatch URL/project ID, and can
be tested with draft values before saving.

When enabled, completed syncs reconcile unmatched tracks into artist tasks in
Dispatch (with configurable per-artist threshold and off/auto/always track
subtasks), keep managing tasks moved between non-done columns, track human
closes/deletes and human subtasks as terminal/operator-owned conflicts, and
auto-resolve fully matched tasks. **Push unmatched now** enqueues a manual
reconcile; deliveries have bounded retries, a circuit breaker and visible
errors, and never change a sync's terminal result if Dispatch is unreachable.
**Disconnect** clears the stored token and abandons local bookkeeping while
leaving Dispatch tasks untouched. Managed task descriptions link back to the
exact Ampy3 sync/target view, including through Plex/OIDC sign-in, without
putting tokens in URLs.

See [docs/integrations/dispatch.md](docs/integrations/dispatch.md) for setup,
threshold/subtask meanings, failure behavior, revocation and deep links. The
opt-in live test is skipped unless the operator supplies an instance:

```bash
DISPATCH_INTEGRATION=1 DISPATCH_TEST_URL=... DISPATCH_TEST_TOKEN=... uv run --no-sync python -m pytest tests/test_dispatch_live.py -q
```

## Screenshots

![Plex server setup](screenshots/plex-setup.png)

![Dashboard](screenshots/dashboard.png)

![Syncs](screenshots/syncs.png)

![Adding a sync schedule](screenshots/sync-create.png)

![Explore — YouTube Music](screenshots/explore.png)

![Explore — Deezer](screenshots/explore-deezer.png)

![Audit log](screenshots/audit.png)

![Settings — Sources](screenshots/settings.png)

![Settings — Targets](screenshots/settings-targets.png)

![Settings — Match rules](screenshots/settings-matching.png)

![Settings — Network](screenshots/settings-network.png)

![Settings — Infrastructure](screenshots/settings-infrastructure.png)

![Settings — Security](screenshots/settings-security.png)

![Settings — Server](screenshots/settings-server.png)

![Settings — Connections](screenshots/settings-connections.png)

![Settings — API tokens](screenshots/settings-tokens.png)

![Settings on mobile](screenshots/mobile-settings-network.png)

On first launch Ampy3 walks you through selecting your Plex server. Other pages (Dashboard, Syncs, Explore, Audit Log, Settings) unlock once a target server is configured.

## Stack

- **Backend:** Python / FastAPI + Celery workers
- **Frontend:** React / TypeScript / Tailwind
- **Infra:** Docker Compose, PostgreSQL, Valkey (Redis)