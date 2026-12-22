# Local setup

This page walks through running Ampy3 end-to-end on your laptop, without Docker, so you can iterate quickly on backend or frontend code.

## Prerequisites

- **uv** (the version pinned in CI) — creates `.venv` and installs the locked dependencies from `uv.lock`; no separate virtualenv or unpinned install step
- **Python** 3.15 (the version pinned in `pyproject.toml`, CI and the Docker image; Read the Docs builds the docs with it via the Conda environment in `environment.yml`)
- **Node.js** 26 and **pnpm** 12.21.0 (the version pinned in `web/package.json`)
- **Postgres** 18 reachable from your laptop (or run it in Docker: `docker run -d --name ampy3-pg -p 5432:5432 -e POSTGRES_USER=ampy3 -e POSTGRES_PASSWORD=ampy3 -e POSTGRES_DB=ampy3 postgres:18-alpine`)
- **Valkey** (or Redis) reachable from your laptop: `docker run -d --name ampy3-valkey -p 6379:6379 valkey/valkey:latest`

## Backend setup

```bash
git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3
cd Ampy3

# Install with dev + docs extras from the lockfile
# (uv sync creates .venv; --frozen fails if uv.lock is stale, matching CI)
uv sync --frozen --extra dev --extra docs

# Set PYTHONPATH — the package lives under src/, not at the repo root
export PYTHONPATH=$PWD/src         # Windows PowerShell: $env:PYTHONPATH = "$PWD\src"

# Point at your local database and Valkey
export DATABASE_USERNAME=ampy3
export DATABASE_PASSWORD=ampy3
export CELERY_BROKER_URL=redis://localhost:6379/0
export CELERY_RESULT_BACKEND=redis://localhost:6379/1

# Apply migrations
uv run --frozen --extra dev --extra docs python migrate.py upgrade

# Run the API
uv run --frozen --extra dev --extra docs uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# In a second terminal, run a Celery worker
export PYTHONPATH=$PWD/src         # and the same CELERY_BROKER_URL
uv run --frozen --extra dev --extra docs celery -A app.worker.app worker --loglevel=info --concurrency=1
```

!!! danger "`PYTHONPATH` is required"
    The package layout is `src/app/...`, so without `PYTHONPATH=$PWD/src` you'll see `ModuleNotFoundError: No module named 'app'`. The Dockerfile sets this for you automatically; you have to set it yourself when running locally.

!!! tip "PowerShell users"
    ```powershell
    $env:PYTHONPATH = "$PWD\src"
    ```

## Frontend setup

In a third terminal:

```bash
cd web
pnpm install --frozen-lockfile
pnpm run dev
```

Vite serves the React UI on `http://localhost:5173` and proxies `/api` to your Uvicorn on `:8000`. No CORS configuration needed in development.

## API key / auth in dev

`require_auth` defaults to `false`. Leave it that way locally — the UI will skip the Plex SSO wizard and you can connect a Plex/Jellyfin target directly.

If you want to test the auth flow locally, complete the setup wizard first and then enable **Require Authentication** in **Settings → Security**; the App URL defaults to `http://localhost:8000` and can be edited in **Settings → Server**. Auth settings are UI-owned and stored in Postgres; there is no env-only switch when running the stack normally. The setup wizard stores the master key in the database; `SECRET_KEY` env is not live configuration and is ignored with a names-only warning. Legacy UI-owned env vars (including `APP_URL`) are imported once only when no stored value exists and are ignored afterwards.

Then visit `http://localhost:8000/api/auth/plex/login` to start the Plex SSO flow.

The optional OIDC sign-in is off by default; configure it in **Settings → Security → SSO / OpenID Connect** (issuer, client ID, redirect URI, optional write-only client secret, allowed groups), for example against a local test identity provider. Start at `/api/auth/oidc/login`; the callback URL must match the configured Redirect URI. Legacy `OIDC_*` environment variables are imported once only when no stored value exists and are ignored afterwards. See [Auth](../guides/auth.md#optional-oidc-sign-in).

## Verifying everything is wired up

```bash
# API health
curl http://localhost:8000/health

# Swagger UI (dev only)
open http://localhost:8000/docs

# Celery worker ping
docker exec ampy3-valkey redis-cli ping
uv run --frozen --extra dev --extra docs celery -A app.worker.app inspect ping -d celery@$(hostname)
```

## Common dev workflow

| Task | Command |
|------|---------|
| Format code | `uv run --frozen --extra dev ruff format src/ tests/ scripts/ bump_version.py migrate.py docker/` |
| Lint | `uv run --frozen --extra dev ruff check src/ tests/ scripts/ bump_version.py migrate.py docker/` |
| Run tests | `uv run --frozen --extra dev pytest` (bare run works: `tests/conftest.py` defaults the required env vars; PG-gated tests need `AMPY3_TEST_DATABASE_URL`) |
| Type-check | mypy `--strict` on the CI ratchet list (see [Lint, format & test](lint-format-test.md)) |
| Frontend lint | `cd web && pnpm run lint` |
| Frontend build | `cd web && pnpm run build` |
| Build docs locally | `uv run --frozen --extra docs mkdocs serve` |

See [Lint, format & test](lint-format-test.md) for details.

## Resetting the dev DB

```bash
# Wipe and recreate
docker exec ampy3-pg dropdb -U "${DATABASE_USERNAME:-ampy3}" ampy3 --if-exists
docker exec ampy3-pg createdb -U "${DATABASE_USERNAME:-ampy3}" ampy3
uv run --frozen --extra dev --extra docs python migrate.py bootstrap          # creates schema from ORM + seeds default match rules
```

## IDE setup

- **VS Code**: Python + Pylance + Ruff extension; TypeScript + Biome extension. Set `"python.analysis.extraPaths": ["src"]` in `.vscode/settings.json`.
- **PyCharm**: mark `src/` as a Sources root.

## Where to look next

- [Architecture](architecture.md) — what's actually in the repo and why
- [Lint, format & test](lint-format-test.md) — keep CI green
- [Contributing](contributing.md) — branch / PR conventions