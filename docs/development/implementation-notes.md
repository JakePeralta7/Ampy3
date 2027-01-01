# Implementation notes and gotchas

Longer backend, tooling and operational notes moved out of the root
`AGENTS.md` so it stays a concise map. Paths are relative to the repository
root; the deployable app lives in flat `app/`.

## Backend architecture notes

- **Dual database engines**: Async (`asyncpg`) for FastAPI routes, sync
  (`psycopg` v3, selected via `settings.sync_database_url`) for Celery workers.
  Both in `app/db.py`. Never mix session factories.
- **Service container**: `app/services/__init__.py` provides lazy singletons via
  `get_valkey_client()`, `get_ytmusic_client()`, `get_deezer_client()`,
  `get_sync_target()`, the settings/match-rule/sync service getters, plus
  `reset_services()` (call in tests). Use these instead of creating clients
  directly.
- **Plugin registries**: `app/core/registry.py` holds the shared `TypeRegistry`
  base (per-subclass id→class storage), `bind_id` (id assignment that rejects a
  mismatched class-body declaration), and `autoload` (recursive submodule
  import that fires the registration decorators). Four domains subclass it:
  targets (`@register_target` / `@target_factory`), sources
  (`@register_source`), Explore providers (`@register_explore_provider`), and
  match-rule nodes (`@register_node`). Each domain package's `__init__.py`
  calls `autoload(__path__, __name__)`, so dropping a module or package into
  that directory registers it on startup — no manual import list to maintain.
- **Target registry**: Sync targets (Plex, Jellyfin) register via
  `@target_factory` in `app/core/targets/` and are cached with a config
  fingerprint. `get_sync_target("Plex")` returns an instance; a `config` table
  write invalidates cached instances.
- **Optional Dispatch and Lidarr integrations**: standalone-first and off by
  default; core sync, Explore and health never depend on them.
  `app/core/integrations/` holds the import-disciplined framework
  (`base.py`/`registry.py` import no services and boot nothing; adapters import
  services/models/crypto/audit lazily — enforced by
  `tests/test_architecture_layers.py`) plus shared grouping, managed-block,
  subtask, reconcile and audit/correlation modules. `base.py` supports
  target-scoped connections (Dispatch, one per Plex/Jellyfin target) and
  `scope="global"` connections (Lidarr, one row under the reserved
  `__global__` target, `All sync targets`). Dispatch lives under `dispatch/`
  and Lidarr under `lidarr/`; `core/integrations/network.py` and
  `lidarr/transport.py` provide the shared URL/SSRF guard and a hardened
  DNS-pinned httpx session injected into pyarr 7.0.1 `AsyncLidarr` (no
  redirects, TLS verification always on). `services/integration_service.py` /
  `services/integration_connections.py` own connection persistence, the
  Dispatch durable delivery outbox and configurable draft-test hooks;
  `services/lidarr_service.py` owns the read-only unmatched-artist listing/page
  and the durable `lidarr_add_run`/`lidarr_artist_add` outbox plus the
  transactional `lidarr_add_attempt` daily-cap ledger for capped, idempotent,
  lease-fenced manual artist adds (no auto-add after sync yet).
  `worker/integration_tasks.py` runs both workers and the daily sweep
  (`dispatch_integration_sweep_task` also sweeps due Lidarr runs), and
  `api/integrations.py` is the CSRF-protected UI-owned settings surface
  (`Settings → Connections`). Operator documentation lives in
  `docs/integrations/dispatch.md` and `docs/integrations/lidarr.md`. The SPA
  consumes the generic integration metadata:
  `web/src/features/integrations/rendererRegistry.ts` is an immutable
  composition-root map of custom renderers by integration id (`dispatch`,
  `lidarr`) and `GenericConnectionCard` is the metadata/capability-driven
  fallback for unknown ids; draft-test select fields are sourced from test
  response options via `options_source` (Lidarr root folders and profiles)
  without integration-id branches in the page. The backend projects declared
  `sensitive_keys` through `secrets_set` (keeping `token_set` for Dispatch
  compatibility), encrypts arbitrary declared secret fields in
  `integration_connection.secrets`, and never returns secret values or
  ciphertext. The live smoke test is opt-in only
  (`tests/test_dispatch_live.py`, skipped without `DISPATCH_INTEGRATION=1`,
  `DISPATCH_TEST_URL` and `DISPATCH_TEST_TOKEN`); no hostnames, tokens or CA
  material are committed, and the measured pilot remains operator-gated rather
  than claimed in automated tests.
- **Source registry**: Music sources (YouTube Music, Deezer) register in
  `app/core/sources/`.
- **Shared source clients**: `app/core/clients/` holds one cached client per
  platform (`YouTubeMusicClient`, `DeezerClient`) used by **both** the sync
  sources and the Explore providers. Caching lives inside the client — Valkey
  keys `{source}:{method}:{...}`; playlist fetches use
  `SOURCE_PLAYLIST_CACHE_TTL_SECONDS`, Explore content
  `EXPLORE_CACHE_TTL_SECONDS`. YT home keys are annotated with a session
  fingerprint, so a re-auth never serves the previous session's personalised
  feed.
- **Secrets at rest**: sensitive `config` keys (`plex_token`,
  `jellyfin_api_key`, `ytmusic_auth`, `owner_plex_token`) are
  Fernet-encrypted. Read them via `decrypt_token()` in
  `app/services/crypto.py`; never treat stored ciphertext as a token. Encrypted
  values are never returned to the UI — only `*_set` booleans.
- **Settings**: UI-owned runtime settings live in the PostgreSQL `config` table
  and are edited through the setup wizard / Settings UI only: `require_auth`,
  `app_url`, `plex_client_id`, OIDC, retention, timeouts/caches/limits
  (`max_bulk_operations`), source/target credentials, network proxy, and the
  startup-bound logging/worker/DB knobs (`celery_log_level`, `log_format`,
  `celery_worker_concurrency`, `db_pool_timeout_seconds`,
  `db_statement_timeout_ms`). Bootstrap/deployment env vars are the only live
  env configuration (`ENV_ONLY_CONFIG_KEYS`): database connection
  (`DATABASE_HOST`/`PORT`/`NAME`/`USERNAME`/`PASSWORD`), `APP_ENV`, `DEBUG`,
  `AMPY3_SECRET_WRAP_KEY`, Celery broker/result backend, and Valkey wiring
  (`VALKEY_HOST`/`VALKEY_PORT`). `SECRET_KEY` is setup-owned: it is filtered
  from env and never auto-imported; `secret_key` in the config table is the
  only live master key. **Every** UI-owned key (static keys + factory target
  keys) is filtered out of the Settings env/dotenv sources; legacy env vars are
  imported once at startup only when the row is absent (validated/normalized,
  sensitive values encrypted, names-only warning), never override stored rows,
  and are ignored afterwards. Secrets are Fernet-encrypted at rest; requests
  treat omitted/blank as keep, non-empty as replace, explicit JSON null as
  clear (sensitive keys expose only `*_set` booleans). Save responses report
  additive `restart_required` keys: retention knobs apply live in API/scheduler
  but need a Celery worker restart for sweeps; `celery_worker_concurrency`
  applies on worker restart; `celery_log_level`/`log_format` and
  `db_pool_*`/`db_statement_timeout_ms` are applied at API and worker startup
  (engine rebuild / logging setup in lifespan and worker_init).
  `max_bulk_operations` applies live in the API schemas.
- **Optional OIDC sign-in**: six UI-owned runtime settings (`oidc_enabled`,
  `oidc_issuer_url`, `oidc_client_id`, `oidc_client_secret` write-only,
  `oidc_redirect_uri`, `oidc_allowed_groups`) are stored in the `config` table
  (secret encrypted) and edited in Settings → Security; `oidc_enabled=false` by
  default and `oidc_configured` needs enabled + issuer/client_id/redirect_uri
  (secret optional for public PKCE clients). `app.auth.oidc_router` serves
  `/api/auth/oidc/{config,login,callback}` (PKCE S256, signed 5-minute state
  cookie, RS256-family JWKS id_token validation, allowed-groups gate from
  validated id_token `groups` only). OIDC can claim the single owner only when
  none exists (`owner_plex_user_id=oidc:<32hex>` plus
  `owner_oidc_issuer`/`owner_oidc_subject`), never auto-links a Plex owner, and
  a stored owner matches only exact issuer + subject; OIDC sessions carry an
  empty Plex token and logout is Ampy3-local. `require_auth`/Plex SSO defaults
  are unchanged.
- **Realtime dashboard WebSocket**: `/api/v1/ws/dashboard` is the no-REST
  display contract (protocol v1 snapshot/delta/heartbeat; see
  `docs/guides/realtime-dashboard.md`). Web mutations broadcast locally via
  `app.services.dashboard_realtime` without publishing to the worker bridge;
  worker code publishes `{v, user_id, schedule_ids, deleted_ids}` signals to
  Valkey channel `ampy3:dashboard:events`, and the lifespan-owned
  `DashboardSubscriber` validates them and queries fresh owner-scoped rows.
  Snapshots are sent before buffered deltas via `OutboundConnection`; do not
  bypass it or send directly from broadcast paths on the dashboard channel.
  For the future frontend, Vite currently proxies HTTP `/api` only — WebSocket
  upgrades under `/api/v1/ws/dashboard` need `ws: true` (or a dedicated `/ws`
  proxy), and reverse proxies must forward `Upgrade`/`Connection` headers.
- **CORS**: When `require_auth=true`, only the configured `app_url` origin
  (Settings → Server) is allowed. Otherwise `*` (no credentials).
- **Docs site**: MkDocs + Material + mkdocstrings under `docs/` (built to
  `site/`, gitignored and wired via `.readthedocs.yaml`; RTD builds with the
  conda-forge Python 3.15 environment in `environment.yml`). `dev` building
  needs the `docs` extra (`uv sync --frozen --extra docs` then
  `uv run --frozen --extra docs mkdocs serve`, matching CI).
  `docs/development/architecture.md` has deeper backend context.
- **SPA serving**: `app/main.py` mounts `web/dist/` as static and serves
  `index.html` for non-API routes. Build the frontend before running the API if
  you want the UI.
- **Frontend dev server**: Vite on `:5173` proxies `/api` to `:8000`. No API
  key or auth needed in dev. App redirects to setup wizard if not configured.
- **pnpm only**: The frontend uses pnpm (`packageManager` pinned in
  `web/package.json`, consumed by Corepack/CI). Do not add `package-lock.json`
  — it is git-ignored; install with `pnpm install --frozen-lockfile`.
- **Shared UI components**: `@jakeperalta7/ui-components` is an exact-pinned
  dependency in `web/package.json` (`2.6.0`), installed from the public npm
  registry with no authentication; `web/icons` remains a Git submodule holding
  the SVG icon set (Docker copies it, Biome excludes it). Import shared
  primitives/layouts from `@ui`; app-specific icons and wiring stay in
  `web/src/components`. `web/src/globals.css` imports the shared tokens/theme
  and registers `@source '../node_modules/@jakeperalta7/ui-components/src'`.
  Update deliberately by bumping the exact pin and re-running `pnpm install`;
  the lockfile is the source of truth. Since 2.0.0 the error parser is
  canonical-only (`title`, string `detail`, `code`, `request_id`, `errors`
  array; legacy `message`/`fields`/errors-map shapes fall back to the HTTP
  status text), and the frontend error contract test consumes the shared
  `test/errorEnvelopes` table while
  `web/src/test/error-envelopes.contract.json` remains backend-only.
- **pytest asyncio_mode**: Set to `"auto"` in `pyproject.toml` — no need for
  `@pytest.mark.asyncio`.
- **Generated API types**: `web/src/api/schema.d.ts` is generated from the
  committed `contracts/openapi-v1.json` (`openapi-typescript` 7.13.0 in the
  `web/gen-api` workspace package; the app itself runs TypeScript 7, which that
  version does not support). After changing a route or schema, run
  `python tools/export_openapi.py`, then `pnpm run gen:api` in `web/`, and
  commit both outputs. CI fails when either is stale (backend `--check`;
  frontend gen + `git diff`). Hand-written SPA types are not migrated yet.
- **conftest.py exists** (`tests/conftest.py`): it setdefaults the required
  `DATABASE_USERNAME`/`DATABASE_PASSWORD` env vars before test-module import (so
  bare `pytest` works clean-env) and provides shared real-DB fixtures hoisted
  from the modules that defined them locally — `session` (async SQLite, from
  `test_schedule_service.py`), `session_factory` (FK-enforcing async, from
  `test_session_revocation.py`, also points `auth.tokens` at the test engine),
  and `sync_db_factory` (sync SQLite for worker paths). PostgreSQL-gated tests
  (migrations, Celery E2E, PG-gated service/worker/backup probes) key off
  `AMPY3_TEST_DATABASE_URL` (legacy `TEST_DATABASE_URL` fallback) through
  `tests/postgres.py`, which delegates PostgreSQL URL normalization and the
  fail-closed destructive-name guard to the exact-pinned `quoin-devtools`
  package: the target database must be named with `_test` (CI and
  `tools/verify.py` use `ampy3_test`) unless `AMPY3_TEST_ALLOW_DESTRUCTIVE=1`
  explicitly acknowledges destruction.

## Lint / format / test configuration

- **Python**: Ruff (`pyproject.toml`). Line length 100. Target py315. Ruff
  selects: E, F, I, N, W, UP, B, SIM. Ignores `F401`. CI lints/formats
  `app/ tests/ scripts/ tools/ migrate.py docker/`.
- **mypy**: Strict config exists (`pyproject.toml`). CI runs `mypy --strict`
  on a ratchet list of modules that already pass (10 modules; baseline in
  `[tool.ampy3] mypy_ratchet`, mirrored in the CI `type-check` job and guarded
  by `tests/test_ci_integrity.py`); add a module to both lists only after
  fixing it, never remove one.
- **Frontend**: Biome (`web/biome.json`). Space indent, line width 100.
  Recommended preset; the shared a11y rule set is set to `error` and none are
  disabled (several non-a11y rules are downgraded to `warn`).
- **Frontend tooling adoption (pattern Wave 1 F7/F8)**: `web/tsconfig.json`
  extends `@jakeperalta7/ui-components/tooling/tsconfig.base.json` and
  `web/biome.json` extends
  `@jakeperalta7/ui-components/tooling/biome.base.json`; `web/vite.config.ts`
  and `web/vitest.config.ts` use the shipped `createHostViteConfig` /
  `createHostVitestConfig` factories. Host-retained tsconfig options are
  commented in `tsconfig.json` (location-sensitive `paths` stay host-side and
  point at the installed package src; deliberately no `types` field and no new
  strict flags — `noFallthroughCasesInSwitch`/
  `forceConsistentCasingInFileNames` remain off, as before). Biome config is
  strict JSON (the parser rejects comments), so base deviations are recorded
  in `web/AGENTS.md`: `correctness.noUnusedVariables` stays `error`;
  `javascript.formatter.quoteStyle` stays `"double"` (the base `single` target
  would flag 120 of 129 checked files at adoption — that reformat is a separate
  future wave); `correctness.useExhaustiveDependencies` `warn` is inherited
  from the base, not redeclared. Ampy3 special cases are factory parameters,
  documented in `web/vite.config.ts` (env-resolved `proxyTarget`,
  `theme.fileName` `theme.js`, regex alias, tailwind-before-react plugin order,
  explicit `nodeModulesDir`) and `web/vitest.config.ts` (fragment
  `restoreMocks`/`clearMocks` defaults pinned back to `false`; explicit
  `nodeModulesDir`). `web/index.html` carries the shipped snippet in Ampy3
  variant form: color-scheme meta plus a `%BASE_URL%theme.js` script tag
  (canonical `ui-components:theme` key; `theme.js` filename kept per the
  factory parameterization).
- tsconfig `include` stays `["src"]`: the vite/vitest configs remain outside
  the tsconfig program.
- Icons: `pnpm run check:icons` is the host-local check and stays wired
  unchanged (every `src/lib/icons.ts` URL must exist in `web/icons`; no `.svg`
  anywhere under `src/` or `public/`; `web/public/` may hold only `.gitkeep`).
  `pnpm run check:icons:canonical` additionally runs the canonical shared-UI
  check from the installed package with `--no-favicon`.
- Build hygiene: `web/coverage/` left behind by `pnpm run test:coverage` is
  picked up by Tailwind automatic content detection (the coverage HTML contains
  utility candidates such as `border-border`), which changes the built CSS even
  though sources are unchanged. Delete `web/coverage/` before `pnpm run build`
  after a coverage run. CI is unaffected (coverage and the Docker build run in
  separate fresh jobs).
- **TypeScript type check**: `pnpm run typecheck` in `web/` (`tsc -b`; CI runs
  this separately from Biome, and `pnpm run build` runs it first).
- **No pre-commit hooks** in this repo.

## Gotchas

- **CSRF (signed double-submit)**: every mutating `/api` request must echo the
  `ampy3_csrf` cookie in the `X-CSRF-Token` header; the token is an
  HMAC-signed nonce bound to the session id (the `local` stub id when auth is
  off, `anonymous` pre-session), verified with a domain-separated key derived
  from the master secret (`app/auth/csrf.py`). The middleware re-issues the
  cookie whenever the presented token fails verification for the current
  binding, and login/logout/secret-rotation rotate it explicitly; cookie
  max-age equals the session TTL. While unconfigured (no secret to sign with)
  it falls back to plain double-submit equality — every non-setup route is
  still denied 401 by the gate. The SPA treats the token as opaque
  (`web/src/api/client.ts`). Login/callback/setup endpoints are exempt because
  they run before a token can exist. Security headers (CSP Report-Only,
  nosniff, Referrer-Policy, HSTS on https/production) and the 2 MB
  request-body cap are applied by the outermost ASGI middlewares in
  `app/core/http_middleware.py`; flipping CSP to enforced is a one-header change
  there once Report-Only violations are reviewed (the pre-paint theme script is
  the external same-origin `/theme.js`, not inline).
- **Fail-closed startup**: a configured instance (a `secret_key` config row
  exists) refuses to start without a usable stored master key (`secret_key`
  row) of ≥32 chars, in any `APP_ENV` (`production`/`development`,
  case-insensitive). The stored master key keys both session signing and
  at-rest token encryption, and an empty secret is a hard error for session
  signing. `SECRET_KEY` env is not live config and is never auto-imported. A
  fresh install (no `secret_key` row) boots only into the setup wizard: while
  unconfigured every `/api/*` route except the setup POST is denied (401), and
  setup requires the one-time per-boot bootstrap token printed to the server
  log at startup, rotated per restart and burned once setup completes.
  `require_auth=false` is reachable only as a persisted post-setup choice.
- **No `.env` file**: All configuration is database-backed. Only two deployment
  env vars are required: `DATABASE_USERNAME` and `DATABASE_PASSWORD` (read at
  startup to construct the database URL). All other config (secret_key,
  plex_host, require_auth, etc.) is set via the setup wizard and stored
  encrypted in the `config` table.
- **Audit attribution**: `AuditLog.actor_user_id` is set from the session
  middleware (the `local` stub when `REQUIRE_AUTH=false`) and explicitly by the
  worker (`actor_user_id=user_id`, the sync owner); `log_event(actor_user_id=None)`
  writes a genuinely unattributed row (the parameter defaults to a sentinel
  meaning "use context"). The audit list shows the caller's own entries plus
  NULL-actor rows only for `SYSTEM_EVENT_TYPES` in `services/audit.py` (setup
  completion, owner claim, rejected logins, sampled security rejections);
  middleware 401/CSRF 403 and WebSocket rejections are audited via the sampled
  `log_security_event` (max 10 rows/event-type/minute in-process) so attackers
  cannot flood the audit table.
- **Task → sync lookup**: `app/services/sync_tasks.py` keeps the reverse key
  `task_id → sync_id` after a task finishes (it only expires) so
  `/api/v1/syncs/status/{task_id}` keeps working; the revocation set entry is
  removed. FastAPI handlers use the async Valkey client
  (`get_sync_id_for_task_async`) — never the blocking one.
- **Database connection**: `DATABASE_USERNAME` and `DATABASE_PASSWORD` env vars
  are required; they are read at startup to construct the database URL. Host,
  port, and db name default to `postgres`/`5432`/`ampy3` and may be overridden
  via `DATABASE_HOST`/`DATABASE_PORT`/`DATABASE_NAME` (honoured by the settings
  and the web entrypoint; the worker entrypoint honours
  `DATABASE_HOST`/`DATABASE_NAME`). To use different credentials, set these
  env vars when running compose or in your shell environment. The
  `alembic.ini` placeholder URL is overridden at runtime — never edit it
  directly.
- **Token decryption fails loudly**: `decrypt_token` raises `DecryptionError`
  for non-Fernet or foreign-key material — e.g. after rotating `SECRET_KEY` or
  running with config written by a different key. Never migrate stored values
  to plaintext; re-encrypt them under the current key instead.
- **`put_settings` no-churn**: Fernet is non-deterministic, so `api/settings.py`
  skips re-encrypting an unchanged plaintext token. Writing a target-relevant
  config row (`plex_host`/`plex_token`/`jellyfin_*`/`secret_key` — see
  `TARGET_FINGERPRINT_KEYS`) changes the **config fingerprint**
  (`config_fingerprint.py` — length-prefixed SHA-256 over those keys only),
  which invalidates cached target instances (`TargetService.get_target_async`
  also self-checks it); writes to unrelated keys no longer churn targets.
- **YouTube Music authentication** is configured entirely through the
  **Sources** settings page. The pasted ytmusicapi browser/auth JSON is stored
  encrypted in the `config` table under `ytmusic_auth` (never returned to the
  UI — only `ytmusic_auth_set` is). No `cookies/` mount or `YT_DLP_COOKIES` env
  is used anymore; the YouTube Music source and Explore provider both consume
  it via `app/services/ytauth.py`, which normalises it into the flat headers
  dict `ytmusicapi` expects (no temp file on disk).
- Containers run as the non-root `appuser` (see `Dockerfile`). The dev overlay
  (`compose.dev.yaml`) overrides `user: "0:0"` so hot-reload can write
  bytecode.
- Python 3.15 (PEP 758) allows `except A, B:` without parens; ruff targets
  py315 so it strips the "redundant" parens — don't re-add them or
  `ruff format --check` fails.
- Celery workers use the **sync** SQLAlchemy engine; the API uses async. Do
  not mix session factories.
- `F401` (unused imports) is intentionally ignored in Ruff config.
- CI runs `ruff format --check` (not just `ruff check`) over
  `app/ tests/ scripts/ tools/ migrate.py docker/` — ensure code is formatted
  before pushing. There is no pytest exit-5 tolerance: an empty collection
  fails CI. Backend coverage floor is `--cov-fail-under=76` in the `test` job
  (measured 77.37% on 2026-12-13 in the locked env); the frontend gate lives in
  `web/vitest.config.ts` thresholds (measured baseline 2026-12-13: statements
  38.45%, branches 31.03%, functions 31.81%, lines 39.68%).

## Toolchain baseline and exceptions

The ecosystem baseline is recorded in the hub's `docs/toolchain-baseline.md`
(XAPP-09/EAB-8). Dependency updates use Dependabot
(`.github/dependabot.yml`) with the ecosystem groups `python` (uv), `npm`
(`/web`), `docker`, `docker-compose`, `github-actions` and `submodules`;
there is no Renovate config and no local `docs/toolchain.md`.

Exceptions from the ecosystem baseline:

- `uv`: five CI jobs (`lockfile`, `python-client`, `ampy3-mcp`, `docs`,
  `dependency-audit`) plus the `publish-ampy3-client.yml` and
  `publish-ampy3-mcp.yml` build jobs pin the uv CLI to `0.14.0` through
  `setup-uv` (`version: "0.14.0"`), although the action itself is the
  canonical `v10.4.2@36300bab3f61b84e19f32b6bd26b7897f3c7e951`.
  Both the client and MCP build backends require `uv_build>=0.14.0,<0.15` and
  emit pax source distributions instead of the deprecated GNU-tar headers.
- `Python floor`: `requires-python = ">=3.15"` is ahead of the baseline
  `>=3.14`; the 3.15 runtime matches CI and the image.

Dependabot updates `uv.lock` only; after merging a uv PR, re-export
`requirements.lock` / `requirements-dev.lock` as documented in `AGENTS.md`, or
the lockfile CI job fails.
