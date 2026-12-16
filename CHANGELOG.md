# Changelog

All notable changes to Ampy3 are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
New entries are added under [Unreleased] until a release is tagged; earlier
changes are recorded in git history and GitHub releases.

## [Unreleased]

### Added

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
- UI-owned retention controls (enabled, sync-run days, audit days, batch size)
  and Explore timeout in Settings → Infrastructure, with read-only
  deployment-managed log level/format facts; save responses report additive
  `restart_required` keys rendered as an accessible restart notice (restart
  the Celery worker for retention sweeps).

### Changed

- Runtime settings moved to PostgreSQL UI ownership: OIDC, retention,
  `ytmusic_explore_timeout_seconds`, and `plex_client_id` persist through the
  Settings API (secret set/keep/clear semantics, field-keyed validation errors,
  names-only legacy env import once when absent); OIDC and Plex client ID apply
  live, retention applies live in the API with a Celery worker restart required.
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
- Explore made playlist-only, with reworked browse layout, cards, and
  states.
- Setup wizard rebuilt on the shared first-run shell, with budgeted
  setup-token attempts.
- Magenta-plum accent scale added; brand-plex migrated to the accent scale.
- `docker-compose.yml` renamed to `compose.yaml`, and the compose project
  named `ampy3`.
- Dependabot configuration unified (grouped weekly updates), with dependency
  bumps landing for the Python, web, and GitHub Actions packages.

### Removed

- `SECRET_KEY` and `REQUIRE_AUTH` environment-variable support; configuration
  is now only via the setup wizard.
- Runtime env-only configuration for OIDC, retention,
  `YTMUSIC_EXPLORE_TIMEOUT_SECONDS`, `PLEX_CLIENT_ID`, and `APP_URL`, plus
  Compose forwarding of those runtime variables where present; edit these in
  Settings (one-time legacy env import only when no stored row exists).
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
