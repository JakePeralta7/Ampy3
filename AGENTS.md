# AGENTS.md

## What this is

Ampy3 syncs YouTube Music playlists to Plex/Jellyfin by matching each source track against your own library with configurable rule graphs. Python/FastAPI backend + React/TypeScript frontend, orchestrated via Docker Compose with Celery workers and Valkey (Redis-compatible).

## Project layout

```
src/                  # Python backend (FastAPI + Celery)
  main.py             # App entrypoint, lifespan, production auth gates, SPA serving
  app/
    api/              # FastAPI route handlers (registered via register_routers)
    auth/             # Plex SSO + optional OIDC authentication (tokens, session middleware)
    core/             # Domain logic: clients/, targets/, sources/, providers/, matching, explore/
    match_rules/      # YAML-based match rule schema, parser, loader, defaults/
    models.py         # ORM models (SQLAlchemy 2.0 mapped_column style)
    schemas/          # Pydantic request/response schemas
    services/         # Service layer with lazy singletons (crypto, config_fingerprint inside)
    worker/           # Celery worker: tasks, pipeline, matcher, context, session
    db.py             # SQLAlchemy engines (async for FastAPI, sync for Celery), init_db
    settings.py       # Pydantic BaseSettings — deployment env vars only, all config from database
    constants.py      # Platform IDs, SENSITIVE_CONFIG_KEYS, interval mapping
web/                  # React SPA (Vite + Tailwind + Biome)
  icons/                # Git submodule: SVG icon set copied into the frontend build
  src/
    features/<domain>/  # Feature components grouped by domain: explore/, playlists/, rules/
    hooks/              # Custom hooks, one per API domain (usePlaylistDetails, useSyncHistory, ...)
    api/<resource>/     # API clients, one folder per backend resource + client.ts HTTP wrapper
    components/
      ui/               # App-only primitives (Ampy3Icon, SourceIcon, TargetSelectDropdown)
      layout/           # Ampy3AppLayout — app-specific wiring for the shared AppLayout
      auth/             # Route guards (ProtectedRoute, RequireServer)
    lib/                # Shared utils/constants/styles (formatTimestamp, getErrorMessage, ...)
    pages/              # Top-level route components
alembic/              # Database migrations (PostgreSQL)
tests/                # Pytest tests
docs/                 # MkDocs site (Material + mkdocstrings), published on Read the Docs
```

## Commands

### Backend (Python)

```bash
# Install the locked environment (uv sync creates .venv; --frozen fails
# if uv.lock is stale, matching CI — do not use an unpinned install)
uv sync --frozen --extra dev

# Lint/format from repo root (CI lints src/ tests/ scripts/ bump_version.py migrate.py docker/)
uv run --frozen --extra dev ruff check src/ tests/ scripts/ bump_version.py migrate.py docker/
uv run --frozen --extra dev ruff format --check src/ tests/ scripts/ bump_version.py migrate.py docker/
uv run --frozen --extra dev ruff format src/ tests/ scripts/ bump_version.py migrate.py docker/

# Run all tests (bare `pytest` works in a clean env: pyproject sets
# pythonpath=["src", "."] and tests/conftest.py setdefaults DATABASE_*)
PYTHONPATH=src uv run --frozen --extra dev pytest

# Optional Dispatch integration acceptance tests (offline, deterministic;
# the live test below is skipped unless an operator supplies an instance and
# never runs in the default suite or CI)
uv run --no-sync python -m pytest tests/test_dispatch_standalone.py tests/test_dispatch_absent_peer.py tests/test_dispatch_conflicts.py tests/test_architecture_layers.py -q
DISPATCH_INTEGRATION=1 DISPATCH_TEST_URL=... DISPATCH_TEST_TOKEN=... uv run --no-sync python -m pytest tests/test_dispatch_live.py -q

# Python dependency lockfiles (uv.lock is the source of truth; the exported
# files are hashed, committed, and used by CI and the Docker build)
uv lock
uv export --frozen --no-dev --no-emit-project --format requirements-txt --hashes \
  --output-file requirements.lock
uv export --frozen --extra dev --no-emit-project --format requirements-txt --hashes \
  --output-file requirements-dev.lock

# Start locally without Docker. All config is database-backed via setup wizard.
# First run: app redirects to /setup to configure system + targets.
PYTHONPATH=src uv run --frozen uvicorn main:app --host 0.0.0.0 --port 8000
```

### Frontend (web/)

```bash
cd web
pnpm install --frozen-lockfile
pnpm run lint        # Biome check
pnpm run format      # Biome format --write
pnpm run build       # tsc -b && vite build
pnpm run check:tokens   # shared-token guardrail (web/src)
pnpm run check:contrast # accent contrast gate (src/accent.css)
pnpm run check:icons     # host-local icon guardrail (see tooling notes below)
pnpm run check:icons:canonical # canonical shared-UI icon check (installed package)
pnpm run test:e2e:320  # Playwright 320px responsive verification (mocked API, no backend)
pnpm run dev         # Vite dev server on :5173 (proxies /api to :8000)
```

### Docker

```bash
docker compose up --build                # Full stack: web, worker, valkey, postgres
# Dev overlay: hot-reload backend + Vite on :5173, sets APP_ENV=development
docker compose -f compose.yaml -f docker-compose.dev.yml up
```

Motd: the overlay builds `web` and `worker` from the `base` target (web runs uvicorn `--reload`) and adds a `frontend` service that runs Vite inside the container.

### Version bump & release

```bash
uv run --frozen python bump_version.py 0.2.0     # Set an explicit version (X.Y.Z)
uv run --frozen python bump_version.py patch     # Increment major | minor | patch
uv run --frozen python bump_version.py check     # Verify all locations agree; edit nothing
```

The app, `ampy3-client` and `ampy3-mcp` share one release version. It is defined in exactly five files (`pyproject.toml`, `src/app/__init__.py`, `web/package.json`, `clients/python/pyproject.toml`, `mcp/ampy3-mcp/pyproject.toml`) plus mcp's exact `ampy3-client==<version>` pin, and all must stay in sync. Root `pyproject.toml` is the source of truth; always use this script instead of editing them by hand. After bumping, refresh the locks, exports and generated API snapshot: run `uv lock` in the root, `clients/python` and `mcp/ampy3-mcp`; regenerate the root `requirements.lock`/`requirements-dev.lock` exports; refresh `web/src/api/openapi.json` with `python tools/export_openapi.py`; and run `pnpm run gen:api` in `web/` only if generated types change. The bumped version must be higher than every existing release tag.

Releasing = commit the bump and refreshed generated files, tag the new `vX.Y.Z` (higher than any existing release tag; `v0.1.0` already exists, so the next unified release starts at a bumped version), and push both: the single shared `v*` tag triggers `.github/workflows/release.yml` (builds and pushes the single `ghcr.io/jakeperalta7/ampy3` app image used by both the `web` and `worker` services, also refreshed to `latest` on main pushes, and creates a GitHub Release), `.github/workflows/publish-ampy3-client.yml` (publishes `ampy3-client` to PyPI after the `pypi-ampy3-client` environment approval) and `.github/workflows/publish-ampy3-mcp.yml` (publishes `ghcr.io/jakeperalta7/ampy3-mcp` after `ghcr-ampy3-mcp` approval, waiting for that exact `ampy3-client` version on PyPI before its Docker build). The legacy per-component tag prefixes are retired for future releases.

### Database migrations

```bash
uv run --frozen python migrate.py bootstrap  # Create/stamp fresh DB, or upgrade existing
uv run --frozen python migrate.py upgrade    # Apply pending Alembic migrations
uv run --frozen python migrate.py autogen    # Generate migration from model changes
uv run --frozen python migrate.py status     # Show current revision
```

Alembic migrations run automatically at API startup via `src/app/db.py:init_db()`: fresh databases are created from ORM metadata and stamped at head; existing (alembic-managed) databases run `upgrade`. The 0.1.0 first public release collapsed migration history to the single no-op baseline `001_orm_schema_baseline`; a database stamped at a removed pre-0.1.0 revision is restamped to that baseline automatically by `init_db()` (data preserved) and upgraded to head. Never run `create_all` against an existing database.

## Key architecture notes

- **PYTHONPATH must include `src/`** (for running the app locally). The Dockerfile sets `PYTHONPATH=/app/src`. Locally, always prefix app commands with `PYTHONPATH=src` when running from repo root. Pytest is the exception: `pyproject.toml` sets `pythonpath=["src", "."]` and `tests/conftest.py` setdefaults `DATABASE_USERNAME`/`DATABASE_PASSWORD`, so bare `pytest` works in a clean env.
- **Dual database engines**: Async (`asyncpg`) for FastAPI routes, sync (`psycopg` v3, selected via `settings.sync_database_url`) for Celery workers. Both in `src/app/db.py`. Never mix session factories.
- **Service container**: `src/app/services/__init__.py` provides lazy singletons via `get_valkey_client()`, `get_ytmusic_client()`, `get_deezer_client()`, `get_sync_target()`, the settings/match-rule/sync service getters, plus `reset_services()` (call in tests). Use these instead of creating clients directly.
- **Plugin registries**: `src/app/core/registry.py` holds the shared `TypeRegistry` base (per-subclass id→class storage), `bind_id` (id assignment that rejects a mismatched class-body declaration), and `autoload` (recursive submodule import that fires the registration decorators). Four domains subclass it: targets (`@register_target` / `@target_factory`), sources (`@register_source`), Explore providers (`@register_explore_provider`), and match-rule nodes (`@register_node`). Each domain package's `__init__.py` calls `autoload(__path__, __name__)`, so dropping a module or package into that directory registers it on startup — no manual import list to maintain.
- **Target registry**: Sync targets (Plex, Jellyfin) register via `@target_factory` in `src/app/core/targets/` and are cached with a config fingerprint (see Gotchas). `get_sync_target("Plex")` returns an instance; a `config` table write invalidates cached instances.
- **Optional Dispatch integration**: standalone-first and off by default; core sync, Explore and health never depend on it. `src/app/core/integrations/` holds the import-disciplined framework (`base.py`/`registry.py` import no services and boot nothing; the Dispatch adapter under `dispatch/` imports services/models/crypto/audit lazily — enforced by `tests/test_architecture_layers.py`) plus grouping, managed-block, subtask, reconcile and audit/correlation modules. `services/integration_service.py` owns connection persistence and the durable delivery outbox (per-run/manual-push deliveries, bounded retries, circuit breaker, `after_sync_completed` hook; `worker/integration_tasks.py` runs it and the daily sweep), `api/integrations.py` is the CSRF-protected UI-owned settings surface (`Settings → Connections`), and `docs/integrations/dispatch.md` is the operator documentation. The live smoke test is opt-in only (`tests/test_dispatch_live.py`, skipped without `DISPATCH_INTEGRATION=1`, `DISPATCH_TEST_URL` and `DISPATCH_TEST_TOKEN`); no hostnames, tokens or CA material are committed, and the measured pilot remains operator-gated rather than claimed in automated tests.
- **Source registry**: Music sources (YouTube Music, Deezer) register in `src/app/core/sources/`.
- **Shared source clients**: `src/app/core/clients/` holds one cached client per platform (`YouTubeMusicClient`, `DeezerClient`) used by **both** the sync sources and the Explore providers. Caching lives inside the client — Valkey keys `{source}:{method}:{...}`; playlist fetches use `SOURCE_PLAYLIST_CACHE_TTL_SECONDS`, Explore content `EXPLORE_CACHE_TTL_SECONDS`. YT home keys are annotated with a session fingerprint, so a re-auth never serves the previous session's personalised feed.
- **Secrets at rest**: sensitive `config` keys (`plex_token`, `jellyfin_api_key`, `ytmusic_auth`, `owner_plex_token`) are Fernet-encrypted. Read them via `decrypt_token()` in `src/app/services/crypto.py`; never treat stored ciphertext as a token. Encrypted values are never returned to the UI — only `*_set` booleans.
- **Settings**: UI-owned runtime settings live in the PostgreSQL `config` table and are edited through the setup wizard / Settings UI only: `require_auth`, `app_url`, `plex_client_id`, OIDC, retention, timeouts/caches/limits (`max_bulk_operations`), source/target credentials, network proxy, and the startup-bound logging/worker/DB knobs (`celery_log_level`, `log_format`, `celery_worker_concurrency`, `db_pool_timeout_seconds`, `db_statement_timeout_ms`). Bootstrap/deployment env vars are the only live env configuration (`ENV_ONLY_CONFIG_KEYS`): database connection (`DATABASE_HOST`/`PORT`/`NAME`/`USERNAME`/`PASSWORD`), `APP_ENV`, `DEBUG`, `AMPY3_SECRET_WRAP_KEY`, Celery broker/result backend, and Valkey wiring (`VALKEY_HOST`/`VALKEY_PORT`). `SECRET_KEY` is setup-owned: it is filtered from env and never auto-imported (importing it would bypass the setup wizard); `secret_key` in the config table is the only live master key. **Every** UI-owned key (static keys + factory target keys) is filtered out of the Settings env/dotenv sources; legacy env vars are imported once at startup only when the row is absent (validated/normalized, sensitive values encrypted, names-only warning), never override stored rows, and are ignored afterwards. Secrets are Fernet-encrypted at rest; requests treat omitted/blank as keep, non-empty as replace, explicit JSON null as clear (sensitive keys expose only `*_set` booleans). Save responses report additive `restart_required` keys: retention knobs apply live in API/scheduler but need a Celery worker restart for sweeps; `celery_worker_concurrency` applies on worker restart; `celery_log_level`/`log_format` and `db_pool_*`/`db_statement_timeout_ms` are applied at API and worker startup (engine rebuild / logging setup in lifespan and worker_init). `max_bulk_operations` applies live in the API schemas.
- **Optional OIDC sign-in**: six UI-owned runtime settings (`oidc_enabled`, `oidc_issuer_url`, `oidc_client_id`, `oidc_client_secret` write-only, `oidc_redirect_uri`, `oidc_allowed_groups`) are stored in the `config` table (secret encrypted) and edited in Settings → Security; `oidc_enabled=false` by default and `oidc_configured` needs enabled + issuer/client_id/redirect_uri (secret optional for public PKCE clients). `app.auth.oidc_router` serves `/api/auth/oidc/{config,login,callback}` (PKCE S256, signed 5-minute state cookie, RS256-family JWKS id_token validation, allowed-groups gate from validated id_token `groups` only). OIDC can claim the single owner only when none exists (`owner_plex_user_id=oidc:<32hex>` plus `owner_oidc_issuer`/`owner_oidc_subject`), never auto-links a Plex owner, and a stored owner matches only exact issuer + subject; OIDC sessions carry an empty Plex token and logout is Ampy3-local. `require_auth`/Plex SSO defaults are unchanged.
- **CORS**: When `require_auth=true`, only the configured `app_url` origin (Settings → Server) is allowed. Otherwise `*` (no credentials).
- **Docs site**: MkDocs + Material + mkdocstrings under `docs/` (built to `site/`, wired via `.readthedocs.yaml`; RTD builds with the conda-forge Python 3.15 environment in `environment.yml`). `dev` building needs the `docs` extra (`uv sync --frozen --extra docs` then `uv run --frozen --extra docs mkdocs serve`, matching CI). `docs/development/architecture.md` has deeper backend context than this file.
- **SPA serving**: `src/main.py` mounts `web/dist/` as static and serves `index.html` for non-API routes. Build the frontend before running the API if you want the UI.
- **Frontend dev server**: Vite on `:5173` proxies `/api` to `:8000`. No API key or auth needed in dev. App redirects to setup wizard if not configured.
- **pnpm only**: The frontend uses pnpm (`packageManager` pinned in `web/package.json`, consumed by Corepack/CI). Do not add `package-lock.json` — it is git-ignored; install with `pnpm install --frozen-lockfile`.
- **Shared UI components**: `@jakeperalta7/ui-components` is an exact-pinned dependency in `web/package.json` (`2.2.0`), installed from the public npm registry with no authentication; `web/icons` remains a Git submodule holding the SVG icon set (Docker copies it, Biome excludes it). Import shared primitives/layouts from `@ui`; app-specific icons and wiring stay in `web/src/components`. `web/src/globals.css` imports the shared tokens/theme and registers `@source '../node_modules/@jakeperalta7/ui-components/src'`. Update deliberately by bumping the exact pin and re-running `pnpm install`; the lockfile is the source of truth. Since 2.0.0 the error parser is canonical-only (`title`, string `detail`, `code`, `request_id`, `errors` array; legacy `message`/`fields`/errors-map shapes fall back to the HTTP status text), and the frontend error contract test consumes the shared `test/errorEnvelopes` table while `web/src/test/error-envelopes.contract.json` remains backend-only.
- **pytest asyncio_mode**: Set to `"auto"` in `pyproject.toml` — no need for `@pytest.mark.asyncio`.
- **Generated API types**: `web/src/api/schema.d.ts` is generated from the committed `web/src/api/openapi.json` (`openapi-typescript` 7.13.0 in the `web/gen-api` workspace package; the app itself runs TypeScript 7, which that version does not support). After changing a route or schema, run `python tools/export_openapi.py`, then `pnpm run gen:api` in `web/`, and commit both outputs. CI fails when either is stale (backend `--check`; frontend gen + `git diff`). Hand-written SPA types are not migrated yet.
- **conftest.py exists** (`tests/conftest.py`): it setdefaults the required `DATABASE_USERNAME`/`DATABASE_PASSWORD` env vars before test-module import (so bare `pytest` works clean-env) and provides shared real-DB fixtures hoisted from the modules that defined them locally — `session` (async SQLite, from `test_schedule_service.py`), `session_factory` (FK-enforcing async, from `test_session_revocation.py`, also points `auth.tokens` at the test engine), and `sync_db_factory` (sync SQLite for worker paths). PostgreSQL-gated tests (migrations, Celery E2E) key off `AMPY3_TEST_DATABASE_URL`.

## Lint / format config

- **Python**: Ruff (`pyproject.toml`). Line length 100. Target py315. Ruff selects: E, F, I, N, W, UP, B, SIM. Ignores `F401`.
- **Frontend**: Biome (`web/biome.json`). Space indent, line width 100. Recommended preset; the shared a11y rule set is set to `error` and none are disabled (several non-a11y rules are downgraded to `warn`).
- **Frontend tooling adoption (pattern Wave 1 F7/F8)**: `web/tsconfig.json` extends `@jakeperalta7/ui-components/tooling/tsconfig.base.json` and `web/biome.json` extends `@jakeperalta7/ui-components/tooling/biome.base.json`; `web/vite.config.ts` and `web/vitest.config.ts` use the shipped `createHostViteConfig` / `createHostVitestConfig` factories. Host-retained tsconfig options are commented in `tsconfig.json` (location-sensitive `paths` stay host-side and point at the installed package src; deliberately no `types` field and no new strict flags - `noFallthroughCasesInSwitch`/`forceConsistentCasingInFileNames` remain off, as before). Biome config is strict JSON (the parser rejects comments), so base deviations are recorded here: `correctness.noUnusedVariables` stays `error`; `javascript.formatter.quoteStyle` stays `"double"` (the base `single` target would flag 120 of 129 checked files at adoption - that reformat is a separate future wave, not bundled here; remove this override in that wave); `correctness.useExhaustiveDependencies` `warn` is inherited from the base, not redeclared (it equals the previous host level). Ampy3 special cases are factory parameters, documented in `web/vite.config.ts` (env-resolved `proxyTarget`, `theme.fileName` `theme.js`, regex alias, tailwind-before-react plugin order, explicit `nodeModulesDir`) and `web/vitest.config.ts` (fragment `restoreMocks`/`clearMocks` defaults pinned back to `false` to preserve previous semantics; explicit `nodeModulesDir`). `web/index.html` carries the shipped snippet in Ampy3 variant form: color-scheme meta plus a `%BASE_URL%theme.js` script tag (canonical `ui-components:theme` key; `theme.js` filename kept per the factory parameterization).
- tsconfig `include` stays `["src"]`, as before: the vite/vitest configs remain outside the tsconfig program.
- Icons: `pnpm run check:icons` is the host-local check and stays wired unchanged (every `src/lib/icons.ts` URL must exist in `web/icons`; no `.svg` anywhere under `src/` or `public/`; `web/public/` may hold only `.gitkeep`). `pnpm run check:icons:canonical` additionally runs the canonical shared-UI check from the installed package with `--no-favicon`, matching the `.gitkeep`-only public rule (canonical default would exempt a favicon here). No host-local icon rule was retired.
- Build hygiene: `web/coverage/` left behind by `pnpm run test:coverage` is picked up by Tailwind automatic content detection (the coverage HTML contains utility candidates such as `border-border`), which changes the built CSS (an extra `--color-border` theme custom property and renamed hashed assets) even though sources are unchanged. Delete `web/coverage/` before `pnpm run build` after a coverage run. CI is unaffected (coverage and the Docker build run in separate fresh jobs).
- **TypeScript type check**: `pnpm run typecheck` in `web/` (`tsc -b`; CI runs this separately from Biome, and `pnpm run build` runs it first).
- **mypy**: Strict config exists (`pyproject.toml`). CI runs `mypy --strict` on a ratchet list of modules that already pass (7 modules; baseline in `pyproject.toml` `[tool.ampy3] mypy_ratchet`, mirrored in the CI `type-check` job and guarded by `tests/test_ci_integrity.py`); add a module to both lists only after fixing it, never remove one.
- **No pre-commit hooks** in this repo.

## Gotchas

- **CSRF (signed double-submit)**: every mutating `/api` request must echo the `ampy3_csrf` cookie in the `X-CSRF-Token` header; the token is an HMAC-signed nonce bound to the session id (the `local` stub id when auth is off, `anonymous` pre-session), verified with a domain-separated key derived from the master secret (`src/app/auth/csrf.py`). The middleware re-issues the cookie whenever the presented token fails verification for the current binding, and login/logout/secret-rotation rotate it explicitly; cookie max-age equals the session TTL. While unconfigured (no secret to sign with) it falls back to plain double-submit equality — every non-setup route is still denied 401 by the gate. The SPA treats the token as opaque (`web/src/api/client.ts`). Login/callback/setup endpoints are exempt because they run before a token can exist. Security headers (CSP Report-Only, nosniff, Referrer-Policy, HSTS on https/production) and the 2 MB request-body cap are applied by the outermost ASGI middlewares in `src/app/core/http_middleware.py`; flipping CSP to enforced is a one-header change there once Report-Only violations are reviewed (the pre-paint theme script is the external same-origin `/theme.js`, not inline).

- **Fail-closed startup**: a configured instance (a `secret_key` config row exists) refuses to start without a usable stored master key (`secret_key` row) of ≥32 chars, in any `APP_ENV` (`production`/`development`, case-insensitive). The stored master key keys both session signing and at-rest token encryption, and an empty secret is a hard error for session signing. `SECRET_KEY` env is not live config and is never auto-imported. A fresh install (no `secret_key` row) boots only into the setup wizard: while unconfigured every `/api/*` route except the setup POST is denied (401), and setup requires the one-time per-boot bootstrap token printed to the server log at startup, rotated per restart and burned once setup completes. `require_auth=false` is reachable only as a persisted post-setup choice.
- **No .env file**: All configuration is database-backed. Only two deployment env vars are required: `DATABASE_USERNAME` and `DATABASE_PASSWORD` (read at startup to construct the database URL). All other config (secret_key, plex_host, require_auth, etc.) is set via the setup wizard and stored encrypted in the `config` table.
- **Audit attribution**: `AuditLog.actor_user_id` is set from the session middleware (the `local` stub when `REQUIRE_AUTH=false`) and explicitly by the worker (`actor_user_id=user_id`, the sync owner); `log_event(actor_user_id=None)` writes a genuinely unattributed row (the parameter defaults to a sentinel meaning "use context"). The audit list shows the caller's own entries plus NULL-actor rows only for `SYSTEM_EVENT_TYPES` in `services/audit.py` (setup completion, owner claim, rejected logins, sampled security rejections); middleware 401/CSRF 403 and WebSocket rejections are audited via the sampled `log_security_event` (max 10 rows/event-type/minute in-process) so attackers cannot flood the audit table.
- **Task → sync lookup**: `src/app/services/sync_tasks.py` keeps the reverse key `task_id → sync_id` after a task finishes (it only expires) so `/api/v1/syncs/status/{task_id}` keeps working; the revocation set entry is removed. FastAPI handlers use the async Valkey client (`get_sync_id_for_task_async`) — never the blocking one.
- **Database connection**: `DATABASE_USERNAME` and `DATABASE_PASSWORD` env vars are required; they are read at startup to construct the database URL. Host, port, and db name default to `postgres`/`5432`/`ampy3` and may be overridden via `DATABASE_HOST`/`DATABASE_PORT`/`DATABASE_NAME` (honoured by the settings and the web entrypoint; the worker entrypoint honours `DATABASE_HOST`/`DATABASE_NAME`). To use different credentials, set these env vars when running compose or in your shell environment. The `alembic.ini` placeholder URL is overridden at runtime — never edit it directly.
- **Token decryption fails loudly**: `decrypt_token` raises `DecryptionError` for non-Fernet or foreign-key material — e.g. after rotating `SECRET_KEY` or running with config written by a different key. Never migrate stored values to plaintext; re-encrypt them under the current key instead.
- **`put_settings` no-churn**: Fernet is non-deterministic, so `api/settings.py` skips re-encrypting an unchanged plaintext token. Writing a target-relevant config row (`plex_host`/`plex_token`/`jellyfin_*`/`secret_key` — see `TARGET_FINGERPRINT_KEYS`) changes the **config fingerprint** (`config_fingerprint.py` — length-prefixed SHA-256 over those keys only), which invalidates cached target instances (`TargetService.get_target_async` also self-checks it); writes to unrelated keys no longer churn targets.
- **YouTube Music authentication** is configured entirely through the **Sources** settings page. The pasted ytmusicapi browser/auth JSON is stored encrypted in the `config` table under `ytmusic_auth` (never returned to the UI — only `ytmusic_auth_set` is). No `cookies/` mount or `YT_DLP_COOKIES` env is used anymore; the YouTube Music source and Explore provider both consume it via `src/app/services/ytauth.py`, which normalises it into the flat headers dict `ytmusicapi` expects (no temp file on disk).
- Containers run as the non-root `appuser` (see `Dockerfile`). The dev overlay (`docker-compose.dev.yml`) overrides `user: "0:0"` so hot-reload can write bytecode.
- Python 3.15 (PEP 758) allows `except A, B:` without parens; ruff targets py315 so it strips the "redundant" parens — don't re-add them or `ruff format --check` fails.
- Celery workers use the **sync** SQLAlchemy engine; the API uses async. Do not mix session factories.
- `F401` (unused imports) is intentionally ignored in Ruff config.
- CI runs `ruff format --check` (not just `ruff check`) over `src/ tests/ scripts/ bump_version.py migrate.py docker/` — ensure code is formatted before pushing. There is no pytest exit-5 tolerance: an empty collection fails CI. Backend coverage floor is `--cov-fail-under=76` in the `test` job (measured 77.37% on 2026-12-13 in the locked env); the frontend gate lives in `web/vitest.config.ts` thresholds (measured baseline 2026-12-13: statements 38.45%, branches 31.03%, functions 31.81%, lines 39.68%).

## Toolchain baseline and exceptions

The ecosystem baseline is recorded in the hub's `docs/toolchain-baseline.md`
(XAPP-09/EAB-8). Dependency updates use Dependabot
(`.github/dependabot.yml`) with the ecosystem groups `python` (uv), `npm`
(`/web`), `docker`, `docker-compose`, `github-actions` and `submodules`;
there is no Renovate config and no local `docs/toolchain.md`.

Exceptions from the ecosystem baseline:

- `uv`: five CI jobs (`lockfile`, `python-client`, `ampy3-mcp`, `docs`,
  `dependency-audit`) plus the `publish-ampy3-client.yml` build job pin the
  uv CLI to `0.14.0` through `setup-uv` (`version: "0.14.0"`), although the
  action itself is the canonical
  `v10.4.2@36300bab3f61b84e19f32b6bd26b7897f3c7e951`. Both the client and MCP
  build backends require `uv_build>=0.14.0,<0.15` and emit pax source
  distributions instead of the deprecated GNU-tar headers.
- `Python floor`: `requires-python = ">=3.15"` is ahead of the baseline
  `>=3.14`; the 3.15 runtime matches CI and the image.

Dependabot updates `uv.lock` only; after merging a uv PR, re-export
`requirements.lock` / `requirements-dev.lock` as documented in `AGENTS.md`, or
the lockfile CI job fails.
