# Changelog

All notable changes to Ampy3 are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
New entries are added under [Unreleased] until a release is tagged; earlier
changes are recorded in git history and GitHub releases.

## [Unreleased]

### Changed

- `ampy3-client` (`clients/python`) now depends on the shared
  `quoin-client==0.1.0` runtime for generic transport/retry/testing primitives
  while keeping Ampy3-owned errors, registry/executor/pagination semantics,
  operations/resources and public API.

### Added

- Backend realtime **dashboard WebSocket** (`/api/v1/ws/dashboard`, protocol
  v1): authenticated owner-scoped channel with a complete authoritative
  `dashboard.snapshot` (all `ScheduledSyncOut` rows newest first plus sanitized
  source labels and `generated_at`), ordered `dashboard.delta` upsert/delete
  batches after durable API and worker lifecycle changes, and ~30s
  `dashboard.heartbeat` server-time frames. Snapshot/delta race ordering is
  guarded by a per-connection held outbox and single writer; existing WS
  Origin/session revalidation/lifetime/logout/secret-rotation rules apply.
  Worker processes publish owner-scoped internal signals over Valkey
  (`ampy3:dashboard:events`) consumed by a resilient lifespan-owned async
  subscriber that queries fresh state and fans out locally; broker outages
  fail open. REST schedule endpoints/protocols and `/ws/syncs` /
  `/ws/pipeline/{id}` are unchanged. Protocol docs:
  `docs/guides/realtime-dashboard.md`.
- Frontend realtime dashboard: the Home dashboard now renders from the
  `/api/v1/ws/dashboard` snapshot/delta/heartbeat feed (no REST/polling for
  display data), with live connection status, reconnect/resync handling, and a
  richer status/source/schedule visualization.
- Dedicated top-level **Missing Artists** page (`/missing-artists`): always
  visible with setup/connection guidance when Lidarr is not configured,
  disabled, disconnected or paused by the credential circuit; when Lidarr is
  ready it auto-loads unmatched artists and adds summary tiles, search and
  match-status filters, bulk exact-match selection, responsive artist rows,
  confirmation and post-queue feedback. The Lidarr Settings card now links to
  the page instead of embedding the artist list; docs and tests updated.
- **Trusted CAs** settings page and custom-CA outbound TLS trust: add, list,
  view and delete PEM certificate authorities under **Settings → Trusted CAs**
  (`/api/v1/settings/trusted-cas`, admin session + CSRF, API-token/MCP
  excluded), strict cryptography-backed X.509 validation/canonicalisation with
  deterministic SHA-256 bundle fingerprints, duplicate/validation ProblemDetails
  errors and content-free audit events. Certifi public roots plus custom CAs are
  loaded into an in-memory `ssl.SSLContext` refreshed at web/worker startup,
  on changes and before outbound target/Lidarr operations (no host bundle file or new volume);
  Lidarr hardened sessions, OIDC (Authlib), Plex and Jellyfin clients honor the
  trusted set (cached Plex/Jellyfin clients rebuild when trust changes and
  worker sync tasks refresh the context before target work) while public-cloud
  clients stay on default roots and SSRF/DNS pinning/SNI/redirect hardening is
  preserved. Includes Alembic migration
  `003_trusted_ca` (expand-only), `certifi` direct dependency and refreshed
  lockfile exports, OpenAPI/TS/client generated artifacts, tests and docs.
- Optional **Lidarr** integration (`pyarr==7.0.1` `AsyncLidarr` behind a
  hardened Ampy3 gateway with injected no-redirect/TLS-verified/DNS-pinned
  httpx session, URL/SSRF guard and secret redaction): one global Lidarr
  connection shared by all sync targets (`scope="global"`, reserved
  `__global__` / `All sync targets`), draft connection test that discovers
  Lidarr root folders, quality profiles and metadata profiles without
  persistence, read-only unmatched-artist listing/page with exact/ambiguous/
  no-exact-match/no-match/already-in-Lidarr classification, and an
  operator-approved capped (20/run, 50 outbound attempts/day in a transactional
  ledger) idempotent durable artist-add run with bounded retries, lease
  fencing, atomic single-open-run enforcement, 401 credential circuit
  re-armed on key edit and preserved across unrelated saves, re-attemptable
  failed/retired rows on explicit reselection and history reset on Lidarr URL
  change, audit events, and disconnect that leaves Lidarr artists untouched.
  Settings →
  Connections gains a registered Lidarr renderer wrapping the generic card
  with option warnings, stale-option blocking, a link to the Missing Artists
  page and a11y coverage; automatic add after sync is deferred/off. Includes Alembic
  migration `002_lidarr_integration`, OpenAPI/TS/client generated models,
  docs (`docs/integrations/lidarr.md`) and hashed lockfile exports.
- Unified release versioning across the app, `ampy3-client` and `ampy3-mcp`:
  all three share one version (`0.1.0` currently), `tools/bump_version.py`
  updates the five version files plus mcp's exact `ampy3-client==<version>`
  pin together, and a single `vX.Y.Z` tag triggers `release.yml` (app image and
  GitHub Release), `publish-ampy3-client.yml` (PyPI) and
  `publish-ampy3-mcp.yml` (GHCR, which waits for that exact client version on
  PyPI before building its image). The legacy `ampy3-client-v*` and
  `ampy3-mcp-v*` tag prefixes are retired for future releases; existing tags
  are untouched. Because `v0.1.0` already exists, the next unified release
  must use a bumped version (for example `0.1.1` or `0.2.0`).

### Changed

- Dev/CI tooling now uses the exact-pinned `quoin-devtools==0.1.0` dev
  dependency (PyPI, zero core runtime dependencies; `uv.lock` and
  `requirements-dev.lock` refreshed, `requirements.lock` unchanged because it is
  dev-only): `scripts/migration_lint.py` is a thin wrapper over
  `quoin_devtools.migration_lint` retaining Ampy3's repo-root-anchored
  `alembic/versions` default, explicit `--repo-root`/relative versions and
  `--exemptions` semantics (including argparse long-option abbreviations and
  the pre-migration relative output form), fail-closed missing/invalid path
  handling, and the empty post-0.1.0 `alembic/migration_lint_exemptions.toml`
  registry with its waiver/revision-history rules unchanged; no Alembic
  revisions changed. `tests/test_ci_parity.py` delegates workflow/job/step
  parsing and comparison to `quoin_devtools.ci_parity` (now also checking
  working directories) while retaining Ampy3's CI-only step-name exclusions
  (asserted to still match real CI steps) and mutation-proof drift checks.
  `tools/verify.py` now delegates its generic argv step runner and throwaway
  PostgreSQL container/database context to `quoin_devtools.verify` (including
  sequential logical-line execution, failure propagation, PATH resolution,
  password-off-argv container startup, readiness wait and cleanup) while
  retaining Ampy3's literal `COMMANDS` table, CI-only step exclusions,
  digest-pinned CI image lookup, `ci_test` credentials and `ampy3_test`
  database, `postgresql+psycopg` URL, fail-closed no-database guidance and
  `DATABASE_*` environment mapping; the COMMANDS table and lockfile exports are
  unchanged. Adoption/pin, verification-adapter and temp-repo regression tests
  added. OpenAPI snapshot export and the `ampy3-client` dev scripts now use
  the same `quoin-devtools==0.1.0` package: `tools/export_openapi.py`
  delegates deterministic JSON rendering and write/check export to
  `quoin_devtools.openapi` while keeping its dummy-env bootstrap, repo-root
  target and SPA catch-all filter; the package now owns write/check
  diagnostics (`wrote ...` and `... is up to date` on stdout, stale messages on
  stderr) while exit codes and target display are unchanged.
  `clients/python/scripts/generate_models.py` delegates generator command
  construction, isolated ruff cleanup, freshness checking and CLI parsing to
  `quoin_devtools.client` while keeping Ampy3's pinned generator options and
  model export policy; its CLI now also supports `--check` to verify freshness
  without rewriting, and its documented dev requirements include
  `quoin-devtools`. `check_openapi_contract.py` delegates schema/ref/path/
  bearer/request-response and generated-model checks to
  `quoin_devtools.client`/`openapi` while keeping the registry, model-none
  policy and exact operator report layout/counts; delegated diagnostics now
  use package "contract" wording (for example `not declared in the contract
  operation`, `has no schema in the contract`, `contract schema does not`)
  instead of Ampy3's earlier "snapshot" wording. `check_wheel.py` delegates
  wheel/sdist inspection plus pax-header checks to `quoin_devtools.client`
  while keeping Ampy3's paths, required generated-model entry and exact CLI
  output/exit code. `clients/python` now carries the exact dev-dependency pin
  with a refreshed lockfile, and the `publish-ampy3-client.yml` build job now
  installs the locked client dev environment and runs `check_wheel.py` through
  `uv run --frozen --group dev` before artifact upload; the root CI workflow,
  root lockfile exports and committed OpenAPI/TypeScript/model artifacts are
  unchanged. `tools/bump_version.py` now delegates version target parsing,
  parity checks, version-spec resolution, atomic all-or-nothing writes and
  rollback-on-failure to `quoin_devtools.versioning` (structural root
  `package.json` matching and token-bounded exact pins included) while keeping
  Ampy3's host target map (root/client/mcp pyprojects, `app/__init__.py`,
  `web/package.json` and mcp's exact `ampy3-client` pin), strict `X.Y.Z`
  explicit-version/`major|minor|patch` rules, existing positional CLI/output
  format/exit codes and no new flags (malformed-target error detail now comes
  from the shared helper); the release and publish workflows install the exact
  pin before their parity check, and tests cover the adapter (including dry-run
  and rollback), the universal-install guard and the adoption delegation/host
  target map.
- `ampy3-mcp` build tooling now uses the same exact-pinned
  `quoin-devtools==0.1.0` dev dependency (`mcp/ampy3-mcp/pyproject.toml` dev
  group, `uv.lock` refreshed from PyPI with no path sources):
  `mcp/ampy3-mcp/scripts/check_wheel.py` delegates wheel
  name/metadata/required-entry/forbidden-entry inspection to
  `quoin_devtools.client` while keeping Ampy3's project/dist paths,
  `ampy3-mcp` package identity (`ampy3_mcp/__init__.py`, `py.typed`,
  `server.py`), `Requires-Python` metadata check, wheel-only policy
  (`check_sdist=False`), `wheel check failed:` stderr prefix,
  `wheel OK: <name> (<n> entries)` stdout output and exit codes. Delegated
  problem wording now follows the shared helper (`missing wheel entries`,
  `forbidden wheel entries`, `METADATA Name`/`Version`/`Requires-Python`); the
  shared default forbidden policy is broader than the old regex (also rejects
  tool cache dirs, `pyproject.toml` and `.coverage*`, and matches
  `.env`/`.venv`/`uv.lock` as path segments/names rather than arbitrary
  substrings). CI runs the MCP wheel check through the locked dev environment,
  and `publish-ampy3-mcp.yml` installs the exact pin before the version check,
  syncs the MCP dev environment and builds/inspects the wheel before the image
  build while preserving its action pins and step order. MCP build-check,
  pin/adoption and workflow-integrity tests added; committed OpenAPI/client
  generated artifacts are unchanged.
- Backend test database helpers now delegate generic URL normalization, the
  fail-closed destructive-database name guard and identifier quoting to
  exact-pinned `quoin-devtools==0.1.0` (`quoin_devtools.pytest_helpers`
  and `quoin_devtools.testing`). `tests/postgres.py` keeps Ampy3's
  `AMPY3_TEST_DATABASE_URL` name (with the legacy `TEST_DATABASE_URL`
  fallback), `ampy3_test` CI/verify database, sync `psycopg`/async `asyncpg`
  URL normalization, scratch-database naming/cleanup and `tests/conftest.py`
  SQLite fixtures: configured URLs must be PostgreSQL and the database name
  must contain `_test` unless `AMPY3_TEST_ALLOW_DESTRUCTIVE=1` explicitly
  acknowledges destruction, errors omit credentials, and generated scratch
  database names (`ampy3_e2e_test`, `ampy3_test_bk_*`) are guarded and
  identifier-quoted before `CREATE`/`DROP DATABASE`. The CI `test` and
  `migration-tests` PostgreSQL services and `tools/verify.py` now use
  `ampy3_test` instead of the production-default `ampy3` name so the guard
  passes without an override; the PG-gated tests share the helper instead of
  duplicating env reads/scheme replacement, and pure guard/normalization tests
  run under `pytest --noconftest`. Adoption and guard tests updated.
- Structured logging, log redaction and request-id correlation now use the
  exact-pinned `quoin-web[fastapi]==0.1.0` package's primitives. Ampy3 keeps a
  thin host `JsonFormatter` subclass (quoin-web has no custom-field extension,
  so the exact fleet field vocabulary/order is preserved: always-present
  `task_id`/`task_name`/`sync_id`/`target_id` defaults of `-`, `exc_info` as
  `null` when absent, `stack` when present, and `request_id` only while bound),
  host `TaskContextFilter`/console formatter and the `dictConfig` setup with
  unchanged logger levels/noisy/uvicorn/Celery routing and `json`/`console`
  formats. Redaction delegates credential rules and the source-level filter to
  quoin-web's policy while keeping Ampy3's one exact setup-token `LogExemption`
  (`app.startup` plus the exact bootstrap template only; its token still
  prints, while its extras/exception text and every other token shape are
  redacted). The shared quoin-web policy broadens coverage (session/csrf/
  private-key keys, quoted keys, URL passwords containing `@`), preserves
  key/value separator spacing (`api_key: [REDACTED]`), and redacts matching
  messages at filter time; the same policy applies to console-formatted lines
  as well as JSON. `RequestIdMiddleware` is a thin host wrapper over
  `quoin_web.RequestIdMiddleware`: the package owns bounded inbound validation
  (trimmed token of at most 128 characters matching
  `[A-Za-z0-9][A-Za-z0-9._:-]*`; blank or invalid values, including printable
  values outside that charset, get a fresh UUID4), response-header replacement, contextvar
  binding and 500 timing, while Ampy3 keeps websocket/lifespan pass-through
  unbound and its canonical 500 problem envelope (with the request path as
  `instance`) through the package's error-responder hook. No OpenAPI/client/
  frontend regeneration was needed.
- Problem/error response handling now uses the exact-pinned
  `quoin-web[fastapi]==0.1.0` package for RFC 9457 payload construction,
  FastAPI problem responses, validation field flattening and the base
  `AppError`/package handlers. Ampy3 keeps its host-owned status-code catalog
  (including `upstream_unavailable` 502 and `upstream_timeout` 504),
  `ProblemDetails` models, OpenAPI `422`/security injection, request-id
  contextvar binding (`app.log_config.request_id_var`), status-based `AppError`
  hierarchy/curated messages (including curated 5xx details) and exact
  error-handler registration (no generic `Exception` handler, so unhandled 500s
  stay in `RequestIdMiddleware`). 5xx `AppError` logging now uses quoin-web's
  safe route-template/code line instead of the old path/message line.
  Validation field paths, custom-validator detail text (quoin-web redacts
  credential-shaped substrings), structured `HTTPException.detail` mapping and
  the wire envelope retain their existing contract; no
  OpenAPI/client/frontend regeneration was needed. Lockfile and hashed
  requirement exports refreshed; adoption/parity tests added.
- PostgreSQL 19 across Compose, the dev overlay, CI services, documentation,
  and the app image backup tooling (`postgresql-client-19` from the PGDG apt
  repository, matching the server major). Existing data volumes from
  PostgreSQL 18 (or earlier) are not upgraded in place: migrate with
  `pg_dumpall`/restore or `pg_upgrade` before switching images.
- Build tooling upgraded to uv CLI 0.14.0 (`setup-uv` version and the
  digest-pinned uv image in the MCP Dockerfile) and `uv_build` 0.14.x for
  `ampy3-client` and `ampy3-mcp`. Source distributions now use pax headers,
  resolving PyPI's GNU-tar deprecation warning, and the client build check
  rejects GNU-style, missing/extra, or mismatched sdists.
- 2026-12-24
  - `src/` deployable app root moved to flat `app/` (imports, entrypoints,
    packaging, Alembic env/root `alembic.ini`, Docker/dev bind mounts, CI and
    docs updated together); `clients/python` and `mcp/ampy3-mcp` stay
    `src/<package>/` + `py.typed`.
  - Root `bump_version.py` moved to `tools/bump_version.py`; dev overlay
    renamed to `compose.dev.yaml`; root `Dockerfile` remains the single
    root-context app image and the MCP image builds from its own
    `mcp/ampy3-mcp` context with a `.dockerignore`.
  - Root `README.md`/`AGENTS.md` shrunk to map/commands/links; longer notes
    moved under `docs/development/`; added `web/AGENTS.md`; removed duplicate
    root `screenshots/` (docs assets remain); tightened ignore files and
    removed an absolute host path from a test fixture. `site/` remains
    untracked build output.
  - Canonical API contract moved to `contracts/openapi-v1.json` (old web
    contract path removed); `tools/export_openapi.py`, web codegen,
    `ampy3-client` generation/contract checks, MCP tests, backend contract
    tests and docs were updated atomically, with `_generated.py` regenerated.
    Added root `.env.example` (bootstrap keys only), `.editorconfig` and
    `SECURITY.md`.
- Root Python dependencies refreshed to the Dependabot targets: `fastapi`
  0.168.3, `mypy` 2.5.0, `ruff` 0.17.8, `prometheus-client` 0.27.0,
  `mkdocs-material` 9.8.3, `pymdown-extensions` 14.0.1 and `pyyaml` 6.0.5,
  with regenerated hashed exports (`requirements.lock`,
  `requirements-dev.lock`). The client dev generator
  `datamodel-code-generator` was bumped to 0.115.0 and the wire models were
  regenerated.
- Web dependencies refreshed: `msw` 3.0.13 (test setup moved to
  `onUnhandledFrame`), TypeScript 7.1.2, Vite 8.4.4, React Hook Form 7.94.0,
  `@hookform/resolvers` 7.0.24, Radix UI dialog/dropdown/popover/slot/switch
  updates, Lucide 1.94.0, Playwright 1.66.1, React Router 7.18.8 and TanStack
  Query 5.108.9; `web/gen-api` remains on TypeScript 5.9.3 because
  `openapi-typescript` 7.13.0 requires TypeScript 5.x. The Docker
  `node:26-alpine` builder digest, `softprops/action-gh-release` 3.1.0, and
  the `web/icons` submodule (v1.0.0 manifest/validation release) were updated.

### Fixed

- Lidarr **Missing Artists** now counts unmatched artists from all active syncs
  instead of stopping after the first 100 unmatched playlist-track rows, which
  could hide artists from newly added or later syncs. The page is a paged
  artist listing (20 per page with Previous/Next) rather than a single
  "preview" slice, allows a 55-second lookup deadline with a matching browser
  request timeout, and drops preview wording from its UI and timeout guidance.
  Lidarr lookup results and the existing-artist ID set are cached in Valkey
  per connection revision (30-minute/5-minute TTLs, fail-open, invalidated
  after add runs, bypassed by **Refresh**), replacing per-row existence calls
  with one cached list read. The listing shows sortable **Tracks** and
  **Playlists** columns (server-side sort before pagination), and every added
  artist is explicitly monitored.

## [0.1.0] - 2026-12-24

### Added

- `ampy3-client` 0.1.0 is published to PyPI; `ampy3-mcp` now imports it from
  PyPI and its container image is published to `ghcr.io/jakeperalta7/ampy3-mcp`.
- Health endpoints: `readyz` alias, readiness bounded to 2 seconds, liveness
  probe in compose, and a JSON 404 guard for SPA routes.
- `pg_dump` backup producer with a backup manifest and restore documentation.
- Scrape-ready `/metrics` endpoint with RED and process metrics plus a
  sync-run gauge.
- Symptom-based alert rules and runbooks for operations alerting/monitoring.
- Daily scheduled history pruning with a 365-day retention horizon, on by
  default.
- `X-Request-ID` correlation: honor an incoming ID or generate one, echo it
  in responses, and bind it to logs.
- OpenAPI export with a generated-type freshness gate.
- Alembic expand/contract migration lint, with an exemptions file.
- Pipeline UoW-lite boundary with a forgotten-boundary tripwire, and
  service-tier UoW participation for schedule flows.
- Lazy loading for the RuleProgram route, `vite:preloadError` reload
  handling, and a bundle budget check.
- React Hook Form + Zod pilot on the setup system step via the
  ui-components forms bridge.
- Card reflow and larger touch targets on list views, with a 320px
  Playwright responsive gate.
- Governance: `CODEOWNERS` and a pull-request template (Wave 6, T78-M).
- Anonymous YouTube Music mood rails in Explore.
- Exact-ID matching across the Jellyfin/Plex/Deezer integrations, with
  conservative match scoring persisted.
- TanStack Query foundation for the web data layer.
- Optional OIDC authorization-code sign-in for the single owner with
  PKCE/state/JWKS validation, id_token group allowlists, and single-owner
  claim/verify semantics alongside Plex SSO (disabled by default), configured
  in Settings → Security (UI-owned DB settings; client secret write-only and
  encrypted at rest; legacy `OIDC_*` env imported once then ignored).
- UI-owned retention controls (enabled, sync-run days, audit days, batch size),
  Explore timeout, bulk-operation limit, and startup-bound logging/worker/DB
  settings (log level/format, worker concurrency, DB pool/statement timeouts)
  in Settings → Infrastructure; save responses report additive
  `restart_required` keys rendered as an accessible restart notice naming the
  affected process(es) (Celery worker for retention/worker concurrency; API and
  Celery worker for logging and DB pool/statement timeouts).
- Optional, standalone-first Dispatch integration: UI-owned per-target
  connection settings in **Settings → Connections** (write-only encrypted
  API token, draft connection test that persists nothing, threshold/subtask
  controls, project-change and disconnect confirmation), durable post-sync and
  manual-push delivery outbox with bounded retries, circuit breaker and
  visible errors, managed artist tasks with human-conflict handling,
  auto-resolve and subtasks, deep links to the exact Ampy3 sync/target view
  through Plex/OIDC sign-in, and offline acceptance tests plus an opt-in live
  Dispatch smoke test. Ampy3 remains fully standalone when Dispatch is absent;
  see `docs/integrations/dispatch.md`.

### Changed

- First public release, version `0.1.0` (earlier `0.1.x` tags and releases
  were retired).
- Alembic migration history collapsed to the single no-op
  `001_orm_schema_baseline` baseline: fresh databases are created from current
  ORM metadata and stamped at head, and existing databases stamped at removed
  pre-0.1.0 revisions are restamped to the baseline automatically by `init_db`
  and upgraded to head with data preserved.
- Consolidated `web` and `worker` onto one app image published as
  `ghcr.io/jakeperalta7/ampy3` (replacing the previous
  `ghcr.io/jakeperalta7/ampy3-web` and `ghcr.io/jakeperalta7/ampy3-worker`
  images); operators pulling the app image directly should update the
  reference. Both the `web` and `worker` Compose services run the same image,
  with `worker` using an explicit `entrypoint`/`command` override instead of a
  separately built worker image. Operators with a customized Compose file must
  use this repo's `compose.yaml` (or point `worker` at the `ampy3` image) and
  set `entrypoint: ["/app/docker/worker-entrypoint.sh"]` plus
  `command: ["celery", "-A", "app.worker.app", "worker"]`, then run
  `docker compose pull && docker compose up -d`.
- Shared web UI: `@jakeperalta7/ui-components` pinned exactly at `2.0.0`.
  The error parser is canonical-only (`title`, string `detail`, `code`,
  `request_id`, `errors` array; legacy `message`/`fields`/errors-map shapes
  fall back to the HTTP status text), and the frontend error contract test
  consumes the shared `test/errorEnvelopes` table.
- Request trust now comes from the exact-pinned `quoin-net==0.1.0`
  package: trusted-proxy parsing/matching, right-to-left
  `X-Forwarded-For` resolution (the first bad hop stays the client
  boundary) and hop-aligned `X-Forwarded-Proto`. Ampy3 keeps its
  `behind_proxy` gate, JSON-or-comma configuration with lenient
  invalid-entry skipping, and exact Host/Origin checks; uvicorn's separate
  `--proxy-headers` layer is no longer enabled, so one ASGI resolver owns
  forwarded headers.
- The PostgreSQL backup producer now uses the exact-pinned
  `quoin-backup==0.1.0` package for pg_dump discovery, argv/environment,
  credential redaction, staged writes/hashing and the manifest
  envelope/JSON rendering. Ampy3 keeps its database-facts read, manifest
  payload fields (`database`, `master_key_wrapped`, the separate-custody
  item with `required_when`, `filesystem_state`), CLI summary and restore
  documentation.
- `quoin-metrics` upgraded from `0.1.0` to the exact pin `0.1.1` (relaxed
  `prometheus-client` range; no Ampy3 behavior change).
- Auth primitives now come from the exact-pinned `quoin-auth==0.1.0` package:
  the signed CSRF codec, cookie attribute blocks, constant-time comparison
  and the setup-token policy/state machine. Ampy3 keeps its CSRF binding
  (syntactic session id / `local` / `anonymous`), master-secret-derived
  signing key, TTL and cookie policy, signed session-id model, session
  storage, and per-process setup-token state. The canonical MAC format
  invalidates outstanding signed CSRF tokens once at adoption; the middleware
  re-issues one on the next response, so clients recover automatically. The
  unconfigured-instance legacy double-submit fallback is unchanged.
- Dispatch integration now declares the published `dispatch-client==1.0.0`
  package from PyPI as a runtime dependency; the hashed export lockfiles and
  `uv.lock` were refreshed (`fastapi`, `pymdown-extensions`, and `ruff` adopt
  the Dependabot bumps). CI now pins Python 3.15 consistently across the
  toolchain and fixes the mypy ratchet, frontend generated-types toolchain,
  MSW 3 test setup, and dependency-audit workflow after the Dependabot updates.
- Dispatch integration: moving a managed task (or managed track subtask)
  to any non-done status is normal board workflow and stays managed; closing,
  deleting, or human open subtasks remain terminal/operator-owned conflicts.
- Runtime settings moved to PostgreSQL UI ownership: OIDC, retention,
  `ytmusic_explore_timeout_seconds`, `plex_client_id`, startup-bound logging
  level/format, worker concurrency, DB pool/statement timeouts, and the
  bulk-operation limit persist through the Settings API (secret set/keep/clear
  semantics, field-keyed validation errors, names-only legacy env import once
  when absent); OIDC, Plex client ID, and the bulk-operation limit apply live,
  retention applies live in the API with a Celery worker restart required, and
  the startup-bound settings are persisted immediately and applied on API and/or
  worker restart (startup engine rebuild/logging setup; worker concurrency on
  worker start). Save responses report accurate `restart_required` keys.
- Every UI-owned key (static keys, factory target keys, `secret_key`, and the
  moved startup-bound keys) is filtered from the Settings env/dotenv sources;
  legacy env vars are imported once at startup only when the stored row is
  absent (validated/normalized, sensitive values encrypted, names-only warning,
  never overriding stored rows) and are ignored afterwards. `SECRET_KEY` is
  setup-owned, filtered from env, and never auto-imported (no bypass of the
  setup wizard/token gate). Compose forwards bootstrap env only and no longer
  forwards `SECRET_KEY`, `CELERY_WORKER_CONCURRENCY`, `CELERY_LOG_LEVEL`,
  `LOG_FORMAT`, `DB_POOL_TIMEOUT_SECONDS`, or `DB_STATEMENT_TIMEOUT_MS`.
- `app_url` is a UI-owned runtime setting (Settings → Server): legacy
  `APP_URL` is imported once when no stored row exists (validated and
  origin-normalized) and ignored afterwards; Compose forwards bootstrap env only
  and no longer forwards `APP_URL`, OIDC, retention, auth-mode, or proxy
  runtime variables.
- Settings pages add shared dirty tracking with Reset/discard (disabled when
  clean), accessible ErrorSummary focus for local/API validation errors with
  inline-matched wording, API field-error clearing on edit, and restart
  notices; they never submit masked secret placeholders.
- JSON log vocabulary aligned with the fleet shared fields.
- Startup migrations serialised with a session advisory lock.
- Web data layer migrated to TanStack Query across scheduled syncs, the
  settings group and audit log, match rules list and editor, Explore, sync
  history and playlist tracks, and auth/setup probes.
- AuditLog limit moved to a URL search parameter.
- Metadata-driven target/settings derivation: target metadata payload from
  factories, a metadata-driven Targets page and setup flow, and symmetric
  `SettingsUpdate` handling.
- Backend service-layer refactor: centralised routers and DI aliases, sync
  and schedule services extracted, domain errors mapped to HTTP in one
  place, and plugin registries unified behind a type registry.
- Shared UI adoption: ui-components primitives and tokens, shared Vite and
  tooling bases/factory, and shared SVG icons consumed from the icons
  submodule, with subsequent ui-components repins.
- Frontend shared UI now installs `@jakeperalta7/ui-components` at the exact
  `1.0.1` pin from the public npm registry (no registry authentication)
  instead of consuming the `web/ui-components` Git submodule; the `web/icons`
  submodule is unchanged.
- Explore made playlist-only, with reworked browse layout, cards, and
  states.
- Setup wizard rebuilt on the shared first-run shell, with budgeted
  setup-token attempts.
- Magenta-plum accent scale added; brand-plex migrated to the accent scale.
- `docker-compose.yml` renamed to `compose.yaml`, and the compose project
  named `ampy3`.
- Dependabot configuration unified (grouped weekly updates), with dependency
  bumps landing for the Python, web, and GitHub Actions packages.
- Web build: bumped `@jakeperalta7/ui-components` to `1.0.2` and dropped the
  Vite tooling relative-import workaround
  (`build(web): bump @jakeperalta7/ui-components to 1.0.2; drop Vite tooling
  relative-import workaround`).
- Web build: bumped `@jakeperalta7/ui-components` to `1.0.3`.

### Removed

- The `ghcr.io/jakeperalta7/ampy3-worker` image and the Dockerfile `worker`
  build target (no compatibility alias).
- The `web/ui-components` Git submodule: the shared frontend UI is now the
  exact-pinned `@jakeperalta7/ui-components` npm dependency (the `web/icons`
  submodule remains).
- Live `SECRET_KEY` and `REQUIRE_AUTH` environment-variable support;
  `SECRET_KEY` is setup-owned and ignored from env (never auto-imported), and
  `REQUIRE_AUTH` is a UI-owned runtime setting (legacy env imported at most
  once only when no stored row exists, then ignored).
- Runtime env-only configuration for ALL UI-owned settings (auth/proxy/timeouts/
  caches/targets, OIDC, retention, `YTMUSIC_EXPLORE_TIMEOUT_SECONDS`,
  `PLEX_CLIENT_ID`, `APP_URL`, `MAX_BULK_OPERATIONS`, `CELERY_LOG_LEVEL`,
  `LOG_FORMAT`, `CELERY_WORKER_CONCURRENCY`, `DB_POOL_TIMEOUT_SECONDS`,
  `DB_STATEMENT_TIMEOUT_MS`), plus Compose forwarding of those runtime
  variables where present; edit these in Settings (one-time legacy env import
  only when no stored row exists, then ignored).
- MusicBrainz matching.
- Environment-provided setup token support; the setup token is now minted
  per boot.

### Fixed

- Backup test harness: create the `alembic_version` stamp table in the
  real-PostgreSQL round-trip scratch database.
- Alerting: `Ampy3PendingSyncsStuck` expression label matching fixed with
  `on()`/`sum`.
- Migration lint: existence-guard recognition tightened.
- Match-rules loading, probe-invalidation data drop, and setup targets
  retry.
- Run diff no longer collapses duplicate tracks, and the client-id insert
  race is handled.
- Matching correctness: normalised-title scoring, titles are no longer
  split on a hyphen inside a word, look-alike artists rejected, truncated
  titles recovered, Plex playlist wipes stopped, and the duration gate no
  longer rejects albums.
- A sync is no longer reported as successful when the target write failed,
  and the worker refreshes config at the sync task entry point.
- Manual dispatch locked, orphaned runs reaped, and schedule input
  validated.
- Empty target registry on startup.
- Web retries once with a fresh token after a CSRF 403.
- Accessibility fixes: graph node header text contrast raised to 4.5:1,
  native buttons classified, shared focus rings, and `ErrorBanner`
  documented.

### Security

- Setup bootstrap token with an unconfigured-state gate and local-session
  lifecycle.
- Stored master key env-wrapped, with completed rotation and worker config
  reload.
- Plex PIN bound server-side, callback limits, and right-walk proxy
  handling.
- Security headers, signed CSRF, WebSocket lifecycle fixes, and input
  bounds.
- Double-submit CSRF protection for mutating API requests.
- Database URL built safely.
- Fingerprint/cache keys derived from factories, with fail-closed handling
  for sensitive keys.
- Secret scanning: gitleaks fingerprint allowlist entries ignore
  `generic-api-key` false positives for migration-lint placeholder prose.
