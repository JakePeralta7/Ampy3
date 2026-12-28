# Configuration

Ampy3 separates deployment bootstrap settings from runtime settings:

1. **Bootstrap / deployment environment variables** — database connection, process/environment labels, Celery/Valkey broker wiring, and the encryption wrap key. These are read at process start and never edited in the UI.
2. **Runtime settings (UI-owned, stored in PostgreSQL)** — everything a running instance can persist and apply: authentication and OIDC, target/source credentials, proxy settings, retention, caches, timeouts, app URL, Plex client ID, logging level/format, worker concurrency, DB pool/statement timeouts, and the bulk-operation limit. Edit them through the setup wizard (first boot) and the **Settings** pages afterwards.

The environment is **not** a live configuration source for ANY UI-owned runtime setting (including the pre-existing auth/proxy/timeout/cache/target keys, `secret_key`, and the startup-bound logging/concurrency/DB-timeout knobs). Every UI-owned key is filtered out of the Settings env/dotenv source. Legacy environment variables for UI-owned settings are imported **once** at startup only when the corresponding `config` row is absent (validated/normalized; secrets encrypted at rest), with a names-only deprecation warning; after a stored value exists (or for an explicitly cleared secret) the environment is ignored forever. `SECRET_KEY` is setup-owned and is never auto-imported (importing it would bypass the first-run setup wizard/token gate); any value in the environment is ignored with a names-only warning. Compose therefore forwards only bootstrap variables.

## Quick reference: Bootstrap environment variables

| Variable | Required | Description |
|----------|----------|-------------|
| `DATABASE_USERNAME` | **Yes** | Postgres username. |
| `DATABASE_PASSWORD` | **Yes** | Postgres password. |
| `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME` | No | Database location override (defaults `postgres`, `5432`, `ampy3`). |
| `APP_ENV` | No | Environment label (`production` or `development`). Default: `production` in the Docker image; local runs default to `development`. |
| `AMPY3_SECRET_WRAP_KEY` | No | Optional deployment-only key that wraps the DB-stored `secret_key` at rest (`wrapped:v1:`). With it set, a database backup alone cannot recover the master key. |
| `APP_BIND` | No | Compose host bind for the API (`127.0.0.1` by default; use `0.0.0.0` for LAN access). |
| `APP_PORT` | No | Compose container port (default `8000`). |
| `DEBUG` | No | Verbose error responses (`true` in development only; never in production). |
| `CELERY_BROKER_URL` | No | Celery broker URL. Bootstrap; restart required. |
| `CELERY_RESULT_BACKEND` | No | Celery result backend URL. Bootstrap; restart required. |
| `VALKEY_HOST` / `VALKEY_PORT` | No | Valkey host/port for the worker container (Compose defaults `valkey:6379`). |
| `AMPY3_BACKUP_DIR` | No | Output directory for the backup producer (`python -m app.backup`); `--output-dir` overrides it. Defaults to `<cwd>/data/backups`. See [Backup & restore](../operations/backup-restore.md). |
| `AMPY3_PG_DUMP_BIN` | No | `pg_dump` binary for the backup producer (major must be >= the server major); `--pg-dump-bin` overrides it. Defaults to `pg_dump` on `PATH`. |

Docker Compose forwards database connection variables (`DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`), `APP_ENV`, `DEBUG`, `AMPY3_SECRET_WRAP_KEY`, `CELERY_BROKER_URL`, and `CELERY_RESULT_BACKEND` from the host environment to both `web` and `worker`, defaulting to the `Settings` defaults when unset (`worker` also receives `VALKEY_HOST`/`VALKEY_PORT`). `APP_BIND`/`APP_PORT` are consumed by Compose itself, and the backup CLI variables are read from the environment of the backup command. Runtime settings — including logging level/format, worker concurrency, DB pool/statement timeouts, retention, OIDC, app URL, auth/proxy/timeouts/caches, and target/source credentials — are **not** forwarded: configure them in the Settings UI. `SECRET_KEY` is not forwarded or read: the master key is setup-owned (`secret_key` row created by the setup wizard and rotated from **Settings → Security**). Legacy runtime environment variables left in an old host environment are imported at most once when no stored value exists and then ignored — see [Legacy environment import](#legacy-environment-import).

## Quick reference: UI-owned runtime settings

All settings below live in the PostgreSQL `config` table and are edited in the Settings UI (secrets are write-only: stored encrypted, never returned to the browser). Each Settings page saves and discards its own form; leaving a page with unsaved changes (including a typed secret) asks for confirmation. See [Settings UX contract](../development/settings-ux.md).

| Settings page | Settings (defaults) | Notes |
|---------------|---------------------|-------|
| **Security** | Require authentication (Plex SSO); OIDC/SSO (`enabled`, `issuer URL`, `client ID`, `client secret`, `redirect URI`, `allowed groups`); secret key rotation | OIDC and auth-mode changes apply immediately. The client secret is write-only (blank keeps, non-empty replaces, explicit clear removes). |
| **Server** | App URL (`http://localhost:8000` default until saved), Plex client ID | App URL is validated and normalized to an origin (`scheme://host[:port]`) and applies immediately; legacy `APP_URL` is imported once when no stored row exists and ignored afterwards. |
| **Infrastructure** | Retention: enabled (`true`), sync-run retention days (`365`), audit-log retention days (`365`), batch size (`500`); caches: source playlist (`300s`), Explore (`900s`); timeouts: YT-DLP (`300s`), Explore (`30s`); session TTL (`168h`, max `8760`); bulk-operation limit (`100`, max `1000`); logging: log level (`info`), log format (`json`); worker concurrency (`1`); DB pool timeout (`30s`); DB statement timeout (`60000ms`, `0` disables) | Retention saves apply immediately in the API/scheduler process; **restart the Celery worker** for worker sweeps to use the new values. Log level/format apply after the **API and Celery worker restart**. Worker concurrency applies after the **Celery worker restarts**. DB pool/statement timeouts are persisted immediately and applied when the **API and Celery worker restart** (startup rebuilds the engines). Bulk-operation limit applies immediately. Save responses list affected keys in additive `restart_required` metadata and the UI shows an accurate restart notice. |
| **Sources** | YouTube Music authentication (write-only), fetch timeout | Credentials are stored encrypted; only a configured flag is exposed. |
| **Targets** | Plex/Jellyfin server URL, credentials | Target credentials are write-only and stored encrypted. |
| **Network** | Behind reverse proxy, trusted proxy CIDRs | Applied per request; no restart needed. |
| **Trusted CAs** | Custom certificate authority PEM bundles (list/add/view/delete) | Stored in PostgreSQL and loaded into a per-process in-memory TLS trust context at API/worker startup, on CA create/delete, and before target operations/tests and worker sync tasks; cached Plex/Jellyfin target clients are invalidated when trust changes, so no env var, bundle file or restart is needed. Applies to Lidarr, OIDC, Plex and Jellyfin outbound TLS in addition to public roots; re-run **Test connection** after adding a CA. |

### Legacy environment import

Environment variables are deprecated for **every** UI-owned runtime setting and are imported once at API/worker startup only when the corresponding stored row is absent. The imported value is validated/normalized with the same rules as the Settings API, sensitive values are encrypted at rest with the working master key, and invalid or blank values are skipped with a names-only warning. Existing stored rows are never overridden.

- Auth/security/server: `REQUIRE_AUTH`, `APP_URL` (validated and origin-normalized), `PLEX_CLIENT_ID`, `SESSION_TTL_HOURS`
- Network/proxy: `BEHIND_PROXY`, `TRUSTED_PROXIES`
- OIDC: `OIDC_ENABLED`, `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URI`, `OIDC_ALLOWED_GROUPS`
- Retention: `HISTORY_RETENTION_ENABLED`, `SYNC_RUN_RETENTION_DAYS`, `AUDIT_LOG_RETENTION_DAYS`, `RETENTION_BATCH_SIZE`
- Caches/timeouts/limits: `SOURCE_PLAYLIST_CACHE_TTL_SECONDS`, `EXPLORE_CACHE_TTL_SECONDS`, `YT_DLP_TIMEOUT`, `YTMUSIC_EXPLORE_TIMEOUT_SECONDS`, `MAX_BULK_OPERATIONS`
- Logging/worker/DB pool: `CELERY_LOG_LEVEL`, `LOG_FORMAT`, `CELERY_WORKER_CONCURRENCY`, `DB_POOL_TIMEOUT_SECONDS`, `DB_STATEMENT_TIMEOUT_MS`
- Source/target credentials and fields: `YTMUSIC_AUTH`, `PLEX_HOST`, `PLEX_TOKEN`, `JELLYFIN_SERVER_URL`, `JELLYFIN_API_KEY`, `JELLYFIN_USER_ID` (plus any target factory's config keys)

`SECRET_KEY` is **not** imported: the setup wizard owns the master key, and auto-importing the env var would bypass the first-run setup/token gate. A `SECRET_KEY` value in the environment is ignored with a names-only warning.

Startup logs a warning naming the deprecated variables (never their values). Once a row exists — including a secret explicitly cleared to an empty value — the environment variable is ignored forever; changing the environment later has no effect. Edit the settings in the UI instead.

## Section: Database

There is no DSN env var. `app/settings.py` builds both database URLs from `DATABASE_HOST` (default `postgres`), `DATABASE_PORT` (default `5432`), `DATABASE_NAME` (default `ampy3`), `DATABASE_USERNAME`, and `DATABASE_PASSWORD` using SQLAlchemy's `URL.create`, so passwords containing `@`, `:`, `/`, or `#` are percent-encoded correctly. `DATABASE_USERNAME` and `DATABASE_PASSWORD` are required in every environment — there is no default DSN. Two SQLAlchemy engines are created from the built URLs:

- **Async** (`asyncpg`) — used by FastAPI request handlers
- **Sync** (`psycopg` v3) — used by Celery workers

The DB pool timeout and per-connection statement timeout are UI-owned startup-bound settings stored in the config table (**Settings → Infrastructure**), not env configuration. Engines are initially constructed with the code defaults to reach Postgres and run migrations/read the config table; API and worker startup then rebuild both engines with the stored `db_pool_timeout_seconds` / `db_statement_timeout_ms` values before serving requests or processing tasks, so saved changes apply after the API and Celery worker restart.

When running locally (no Docker), set `DATABASE_HOST=127.0.0.1` plus `DATABASE_USERNAME`/`DATABASE_PASSWORD` to your local Postgres credentials (or run Postgres in Docker, as in [Local setup](../development/local-setup.md)).

!!! danger "Don't mix session factories"
    FastAPI routes get an `AsyncSession` via the `get_async_session()` dependency in [`app/db.py`][app.db]. Celery tasks get a `Session` via [`session_scope`][app.worker.session.session_scope]. Using an async session inside a Celery task will deadlock; using a sync session inside an async route will block the event loop.

## Section: Celery / Valkey

Valkey is a Redis-compatible broker. The Compose stack runs Valkey on a private network; you only need to override these if you point Ampy3 at an external broker. The broker and result backend URLs are bootstrap environment variables and require recreating the containers to apply changes:

```bash
CELERY_BROKER_URL=redis://valkey.internal:6379/0
CELERY_RESULT_BACKEND=redis://valkey.internal:6379/1
```

Worker concurrency and logging are UI-owned runtime settings stored in the config table and edited on **Settings → Infrastructure**:

- **Log level** (`celery_log_level`, default `info`) and **log format** (`log_format`, default `json`): applied when the API and Celery worker processes start. Save persists immediately; **restart the API and Celery worker** to apply.
- **Worker concurrency** (`celery_worker_concurrency`, default `1`): applied when the Celery worker process starts. Save persists immediately; **restart the Celery worker** to apply.

Legacy `CELERY_WORKER_CONCURRENCY`, `CELERY_LOG_LEVEL`, and `LOG_FORMAT` environment variables are imported once at startup only when no stored row exists and are ignored afterwards; Compose no longer forwards them.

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
    `app_url` (the DB-backed value edited in **Settings → Server**; legacy `APP_URL` is imported once only when no stored row exists and ignored afterwards) is validated and normalized to `scheme://host[:port]` at load: any path (sub-path deployments) is dropped, and a stored value carrying embedded credentials, a query string, or a fragment now **fails validation at startup** instead of being silently accepted. If Ampy3 refuses to start after upgrading with such a value in the `config` table, fix **Settings → Server → App URL** to a bare origin (e.g. `https://ampy3.example.test`).

See [Auth](../guides/auth.md) for the full flow.

## Section: App

```bash
APP_ENV=production
DEBUG=false
```

`DEBUG=true` enables verbose error responses from FastAPI — useful in development, **never** in production.

### Security headers

Responses carry `Content-Security-Policy-Report-Only`, `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer` (plus HSTS on HTTPS/production). The CSP is deliberately **Report-Only**: it describes the intended enforcement policy but blocks nothing yet (and, with no report endpoint configured, violations currently surface only in the browser console). Enforcement is a pending one-flag follow-up — renaming the header to `Content-Security-Policy` in `app/core/http_middleware.py` — once Report-Only violations from real deployments have been reviewed. See [Monitoring](../operations/monitoring.md#security-headers).

## Section: Reverse proxy

When Ampy3 is served through a reverse proxy, every request reaches the app from the proxy's IP. The Plex PIN endpoint rate-limits by client IP (10 attempts per IP per 5 minutes), so without proper configuration every client behind the proxy shares a single bucket and one user can lock out everyone else.

**Proxy settings are managed in the web UI**: **Settings → Network**. They apply without a container restart.

![Settings — Network](../assets/screenshots/settings-network.png)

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
