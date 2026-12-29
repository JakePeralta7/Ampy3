# Ampy3

[![CI](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml)
[![Read the Docs](https://img.shields.io/readthedocs/ampy3)](https://ampy3.readthedocs.io/)

<video autoplay loop muted playsinline controls width="100%" poster="docs/assets/animations/ampy3-hero-poster.png" aria-label="Ampy3 hero animation">
  <source src="docs/assets/animations/ampy3-hero.webm" type="video/webm">
  <source src="docs/assets/animations/ampy3-hero.mp4" type="video/mp4">
  <a href="docs/assets/animations/ampy3-hero.mp4">Watch the Ampy3 hero animation</a>
</video>

Syncs YouTube Music playlists to Plex or Jellyfin by matching each track
against your own library with configurable rule graphs.

## Quick Start

```bash
git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3 && cd Ampy3
# Set DATABASE_USERNAME and DATABASE_PASSWORD in your environment
docker compose up --build -d
```

Open `http://localhost:8000` — the setup wizard configures security and
connects your target server. The API binds to `127.0.0.1` by default; set
`APP_BIND=0.0.0.0` to expose it to your LAN. If you cloned without
`--recurse-submodules`, run `git submodule update --init --recursive` before
building (the frontend copies its SVG icon set from the `web/icons` submodule).
The shared UI package (`@jakeperalta7/ui-components`, exact-pinned in
`web/package.json`) installs from the public npm registry and needs no
authentication.

## Configuration

Only bootstrap/deployment variables come from the environment:
`DATABASE_HOST`/`PORT`/`NAME`/`USERNAME`/`PASSWORD` (`USERNAME` and `PASSWORD`
are required), `APP_ENV`, `DEBUG`, `AMPY3_SECRET_WRAP_KEY` and
Celery/Valkey wiring. Runtime settings — auth mode, Plex SSO, optional OIDC,
App URL, retention, proxies, logging/worker/DB knobs — are UI-owned in the
PostgreSQL `config` table (ADR 0009/0025). `SECRET_KEY` env is ignored; the
setup wizard stores the master key encrypted in the database. Legacy runtime
env vars are imported once only when no stored value exists and are ignored
afterwards. Never commit `.env` or secrets. See
[docs/getting-started/configuration.md](docs/getting-started/configuration.md)
and [docs/guides/auth.md](docs/guides/auth.md).

## Repository layout

- `app/` — deployable FastAPI + Celery backend (`app/main.py` is the ASGI app;
  `app/api`, `app/core`, `app/services`, `app/worker`, `app/schemas`).
- `alembic/` + `alembic.ini` — PostgreSQL migrations; `migrate.py` CLI.
- `contracts/openapi-v1.json` — canonical committed OpenAPI contract.
- `web/` — React + TypeScript SPA (Vite, Tailwind, Biome); `web/icons` is a
  submodule. Frontend commands live in `web/AGENTS.md`.
- `clients/python/` — published `ampy3-client` (`src/ampy3_client/` + `py.typed`).
- `mcp/ampy3-mcp/` — published `ampy3-mcp` stdio server
  (`src/ampy3_mcp/` + `py.typed`).
- `docs/` — docs site (MkDocs Material, published on Read the Docs).
- `tests/`, `tools/`, `scripts/`, `docker/` — backend tests, CI gates/
  generators (`tools/verify.py`, `tools/export_openapi.py`,
  `tools/bump_version.py`), developer utilities and container entrypoints.
- Root deployment: `compose.yaml` (stack), `compose.dev.yaml` (dev overlay:
  hot reload + Vite on `:5173`), root `Dockerfile` + `.dockerignore` for the
  single app image shared by `web` and `worker`.

## Documentation and verification

- Docs site: <https://ampy3.readthedocs.io/> (index at
  [docs/index.md](docs/index.md); screenshots there).
- Architecture and implementation notes:
  [docs/development/architecture.md](docs/development/architecture.md),
  [docs/development/implementation-notes.md](docs/development/implementation-notes.md).
- Optional integrations:
  [Dispatch](docs/integrations/dispatch.md) and
  [Lidarr](docs/integrations/lidarr.md).
- Operations (Docker, backup/restore, monitoring, alerting):
  [docs/operations/](docs/operations/).
- Local development and checks: [docs/development/local-setup.md](docs/development/local-setup.md);
  one command runs the CI sequence locally: `python tools/verify.py` (see
  `AGENTS.md` for prerequisites).
- Release versioning: one shared `vX.Y.Z` tag driven by
  `tools/bump_version.py`; see
  [docs/development/contributing.md](docs/development/contributing.md).

## Stack

- **Backend:** Python 3.15 / FastAPI + Celery workers
- **Frontend:** React / TypeScript / Tailwind (Vite)
- **Infra:** Docker Compose, PostgreSQL 19, Valkey (Redis-compatible)
