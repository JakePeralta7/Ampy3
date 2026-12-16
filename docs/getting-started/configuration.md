# Configuration

Ampy3 separates deployment bootstrap settings from runtime settings:

1. **Bootstrap / deployment environment variables** — database credentials, process wiring, Celery/Valkey broker, logging format, encryption wrap key, and the optional public-origin default. These are read at process start and never edited in the UI.
2. **Runtime settings (UI-owned, stored in PostgreSQL)** — everything a running instance can persist and apply: authentication and OIDC, target/source credentials, proxy settings, retention, caches, timeouts, app URL, and Plex client ID. Edit them through the setup wizard (first boot) and the **Settings** pages afterwards.

The environment is not a live configuration source for UI-owned runtime settings. Legacy environment variables for settings moved to the UI are imported **once** at startup only when the corresponding `config` row is absent (secrets encrypted at rest), with a names-only deprecation warning; after a stored value exists the environment is ignored. Compose therefore forwards only bootstrap variables.

## Quick reference: Bootstrap environment variables

| Variable | Required | Description |
|----------|----------|-------------|
| `DATABASE_USERNAME` | **Yes** | Postgres username. |
| `DATABASE_PASSWORD` | **Yes** | Postgres password. |
| `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME` | No | Database location override (defaults `postgres`, `5432`, `ampy3`). |
| `APP_ENV` | No | Environment label (`production` or `development`). Default: `production` in the Docker image; local runs default to `development`. |
| `SECRET_KEY` | **Yes** (once configured) | Bootstrap fallback master key for session signing and at-rest token encryption, ≥32 chars. The DB-stored `secret_key` row (created by the setup wizard and rotated from **Settings → Security**) takes precedence once setup has completed. |
| `AMPY3_SECRET_WRAP_KEY` | No | Optional deployment-only key that wraps the DB-stored `secret_key` at rest (`wrapped:v1:`). With it set, a database backup alone cannot recover the master key. |
| `APP_URL` | No | Optional initial default for the **App URL** setting (public origin used for OAuth redirects and CORS). Set the live value in **Settings → Server**; the stored DB value takes precedence once saved. |
| `APP_BIND` | No | Compose host bind for the API (`127.0.0.1` by default; use `0.0.0.0` for LAN access). |
| `APP_PORT` | No | Compose container port (default `8000`). |
| `DEBUG` | No | Verbose error responses (`true` in development only; never in production). |
| `CELERY_BROKER_URL` | No | Celery broker URL. Env-only; restart required. |
| `CELERY_RESULT_BACKEND` | No | Celery result backend URL. Env-only; restart required. |
| `CELERY_WORKER_CONCURRENCY` | No | Worker prefork count, ≥1. Env-only; restart required. |
| `CELERY_LOG_LEVEL` | No | Worker log level (`debug`/`info`/`warning`/`error`/`critical`). Bootstrap logging; restart required. |
| `LOG_FORMAT` | No | Log output format, `json` (python-json-logger) or `console`. Bootstrap logging; restart required. |
| `DB_POOL_TIMEOUT_SECONDS` | No | SQLAlchemy pool wait timeout in seconds (default `30`). Env-only; restart required. |
| `DB_STATEMENT_TIMEOUT_MS` | No | Per-connection PostgreSQL statement timeout in ms (default `60000`, `0` disables). Env-only; restart required. |
| `VALKEY_HOST` / `VALKEY_PORT` | No | Valkey host/port for the worker container (Compose defaults `valkey:6379`). |
| `AMPY3_BACKUP_DIR` | No | Output directory for the backup producer (`python -m src.app.backup`); `--output-dir` overrides it. Defaults to `<cwd>/data/backups`. See [Backup & restore](../operations/backup-restore.md). |
| `AMPY3_PG_DUMP_BIN` | No | `pg_dump` binary for the backup producer (major must be >= the server major); `--pg-dump-bin` overrides it. Defaults to `pg_dump` on `PATH`. |

Docker Compose forwards database credentials, `APP_ENV`, `SECRET_KEY`, `AMPY3_SECRET_WRAP_KEY`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `CELERY_WORKER_CONCURRENCY`, `CELERY_LOG_LEVEL`, `LOG_FORMAT`, and the DB pool/statement timeouts from the host environment to both `web` and `worker`, defaulting to the `Settings` defaults when unset. `APP_URL` is forwarded to `web` only as an optional initial default for the App URL setting. `APP_BIND`/`APP_PORT` are consumed by Compose itself, and the backup CLI variables are read from the environment of the backup command. Runtime settings are **not** forwarded: configure them in the Settings UI. Legacy runtime environment variables (such as `OIDC_*` or retention variables) left in an old host environment are imported at most once when no stored value exists and then ignored — see [Legacy environment import](#legacy-environment-import).

## Quick reference: UI-owned runtime settings

All settings below live in the PostgreSQL `config` table and are edited in the Settings UI (secrets are write-only: stored encrypted, never returned to the browser).

| Settings page | Settings (defaults) | Notes |
|---------------|---------------------|-------|
| **Security** | Require authentication (Plex SSO); OIDC/SSO (`enabled`, `issuer URL`, `client ID`, `client secret`, `redirect URI`, `allowed groups`); secret key rotation | OIDC and auth-mode changes apply immediately. The client secret is write-only (blank keeps, non-empty replaces, explicit clear removes). |
| **Server** | App URL (`http://localhost:8000` initially), Plex client ID | App URL is validated and normalized to an origin (`scheme://host[:port]`) and applies immediately. |
| **Infrastructure** | Retention: enabled (`true`), sync-run retention days (`365`), audit-log retention days (`365`), batch size (`500`); caches: source playlist (`300s`), Explore (`900s`); timeouts: YT-DLP (`300s`), Explore (`30s`); session TTL (`168h`, max `8760`) | Retention saves apply immediately in the API; **restart the Celery worker** for worker sweeps to use the new values. Log level/format are read-only deployment facts. |
| **Sources** | YouTube Music authentication (write-only), fetch timeout | Credentials are stored encrypted; only a configured flag is exposed. |
| **Targets** | Plex/Jellyfin server URL, credentials | Target credentials are write-only and stored encrypted. |
| **Network** | Behind reverse proxy, trusted proxy CIDRs | Applied per request; no restart needed. |

### Legacy environment import

The following environment variables are deprecated for runtime configuration and are imported once at API/worker startup only when the corresponding stored row is absent:

- `OIDC_ENABLED`, `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URI`, `OIDC_ALLOWED_GROUPS`
- `HISTORY_RETENTION_ENABLED`, `SYNC_RUN_RETENTION_DAYS`, `AUDIT_LOG_RETENTION_DAYS`, `RETENTION_BATCH_SIZE`
- `YTMUSIC_EXPLORE_TIMEOUT_SECONDS`, `PLEX_CLIENT_ID`

Startup logs a warning naming the deprecated variables (never their values). Once a row exists — including a secret explicitly cleared to an empty value — the environment variable is ignored forever; changing the environment later has no effect. Edit the settings in the UI instead.

## Section: Database

There is no DSN env var. `src/app/settings.py` builds both database URLs from `DATABASE_USERNAME` and `DATABASE_PASSWORD` (host `postgres`, port `5432`, and database `ampy3` are hardcoded) using SQLAlchemy's `URL.create`, so passwords containing `@`, `:`, `/`, or `#` are percent-encoded correctly. `DATABASE_USERNAME` and `DATABASE_PASSWORD` are required in every environment — there is no default DSN. Two SQLAlchemy engines are created from the built URLs:

- **Async** (`asyncpg`) — used by FastAPI request handlers
- **Sync** (`psycopg` v3) — used by Celery workers

When running locally (no Docker), set `DATABASE_USERNAME`/`DATABASE_PASSWORD` to your local Postgres credentials; the host is still hardcoded to `postgres`, so add a `postgres` entry to your hosts file pointing at `127.0.0.1` (or run Postgres in Docker, as in [Local setup](../development/local-setup.md)).

!!! danger "Don't mix session factories"
    FastAPI routes get an `AsyncSession` via the `get_async_session()` dependency in [`src/app/db.py`][app.db]. Celery tasks get a `Session` via [`session_scope`][app.worker.session.session_scope] (or `get_sync_session()`). Using an async session inside a Celery task will deadlock; using a sync session inside an async route will block the event loop.

## Section: Celery / Valkey

Valkey is a Redis-compatible broker. The Compose stack runs Valkey on a private network; you only need to override these if you point Ampy3 at an external broker. These are bootstrap environment variables and require recreating the containers to apply changes:

```bash
CELERY_BROKER_URL=redis://valkey.internal:6379/0
CELERY_RESULT_BACKEND=redis://valkey.internal:6379/1
CELERY_WORKER_CONCURRENCY=2          # tune based on CPU + Plex/Jellyfin rate limits
CELERY_LOG_LEVEL=info                # debug for verbose task logs
LOG_FORMAT=json                      # console for human-readable logs
```

!!! note "Broker, concurrency, and logging require a restart"
    `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `CELERY_WORKER_CONCURRENCY`, `CELERY_LOG_LEVEL`, and `LOG_FORMAT` are read at process startup. They are not editable in the UI; set them as container environment variables and recreate the containers to apply changes. Their current values are shown read-only on **Settings → Infrastructure**.

## Section: YouTube Music

YouTube Music playlists are fetched with the `ytmusicapi` library. Authentication (optional) is configured through **Settings → Sources** in the web UI: paste the ytmusicapi browser/auth JSON there and it is stored encrypted in the app database — no file mounts or cookie env vars.

The sync fetch timeout (`yt_dlp_timeout`, default `300s`) and the shorter interactive Explore timeout (`ytmusic_explore_timeout_seconds`, default `30s`) are UI-owned and edited on **Settings → Infrastructure** (the fetch timeout is also shown on **Settings → Sources**). Caching TTLs (`source_playlist_cache_ttl_seconds`, `explore_cache_ttl_seconds`) and session TTL live on the same page and apply immediately.

## Section: Auth (Plex SSO)

Plex SSO is configured via the setup wizard on first boot and can be changed later from **Settings → Security** (`require_auth`). When authentication is enabled, CORS is restricted to the configured **App URL** (**Settings → Server**) and the web UI redirects unauthenticated users to a Plex SSO flow. Sessions are signed with a key stored in the database. `require_auth` remains `false` by default; Plex SSO and the setup wizard are unchanged.

### Optional OIDC sign-in

Ampy3 can optionally accept OpenID Connect authorization-code sign-in for the single owner. OIDC is disabled by default and is configured in **Settings → Security → SSO / OpenID Connect**. The six settings are stored in the `config` table (the client secret encrypted at rest via the master secret key) and apply immediately after saving:

| Setting | Default | Description |
|---------|---------|-------------|
| `oidc_enabled` | `false` | Turn OIDC on. Requires non-blank issuer, client ID, and redirect URI. |
| `oidc_issuer_url` | empty | Issuer URL; discovery at `<issuer>/.well-known/openid-configuration` must report the same issuer. Must be an absolute http(s) URL. |
| `oidc_client_id` | empty | OIDC client ID. |
| `oidc_client_secret` | empty | Optional client secret for confidential clients (blank for public PKCE clients). Write-only: stored encrypted and never returned; leave the field blank to keep the stored secret, type a value to replace it, or use **Clear stored client secret on save** to remove it. |
| `oidc_redirect_uri` | empty | Registered callback URL, e.g. `https://ampy3.example.test/api/auth/oidc/callback`. Must be an absolute http(s) URL. |
| `oidc_allowed_groups` | empty | Comma-separated allowed groups; blank allows any authenticated subject. Evaluated only from the validated `id_token` `groups` claim. |

The legacy `OIDC_*` environment variables are imported once when the corresponding row is absent and are ignored afterwards (see [Legacy environment import](#legacy-environment-import)). Compose no longer forwards them.

OIDC can claim ownership only when no owner is registered yet (stored as synthetic `owner_plex_user_id` `oidc:<32 hex>` plus `owner_oidc_issuer`/`owner_oidc_subject`); an existing owner is accepted only on exact issuer + subject, a Plex-owned instance rejects OIDC (no auto-linking), and an OIDC-owned instance rejects Plex. OIDC owner sessions carry an empty Plex token (Plex-token endpoints answer cleanly), and logout is local to Ampy3. See [Auth](../guides/auth.md#optional-oidc-sign-in).

!!! note "Release note: `app_url` is normalized to an origin"
    `app_url` (the DB-backed value edited in **Settings → Server**; the `APP_URL` environment variable is only an optional initial default) is validated and normalized to `scheme://host[:port]` at load: any path (sub-path deployments) is dropped, and a stored value carrying embedded credentials, a query string, or a fragment now **fails validation at startup** instead of being silently accepted. If Ampy3 refuses to start after upgrading with such a value in the `config` table, fix **Settings → Server → App URL** to a bare origin (e.g. `https://ampy3.example.test`).

See [Auth](../guides/auth.md) for the full flow.

## Section: App

```bash
APP_ENV=production
DEBUG=false
```

`DEBUG=true` enables verbose error responses from FastAPI — useful in development, **never** in production.

### Security headers

Responses carry `Content-Security-Policy-Report-Only`, `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer` (plus HSTS on HTTPS/production). The CSP is deliberately **Report-Only**: it describes the intended enforcement policy but blocks nothing yet (and, with no report endpoint configured, violations currently surface only in the browser console). Enforcement is a pending one-flag follow-up — renaming the header to `Content-Security-Policy` in `src/app/core/http_middleware.py` — once Report-Only violations from real deployments have been reviewed. See [Monitoring](../operations/monitoring.md#security-headers).

## Section: Reverse proxy

When Ampy3 is served through a reverse proxy, every request reaches the app from the proxy's IP. The Plex PIN endpoint rate-limits by client IP (10 attempts per IP per 5 minutes), so without proper configuration every client behind the proxy shares a single bucket and one user can lock out everyone else.

**Proxy settings are managed in the web UI**: **Settings → Network**. They apply without a container restart.

To enable proxy header reading:

1. Go to **Settings → Network** in the web UI
2. Check "Behind a reverse proxy"
3. Enter your proxy's CIDR ranges (e.g., `10.0.0.0/8`, `192.168.0.0/16`)
4. Click "Save settings"

The app will then read `X-Forwarded-For` headers only from requests originating from the trusted proxy IPs, allowing the rate limiter to work correctly.

### Example configurations

**Docker Compose with a local nginx proxy:**

```bash
# Add to .env or compose.yaml environment
APP_BIND=0.0.0.0
```

Then in **Settings → Network**:
- Enable "Behind a reverse proxy"
- Add `172.17.0.1/32` (or your docker bridge IP) and `127.0.0.1/32`

**Behind Cloudflare:**

Enable proxy mode and add Cloudflare's IP ranges:

```
104.16.0.0/13
104.24.0.0/14
172.64.0.0/13
```

(See [Cloudflare IP ranges](https://developers.cloudflare.com/fundamentals/get-started/reference/network-ports/#ip-addresses) for the current list.)

### Security considerations

- Leave the proxy setting **disabled** (the default) when the app is directly reachable from the internet — enabling proxy header reading without a proper IP allow-list is equivalent to letting any client spoof their IP and bypass the rate limiter.
- Always configure trusted proxy CIDRs when enabling proxy mode — an empty list means the header is not trusted.
- The app validates that requests come from a trusted proxy before reading `X-Forwarded-For`. This prevents spoofing attacks.

## Local development overrides

`tests/conftest.py` `setdefault`s dummy `DATABASE_USERNAME`/`DATABASE_PASSWORD` values before any test module imports, and `pyproject.toml` sets pytest's `pythonpath`, so a bare `pytest` from the repo root works in a clean environment (real CI values are never overridden). Shared real-DB fixtures (`session`, `session_factory`, `sync_db_factory`) also live there. When running locally without Docker, export at least these before launching Uvicorn / Celery:

```bash
export CELERY_BROKER_URL=redis://localhost:6379/0
export CELERY_RESULT_BACKEND=redis://localhost:6379/1
```

See [Local setup](../development/local-setup.md) for the full dev workflow.
