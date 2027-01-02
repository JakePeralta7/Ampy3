# AGENTS.md

## Purpose

Ampy3 syncs YouTube Music playlists to Plex/Jellyfin via configurable match-rule graphs: FastAPI +
Celery (Valkey/PostgreSQL), React/TypeScript SPA, Docker Compose. Design/gotchas in
[`architecture.md`](docs/development/architecture.md) and [`implementation-notes.md`](docs/development/implementation-notes.md).

## Repository layout

- `app/` — flat deployable FastAPI + Celery app (`main.py` ASGI app, `api/`, `auth/` Plex SSO +
  optional OIDC, `core/`, `match_rules/`, `models.py`, `schemas/`, `services/`, `worker/`, `db.py`,
  `settings.py`, `constants.py`); `alembic/` + `alembic.ini` — PostgreSQL migrations, `migrate.py` CLI
  (`app/db.py:init_db()` applies them at API startup).
- `contracts/openapi-v1.json` — canonical OpenAPI contract for web codegen, `ampy3-client`, `ampy3-mcp`.
- `web/` — React SPA (Vite + Tailwind + Biome), `web/icons` submodule; see [`web/AGENTS.md`](web/AGENTS.md).
- `clients/python/` — independently versioned `ampy3-client` (`src/ampy3_client/` + `py.typed`); see
  [`clients/python/AGENTS.md`](clients/python/AGENTS.md).
- `mcp/ampy3-mcp/` — independently versioned `ampy3-mcp` stdio server (`src/ampy3_mcp/` + `py.typed`,
  own Docker context); see [`mcp/ampy3-mcp/AGENTS.md`](mcp/ampy3-mcp/AGENTS.md).
- `docs/` — MkDocs site (Material + mkdocstrings, Read the Docs); `tests/` — backend pytest;
  `tools/` — CI gates/generators (`verify.py`, `export_openapi.py`, `bump_version.py`);
  `scripts/` — utilities (`migration_lint.py`, `export_node_capabilities.py`); `docker/` — entrypoints.
- Root `Dockerfile` + `.dockerignore` build the single `web`+`worker` image;
  `mcp/ampy3-mcp/Dockerfile` is its own context. `compose.yaml` (prod) + `compose.dev.yaml` (dev
  overlay: hot-reload + Vite). `deploy/` omitted (deployment-only assets only; never Compose/Dockerfiles).
- Config/docs: `pyproject.toml`, `uv.lock`, committed hashed `requirements.lock`/`requirements-dev.lock`,
  `.env.example` (bootstrap keys only; no committed `.env`), `.editorconfig`, `SECURITY.md`,
  `mkdocs.yml`, `.readthedocs.yaml`, `environment.yml`.

## Commands

```bash
# Install locked env (.venv; --frozen fails on stale uv.lock)
uv sync --frozen --extra dev
# Python lint/format (same paths as CI)
uv run --frozen --extra dev ruff check app/ tests/ scripts/ tools/ migrate.py docker/
uv run --frozen --extra dev ruff format --check app/ tests/ scripts/ tools/ migrate.py docker/
uv run --frozen --extra dev ruff format app/ tests/ scripts/ tools/ migrate.py docker/
# Tests (bare pytest works from root; PG-gated tests skip unless AMPY3_TEST_DATABASE_URL
# names a disposable `_test` database; AMPY3_TEST_ALLOW_DESTRUCTIVE=1 overrides the name guard)
uv run --frozen --extra dev pytest
# Canonical verifier (mirrors CI; needs Docker or AMPY3_TEST_DATABASE_URL)
uv run --frozen --extra dev python tools/verify.py
# API locally from repo root (flat app/ importable; no PYTHONPATH)
uv run --frozen uvicorn app.main:app --host 0.0.0.0 --port 8000
uv run --frozen python tools/bump_version.py patch  # shared app/client/mcp version
uv run --frozen python tools/bump_version.py check
uv run --frozen python tools/export_openapi.py  # snapshot for SPA/client/MCP
uv run --frozen python tools/export_openapi.py --check
uv run --frozen python migrate.py bootstrap  # migrations
uv run --frozen python migrate.py upgrade
uv run --frozen python migrate.py autogen
uv run --frozen python migrate.py status
# Re-export hashed lockfiles after uv lock (committed; CI freshness gate)
uv export --frozen --no-dev --no-emit-project --format requirements-txt \
  --hashes --output-file requirements.lock
uv export --frozen --extra dev --no-emit-project --format requirements-txt \
  --hashes --output-file requirements-dev.lock
cd web && pnpm install --frozen-lockfile && pnpm run lint && pnpm run test:coverage && pnpm run build
docker compose up --build -d
docker compose -f compose.yaml -f compose.dev.yaml up
```

One shared release version (five version files plus mcp's exact `ampy3-client` pin) is managed by
`tools/bump_version.py` (host target map over the exact-pinned `quoin-devtools` versioning
helper); bump/lock/OpenAPI refresh and `vX.Y.Z` tag workflows are in
[`docs/development/contributing.md`](docs/development/contributing.md); frontend commands: [`web/AGENTS.md`](web/AGENTS.md).

## Conventions

- **Flat deployable / `src/` library split:** `app/` is deployable; `clients/python/src/ampy3_client/`
  and `mcp/ampy3-mcp/src/ampy3_mcp/` are publishable packages with `py.typed`. The server must never
  be imported by clients/MCP; layer direction is enforced by `tests/test_architecture_layers.py`.
- **Dual database engines:** async SQLAlchemy (`asyncpg`) for FastAPI, sync (`psycopg` v3) for
  Celery. Never mix session factories. Details: [`docs/development/implementation-notes.md`](docs/development/implementation-notes.md).
- **Configuration split (ADR 0009/0025):** env is bootstrap/deployment only (`DATABASE_*`, `APP_ENV`,
  `DEBUG`, `AMPY3_SECRET_WRAP_KEY`, Celery/Valkey wiring); runtime settings are UI-owned in PostgreSQL
  `config`. `SECRET_KEY` env is ignored (setup-owned DB master key); legacy env vars import once only
  when absent, then ignored. No `.env` committed or read. See [`docs/getting-started/configuration.md`](docs/getting-started/configuration.md).
- **Secrets:** never commit tokens/keys/credentials; sensitive config values are Fernet-encrypted at
  rest and write-only in the UI. Secret scanning and dependency audit run in CI.
- **PostgreSQL test database guard:** PG-gated tests build sync/async URLs through `tests/postgres.py`,
  which delegates URL normalization and the fail-closed destructive-name guard to exact-pinned
  `quoin-devtools`; the target database name must contain `_test` unless
  `AMPY3_TEST_ALLOW_DESTRUCTIVE=1` explicitly acknowledges destruction. CI and `tools/verify.py` use
  `ampy3_test`; never point the tests at a live deployment database.
- **Generated artifacts:** never hand-edit `contracts/openapi-v1.json`, `web/src/api/schema.d.ts`,
  `clients/python/src/ampy3_client/models/_generated.py` or
  `web/src/features/rules/nodeTypes.snapshot.json`; regenerate with `tools/export_openapi.py`,
  `pnpm run gen:api` (in `web/`), `clients/python/scripts/generate_models.py`,
  `python -m scripts.export_node_capabilities`. Generated docs are not hand-edited; committed
  `requirements*.lock` exports come from `uv.lock` (CI `lockfile` job), regenerate after changes.
- **Toolchain:** Python 3.15 (`>=3.15`), uv 0.14.0 (CI `setup-uv` + MCP Dockerfile), Node 26 / pnpm
  12.21.0 (CI + Dockerfiles). Dependabot covers uv (root/clients/python/mcp), npm (`/web`),
  Docker/compose and Actions. Exceptions: [`docs/development/implementation-notes.md#toolchain-baseline-and-exceptions`](docs/development/implementation-notes.md#toolchain-baseline-and-exceptions).
- **Docs:** longer product docs stay under `docs/`; keep README/AGENTS concise maps linking there.
  Ecosystem ADRs live only in the master hub; Ampy3 keeps no repo-local ADRs under `docs/decisions/`.
  Ampy3-specific API-token usage stays in [`docs/guides/api-tokens.md`](docs/guides/api-tokens.md)
  under hub ADR 0022 and Ampy3's implementation profile in hub ADR 0033.
- **Realtime dashboard:** `/api/v1/ws/dashboard` delivers all dashboard display
  data (protocol v1 snapshot, owner-scoped deltas, heartbeat) over WebSocket so
  the frontend needs no REST initial fetch/polling; worker changes reach the web
  process over the internal Valkey channel `ampy3:dashboard:events` and the
  lifespan-owned subscriber. See [`docs/guides/realtime-dashboard.md`](docs/guides/realtime-dashboard.md);
  keep REST schedule endpoints intact for mutations/other pages and do not break
  `/ws/syncs` or `/ws/pipeline/{id}`.
- **Change hygiene:** use `git mv` for moves, update all references atomically, keep behavior changes
  out of file moves, and commit generated freshness outputs with their source.
- **Test-suite health (ADR 0023):** global coverage floors stay at 76% backend / 37-30-30-38 web;
  ratchets in `[tool.ampy3.suite_health]` and `tests/suite_health/` enforce the PR runtime budget,
  slow lane (`@pytest.mark.slow` -> nightly), flake/quarantine owner+expiry, 80% diff coverage,
  critical-module mutation floors, invariants register, contract-surface test map (new OpenAPI
  route/MCP tool/client export/event must be mapped) and new-test justification (`Protects:`
  docstring / `// Protects:` comment, no snapshot-only or mock-call-only tests). See
  [`docs/development/suite-health.md`](docs/development/suite-health.md); checks run via
  `uv run --frozen --extra dev python tools/check_suite_health.py registers` and the CI/verify
  `pr-gate` step.

### Deliberate exceptions (ADR 0029)

- **Single root `Dockerfile` + `.dockerignore`** (deploy pattern 1): `web` and `worker` share one
  repo-root image; `docker/` holds entrypoints only. `mcp/ampy3-mcp/Dockerfile` + `.dockerignore` is
  an independent build context (pattern 2).
- **`deploy/` omitted:** no deployment-only assets exist; optional only for deployment-only assets
  (never canonical Compose or Dockerfiles, which stay at root / their service contexts).
- **`web/icons` Git submodule** is the documented SVG icon exception; `@jakeperalta7/ui-components`
  remains an exact-pinned npm package.
- **Committed `requirements.lock` / `requirements-dev.lock`** are generated exports from `uv.lock`
  with a CI freshness gate rather than ignored.
- **uv 0.14.0 pin / Python 3.15 floor** are intentional baseline exceptions recorded above.
