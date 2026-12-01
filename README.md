# Ampy3

[![CI](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JakePeralta7/Ampy3/actions/workflows/ci.yml)

Syncs YouTube Music playlists to Plex or Jellyfin by matching each track against your own library with configurable rule graphs.

## Quick Start

```bash
git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3 && cd Ampy3
# Set DATABASE_USERNAME, DATABASE_PASSWORD, and APP_URL in your environment
docker compose up --build -d
```

If you cloned without `--recurse-submodules`, run `git submodule update --init --recursive`
before building — the frontend imports shared UI source from `web/ui-components` via `@ui`.

Open `http://localhost:8000` — the setup wizard walks you through initial security
configuration and connects your target server.

The API binds to `127.0.0.1` by default, so it is only reachable from this
machine. To expose it to your LAN set `APP_BIND=0.0.0.0` in your environment.

## Screenshots

![Plex server setup](screenshots/plex-setup.png)

![Dashboard](screenshots/dashboard.png)

![Syncs](screenshots/syncs.png)

![Adding a sync schedule](screenshots/sync-create.png)

![Explore](screenshots/explore.png)

![Audit log](screenshots/audit.png)

![Settings — Config](screenshots/settings.png)

![Settings — Targets](screenshots/settings-targets.png)

![Settings — Match rules](screenshots/settings-matching.png)

On first launch Ampy3 walks you through selecting your Plex server. Other pages (Dashboard, Syncs, Explore, Audit Log, Settings) unlock once a target server is configured.

## Stack

- **Backend:** Python / FastAPI + Celery workers
- **Frontend:** React / TypeScript / Tailwind
- **Infra:** Docker Compose, PostgreSQL, Valkey (Redis)