# Configuration

Ampy3 has two categories of configuration:

1. **Deployment environment variables** (required at container startup) — only `DATABASE_USERNAME`, `DATABASE_PASSWORD`, and `APP_URL`.
2. **Runtime configuration** (managed via the web UI, stored in the database) — security settings, target credentials, YouTube Music auth, and network/proxy settings.

On first boot, the setup wizard walks you through initial security configuration. Subsequent changes are made in the **Settings** pages (Sources, Targets, Network).

## Quick reference: Deployment env vars

| Variable | Required | Description |
|----------|----------|-------------|
| `DATABASE_USERNAME` | **Yes** | Postgres username. |
| `DATABASE_PASSWORD` | **Yes** | Postgres password. |
| `APP_URL` | **Yes** | Public URL used for OAuth redirects and CORS. |
| `APP_BIND` | No | Host bind for the API (`127.0.0.1` by default; use `0.0.0.0` for LAN access). |
| `APP_PORT` | No | Container port (default `8000`). |
| `APP_ENV` | No | Environment label (`production` or `development`). Default: `production` (the Docker image sets it; local runs default to `development`). |
| `SECRET_KEY` | **Yes** (once configured) | Master key for session signing and at-rest token encryption, ≥32 chars. The DB-stored `secret_key` row takes precedence over this env value once setup has completed; the env value is the fallback that lets a configured instance boot. |
| `AMPY3_SECRET_WRAP_KEY` | No | Optional deployment-only key that wraps the DB-stored `secret_key` at rest (`wrapped:v1:`). With it set, a database backup alone cannot recover the master key. |
| `AMPY3_BACKUP_DIR` | No | Output directory for the backup producer (`python -m src.app.backup`); `--output-dir` overrides it. Defaults to `<cwd>/data/backups`. See [Backup & restore](../operations/backup-restore.md). |
| `AMPY3_PG_DUMP_BIN` | No | `pg_dump` binary for the backup producer (major must be >= the server major); `--pg-dump-bin` overrides it. Defaults to `pg_dump` on `PATH`. |

Docker Compose forwards all of the above (plus the Celery, pool, and retention variables below) from the host environment to the `web` and `worker` services, defaulting to the values in `src/app/settings.py` when unset. The optional OIDC variables (see [Auth](#section-auth-plex-sso)) are forwarded to `web` only and default to disabled/empty.

## Quick reference: Celery / Valkey (override if using external broker)

| Variable | Default | Description |
|----------|---------|-------------|
| `CELERY_BROKER_URL` | `redis://valkey:6379/0` | Celery broker (Valkey/Redis). Env-only; restart required. |
| `CELERY_RESULT_BACKEND` | `redis://valkey:6379/1` | Celery result backend. Env-only; restart required. |
| `CELERY_WORKER_CONCURRENCY` | `1` | Worker prefork count. ≥1. Env-only; restart required. |
| `HISTORY_RETENTION_ENABLED` | `true` | Daily retention sweep of old sync-run/audit history (the web APScheduler enqueues the worker task). Set `false` to disable. Env-only; restart required. See [Monitoring](../operations/monitoring.md#retention). |
| `SYNC_RUN_RETENTION_DAYS` | `365` | Delete terminal sync runs older than this many days (newest per sync/target always kept). Env-only. |
| `AUDIT_LOG_RETENTION_DAYS` | `365` | Delete audit rows older than this many days. Env-only. |
| `RETENTION_BATCH_SIZE` | `500` | Rows deleted per committed batch in the retention sweep. Env-only. |
| `CELERY_LOG_LEVEL` | `info` | Worker log level (`debug`/`info`/`warning`/`error`/`critical`). |
| `LOG_FORMAT` | `json` | Log output format, `json` (python-json-logger) or `console`. |
| `SOURCE_PLAYLIST_CACHE_TTL_SECONDS` | `300` | TTL for cached source playlist fetches (syncs). ≥1. |
| `EXPLORE_CACHE_TTL_SECONDS` | `900` | TTL for cached Explore content (home, moods, search). ≥1. |
| `YT_DLP_TIMEOUT` | `300` | Per-request YouTube Music fetch timeout in seconds. |

## Section: Database

There is no DSN env var. `src/app/settings.py` builds both database URLs from `DATABASE_USERNAME` and `DATABASE_PASSWORD` (host `postgres`, port `5432`, and database `ampy3` are hardcoded) using SQLAlchemy's `URL.create`, so passwords containing `@`, `:`, `/`, or `#` are percent-encoded correctly. `DATABASE_USERNAME` and `DATABASE_PASSWORD` are required in every environment — there is no default DSN. Two SQLAlchemy engines are created from the built URLs:

- **Async** (`asyncpg`) — used by FastAPI request handlers
- **Sync** (`psycopg` v3) — used by Celery workers

When running locally (no Docker), set `DATABASE_USERNAME`/`DATABASE_PASSWORD` to your local Postgres credentials; the host is still hardcoded to `postgres`, so add a `postgres` entry to your hosts file pointing at `127.0.0.1` (or run Postgres in Docker, as in [Local setup](../development/local-setup.md)).

!!! danger "Don't mix session factories"
    FastAPI routes get an `AsyncSession` via the `get_async_session()` dependency in [`src/app/db.py`][app.db]. Celery tasks get a `Session` via [`session_scope`][app.worker.session.session_scope] (or `get_sync_session()`). Using an async session inside a Celery task will deadlock; using a sync session inside an async route will block the event loop.

## Section: Celery / Valkey

Valkey is a Redis-compatible broker. The Compose stack runs Valkey on a private network; you only need to override these if you point Ampy3 at an external broker.

```bash
CELERY_BROKER_URL=redis://valkey.internal:6379/0
CELERY_RESULT_BACKEND=redis://valkey.internal:6379/1
CELERY_WORKER_CONCURRENCY=2          # tune based on CPU + Plex/Jellyfin rate limits
CELERY_LOG_LEVEL=info                # debug for verbose task logs
SOURCE_PLAYLIST_CACHE_TTL_SECONDS=900
EXPLORE_CACHE_TTL_SECONDS=1800
```

!!! note "Broker and concurrency require a restart"
    `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, and `CELERY_WORKER_CONCURRENCY` are read when the Celery app is constructed. They are not editable in the UI; set them as container environment variables and recreate the containers to apply changes.

## Section: YouTube Music

YouTube Music playlists are fetched with the `ytmusicapi` library. Authentication (optional) is configured through the **Settings → Sources** page in the web UI: paste the ytmusicapi browser/auth JSON there and it is stored in the app database — no file mounts or cookie env vars.

`YT_DLP_TIMEOUT` sets the per-request fetch timeout:

```bash
YT_DLP_TIMEOUT=600
```

## Section: Auth (Plex SSO)

Plex SSO is configured via the setup wizard on first boot. When authentication is enabled, CORS is restricted to `APP_URL` and the web UI redirects unauthenticated users to a Plex SSO flow. Sessions are signed with a key stored in the database. `REQUIRE_AUTH` remains `false` by default; Plex SSO and the setup wizard are unchanged.

### Optional OIDC sign-in (env-only)

Ampy3 can optionally accept OpenID Connect authorization-code sign-in for the single owner. OIDC is disabled by default and is configured only through environment variables forwarded by Compose to the `web` service (never stored in the `config` table, never editable or visible in the Settings UI; env + restart only):

| Variable | Default | Description |
|----------|---------|-------------|
| `OIDC_ENABLED` | `false` | Turn OIDC on. Requires non-blank issuer, client ID, and redirect URI. |
| `OIDC_ISSUER_URL` | empty | Issuer URL; discovery at `<issuer>/.well-known/openid-configuration` must report the same issuer. |
| `OIDC_CLIENT_ID` | empty | OIDC client ID. |
| `OIDC_CLIENT_SECRET` | empty | Optional client secret for confidential clients (blank for public PKCE clients). |
| `OIDC_REDIRECT_URI` | empty | Registered callback URL, e.g. `https://ampy3.example.test/api/auth/oidc/callback`. |
| `OIDC_ALLOWED_GROUPS` | empty | Comma-separated allowed groups; blank allows any authenticated subject. Evaluated only from the validated `id_token` `groups` claim. |

OIDC can claim ownership only when no owner is registered yet (stored as synthetic `owner_plex_user_id` `oidc:<32 hex>` plus `owner_oidc_issuer`/`owner_oidc_subject`); an existing owner is accepted only on exact issuer + subject, a Plex-owned instance rejects OIDC (no auto-linking), and an OIDC-owned instance rejects Plex. OIDC owner sessions carry an empty Plex token (Plex-token endpoints answer cleanly), and logout is local to Ampy3. See [Auth](../guides/auth.md#optional-oidc-sign-in).

!!! note "Release note: `app_url` is normalized to an origin"
    `app_url` (the DB-backed twin of `APP_URL`) is validated and normalized to `scheme://host[:port]` at load: any path (sub-path deployments) is dropped, and a stored value carrying embedded credentials, a query string, or a fragment now **fails validation at startup** instead of being silently accepted. If Ampy3 refuses to start after upgrading with such a value in the `config` table, fix `app_url` to a bare origin (e.g. `https://ampy3.example.com`).

To change authentication settings after setup, use the **Settings → Config** page in the web UI.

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

**Proxy settings are now managed in the web UI**: Settings → Network.

To enable proxy header reading:

1. Go to **Settings → Network** in the web UI
2. Check "Behind a reverse proxy"
3. Enter your proxy's CIDR ranges (e.g., `10.0.0.0/8`, `192.168.0.0/16`)
4. Click "Save settings"
5. **Restart the container** for the changes to take effect

The app will then read `X-Forwarded-For` headers only from requests originating from the trusted proxy IPs, allowing the rate limiter to work correctly.

### Example configurations

**Docker Compose with a local nginx proxy:**

```bash
# Add to .env or compose.yaml environment
APP_BIND=0.0.0.0
```

Then in Settings → Network:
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
- Always configure `TRUSTED_PROXIES` when enabling proxy mode — an empty list means the header is not trusted.
- The app validates that requests come from a trusted proxy before reading `X-Forwarded-For`. This prevents spoofing attacks.

## Local development overrides

`tests/conftest.py` `setdefault`s dummy `DATABASE_USERNAME`/`DATABASE_PASSWORD` values before any test module imports, and `pyproject.toml` sets pytest's `pythonpath`, so a bare `pytest` from the repo root works in a clean environment (real CI values are never overridden). Shared real-DB fixtures (`session`, `session_factory`, `sync_db_factory`) also live there. When running locally without Docker, export at least these before launching Uvicorn / Celery:

```bash
export CELERY_BROKER_URL=redis://localhost:6379/0
export CELERY_RESULT_BACKEND=redis://localhost:6379/1
```

See [Local setup](../development/local-setup.md) for the full dev workflow.