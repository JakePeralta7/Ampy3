# AGENTS.md

## Purpose

Ampy3 syncs YouTube Music playlists to Plex/Jellyfin by matching each source
track against your own library with configurable rule graphs. It is a
Python/FastAPI backend with Celery workers and Valkey/PostgreSQL, serving a
React/TypeScript SPA and deployed with Docker Compose. Deeper design and
implementation notes live in
[`docs/development/architecture.md`](docs/development/architecture.md) and
[`docs/development/implementation-notes.md`](docs/development/implementation-notes.md).

## Repository layout

- `app/` — flat deployable Python app (FastAPI + Celery):
  `app/main.py` is the ASGI app, `app/api/` route handlers, `app/auth/` Plex
  SSO + optional OIDC, `app/core/` domain logic, `app/match_rules/` rule
  schema/defaults, `app/models.py`, `app/schemas/`, `app/services/`,
  `app/worker/`, `app/db.py`, `app/settings.py`, `app/constants.py`.
- `alembic/` + `alembic.ini` — PostgreSQL migrations and Alembic config
  (`app/db.py:init_db()` applies them at API startup; `migrate.py` is the CLI).
- `web/` — React SPA (Vite + Tailwind + Biome); `web/icons` is a Git
  submodule. See [`web/AGENTS.md`](web/AGENTS.md).
- `clients/python/` — independently versioned `ampy3-client` project with
  `src/ampy3_client/` + `py.typed`. See [`clients/python/AGENTS.md`](clients/python/AGENTS.md).
- `mcp/ampy3-mcp/` — independently versioned `ampy3-mcp` stdio server with
  `src/ampy3_mcp/` + `py.typed`, its own `Dockerfile` and `.dockerignore`. See
  [`mcp/ampy3-mcp/AGENTS.md`](mcp/ampy3-mcp/AGENTS.md).
- `docs/` — MkDocs site (Material + mkdocstrings), published on Read the Docs;
  longer docs and runbooks live here, root README is the pointer.
- `tests/` — backend pytest suite (unit, contract, SQLite-backed, and
  PostgreSQL-gated integration/Celery E2E tests); subprojects own their tests.
- `tools/` — CI-wired gates and generators (`verify.py`, `export_openapi.py`,
  `bump_version.py`); `scripts/` — developer/operator utilities
  (`migration_lint.py`, `export_node_capabilities.py`).
- `docker/` — container entrypoints (`entrypoint.py`,
  `worker-entrypoint.sh`). Root `Dockerfile` is the single root-context app
  image shared by `web` and `worker`; root `.dockerignore` is strict.
  `mcp/ampy3-mcp/Dockerfile` builds from its own project context.
- `compose.yaml` (production stack) and `compose.dev.yaml` (dev overlay:
  hot-reload + Vite). `deploy/` is intentionally omitted: there are no
  deployment-only assets beyond Compose, Dockerfiles and `docs/operations/`.
- Root config: `pyproject.toml`, `uv.lock`, committed hashed exports
  `requirements.lock`/`requirements-dev.lock`, `.env.example` policy (no
  committed `.env`), `mkdocs.yml`, `.readthedocs.yaml`, `environment.yml`.

## Commands

```bash
# Install the locked environment (uv sync creates .venv; --frozen fails if
# uv.lock is stale, matching CI)
uv sync --frozen --extra dev

# Python lint/format from repo root (same paths as CI)
uv run --frozen --extra dev ruff check app/ tests/ scripts/ tools/ migrate.py docker/
uv run --frozen --extra dev ruff format --check app/ tests/ scripts/ tools/ migrate.py docker/
uv run --frozen --extra dev ruff format app/ tests/ scripts/ tools/ migrate.py docker/

# Tests (bare `pytest` works from repo root; PostgreSQL-gated tests skip
# unless AMPY3_TEST_DATABASE_URL is set)
uv run --frozen --extra dev pytest

# Canonical local verifier (mirrors CI in order; needs Docker or
# AMPY3_TEST_DATABASE_URL for the PostgreSQL steps)
uv run --frozen --extra dev python tools/verify.py

# Run the API locally from the repo root (flat app/ is importable directly;
# no PYTHONPATH needed)
uv run --frozen uvicorn app.main:app --host 0.0.0.0 --port 8000

# Version source of truth + shared app/client/mcp bump + check
uv run --frozen python tools/bump_version.py patch
uv run --frozen python tools/bump_version.py check

# Regenerate/freshness-check the API snapshot consumed by the SPA/client/MCP
uv run --frozen python tools/export_openapi.py
uv run --frozen python tools/export_openapi.py --check

# Database migrations
uv run --frozen python migrate.py bootstrap
uv run --frozen python migrate.py upgrade
uv run --frozen python migrate.py autogen
uv run --frozen python migrate.py status

# Re-export hashed lockfiles after `uv lock` (committed; CI freshness gate)
uv export --frozen --no-dev --no-emit-project --format requirements-txt \
  --hashes --output-file requirements.lock
uv export --frozen --extra dev --no-emit-project --format requirements-txt \
  --hashes --output-file requirements-dev.lock

# Frontend (see web/AGENTS.md for the full list)
cd web && pnpm install --frozen-lockfile && pnpm run lint && pnpm run test:coverage && pnpm run build

# Docker stack (production base compose; dev overlay)
docker compose up --build -d
docker compose -f compose.yaml -f compose.dev.yaml up
```

The app, `ampy3-client` and `ampy3-mcp` share one release version defined in
five files (`pyproject.toml`, `app/__init__.py`, `web/package.json`,
`clients/python/pyproject.toml`, `mcp/ampy3-mcp/pyproject.toml`) plus mcp's
exact `ampy3-client==<version>` pin. Use `tools/bump_version.py`; after a bump
refresh locks, exports and the OpenAPI snapshot as documented in
[`docs/development/contributing.md`](docs/development/contributing.md).
Releases are driven by one shared `vX.Y.Z` tag (`release.yml`,
`publish-ampy3-client.yml`, `publish-ampy3-mcp.yml`).

## Conventions

- **Flat deployable / `src/` library split:** `app/` is the deployable app;
  `clients/python/src/ampy3_client/` and `mcp/ampy3-mcp/src/ampy3_mcp/` are
  publishable packages with `py.typed`. The server must never be imported by
  clients/MCP; layer direction is enforced by `tests/test_architecture_layers.py`.
- **Dual database engines:** async SQLAlchemy (`asyncpg`) for FastAPI,
  sync (`psycopg` v3) for Celery. Never mix session factories. Full details in
  [`docs/development/implementation-notes.md`](docs/development/implementation-notes.md).
- **Configuration split (ADR 0009/0025):** bootstrap/deployment env vars only
  (`DATABASE_*`, `APP_ENV`, `DEBUG`, `AMPY3_SECRET_WRAP_KEY`, Celery/Valkey
  wiring); product/runtime settings are UI-owned in the PostgreSQL `config`
  table. `SECRET_KEY` env is ignored (setup-owned master key in the DB); legacy
  env vars are imported once only when the row is absent, then ignored. No
  `.env` file is committed or read by the app. See
  [`docs/getting-started/configuration.md`](docs/getting-started/configuration.md).
- **Secrets:** never commit tokens/keys/credentials; sensitive config values
  are Fernet-encrypted at rest and write-only in the UI. Secret scanning and
  dependency audit run in CI.
- **Generated artifacts:** never hand-edit `web/src/api/openapi.json`,
  `web/src/api/schema.d.ts` or `web/src/features/rules/nodeTypes.snapshot.json`;
  regenerate with `tools/export_openapi.py`,
  `pnpm run gen:api` (in `web/`) and
  `python -m scripts.export_node_capabilities`. Generated docs are not
  hand-edited. Committed `requirements*.lock` exports are generated from
  `uv.lock` and guarded by the CI `lockfile` job; regenerate after any
  dependency change.
- **Toolchain:** Python 3.15 (`requires-python >=3.15`), uv 0.14.0 pinned in
  CI (`setup-uv`) and the MCP Dockerfile, Node 26 / pnpm 12.21.0 pinned in CI
  and Dockerfiles. Dependabot covers uv (root/clients/python/mcp), npm (`/web`),
  Docker/compose and GitHub Actions. Toolchain exceptions are recorded in
  [`docs/development/implementation-notes.md#toolchain-baseline-and-exceptions`](docs/development/implementation-notes.md#toolchain-baseline-and-exceptions).
- **Docs:** longer product docs stay under `docs/`; keep README/AGENTS concise
  maps linking there. Ecosystem ADRs live only in the hub; this repo keeps only
  its local API-token decision note under `docs/decisions/`.
- **Change hygiene:** use `git mv` for moves, update all references atomically,
  keep behavior changes out of file moves, and commit generated freshness
  outputs with their source.

### Deliberate exceptions (ADR 0029)

- **Single root `Dockerfile` + root `.dockerignore`** (deploy pattern 1) is
  kept because `web` and `worker` share one app image built from the repo root;
  `docker/` holds entrypoints only. `mcp/ampy3-mcp/Dockerfile` +
  `.dockerignore` is an independent project build context (pattern 2).
- **`deploy/` is omitted** because no deployment-only assets exist outside
  Compose/Dockerfiles and `docs/operations/`.
- **`web/icons` Git submodule** remains the documented exception for SVG icon
  assets; `@jakeperalta7/ui-components` remains an exact-pinned npm package.
- **`requirements.lock` / `requirements-dev.lock` are committed** generated
  exports from `uv.lock` (with a CI freshness gate) rather than ignored.
- **Contract path:** the OpenAPI snapshot currently lives at
  `web/src/api/openapi.json` (exported by `tools/export_openapi.py`, consumed
  by web codegen, `ampy3-client` and `ampy3-mcp`); moving it to
  `contracts/openapi-v1.json` is a tracked follow-up wave item.
- **uv 0.14.0 pin / Python 3.15 floor** are intentional baseline exceptions
  recorded above.
