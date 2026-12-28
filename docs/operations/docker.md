# Docker operations

The Compose stack at [`compose.yaml`](https://github.com/JakePeralta7/Ampy3/blob/main/compose.yaml) is the production deployment. This page documents the topology, healthchecks, and operational gotchas.

## Service topology

```mermaid
flowchart LR
    Browser --> web
    web -->|asyncpg| postgres
    web -->|celery enqueue| valkey
    worker -->|psycopg v3| postgres
    worker -->|celery consume| valkey
    worker -->|HTTPS| Plex[(Plex / Jellyfin)]
    web -->|HTTPS| Plex
```

| Service | Image | Role |
|---------|-------|------|
| `web` | `ghcr.io/jakeperalta7/ampy3:TAG` | FastAPI + Uvicorn + APScheduler |
| `worker` | `ghcr.io/jakeperalta7/ampy3:TAG` | Celery worker that runs sync tasks (same image, different entrypoint/command) |
| `postgres` | `postgres:19-alpine` (digest-pinned in Compose) | Async + sync DB engine |
| `valkey` | `valkey/valkey` (digest-pinned in Compose) | Celery broker + result backend |

Both app services run the same image. `worker` only overrides the container
process in Compose:

```yaml
entrypoint: ["/app/docker/worker-entrypoint.sh"]
command: ["celery", "-A", "app.worker.app", "worker"]
```

There is no separate worker image or Dockerfile `worker` target. The root
`Dockerfile` (single root-context app image, pattern 1 in ADR 0029) contains
both entrypoints, the frontend bundle, ffmpeg/curl/psql and runs as the
non-root `appuser`. The dev overlay (`compose.dev.yaml`) bind-mounts `app/`,
`alembic/`, `alembic.ini` and `migrate.py`. Outside Compose, the default
process is the web API; to run a worker container use
`docker run --entrypoint /app/docker/worker-entrypoint.sh <image> celery -A app.worker.app worker`.
The `ampy3-mcp` image is independent: its Dockerfile and `.dockerignore` live
under `mcp/ampy3-mcp/` and build from that project context.

## Healthchecks

Every service has a Docker-level healthcheck:

- **`postgres`**: `pg_isready -U ${DATABASE_USERNAME}` every 10s
- **`valkey`**: `redis-cli ping` every 10s
- **`web`**: `curl -f http://localhost:80/health` (liveness) every 30s with a 15s start period. The container healthcheck deliberately probes liveness, not readiness (`/health/ready`, now also canonical as `/readyz`): a database outage must not mark `web` unhealthy or restart-loop it, since restarting `web` cannot fix Postgres. Readiness remains for operators/external checkers.
- **`worker`**: `celery -A app.worker.app inspect ping` (grepping for `pong`) every 30s with a long 120s start period, via an entrypoint-aware probe: while the instance is unconfigured the worker entrypoint waits for setup to complete before starting Celery, and that wait can last indefinitely on first boot — so the probe reports healthy until Celery is actually PID 1, then requires a pong. A running-but-dead worker therefore still goes unhealthy without fresh installs flapping.

`web` and `worker` both wait for `postgres` and `valkey` to be `service_healthy` before starting.

## Volumes

| Volume | Service | Purpose |
|--------|---------|---------|
| `postgres_data` | `postgres` | Postgres data dir — **back this up** |
| `valkey_data` | `valkey` | Valkey persistence (RDB snapshots every 60s + AOF everysec) |

There is **no cookie volume mount** — YouTube Music authentication is pasted in via Settings → Sources and persisted in the Postgres `config` table.

Trusted custom CA certificates (**Settings → Trusted CAs**) are likewise stored in the PostgreSQL `trusted_cas` table, not a host file or shared volume. `web` and `worker` each build an in-memory TLS trust context from the table at startup and refresh it on changes and before outbound target operations/sync tasks (invalidating cached Plex/Jellyfin clients when trust changes; Lidarr refreshes before its operations), so no new volume or restart is required.

!!! warning "Major PostgreSQL upgrades are not in-place"
    The stack pins PostgreSQL 19, whose official entrypoint refuses to start on an existing PostgreSQL 18 volume carrying data under `/var/lib/postgresql/18/docker` (guarded old-data paths; earlier majors are likewise not usable in place). Before switching images, take a `pg_dumpall` backup with the matching client and back up the entire `postgres_data` volume. Restore the SQL dump into a fresh PostgreSQL 19 cluster on an empty volume, run `pg_upgrade`, or relocate the old data out of the guarded `/var/lib/postgresql/*/docker` paths before starting PG19. Do not treat a `pull`/`up` as a drop-in database major upgrade; see [Backup & restore](backup-restore.md#major-postgresql-upgrades).

## Common commands

```bash
# Bring the stack up (base Compose is the production entrypoint; there is no
# auto-loaded override file, so explicit -f compose.yaml is optional)
docker compose -f compose.yaml up --build -d

# Dev overlay: hot-reload backend + Vite on :5173, sets APP_ENV=development
docker compose -f compose.yaml -f compose.dev.yaml up

# Tail logs from a single service
docker compose logs -f web
docker compose logs -f worker

# Restart a single service (e.g. after editing env vars)
docker compose up -d --no-deps web

# Run a one-off command inside a service
docker compose exec web python migrate.py status
docker compose exec postgres psql -U "${DATABASE_USERNAME}" ampy3

# Open a Celery shell to inspect queue depth
docker compose exec worker celery -A app.worker.app inspect ping

# Drop the DB (DESTRUCTIVE — drops all syncs, match rules, audit log, sessions)
docker compose down -v
```

## Environment overrides

The Compose file reads from the shell environment so you can override per-launch without editing files:

```bash
APP_PORT=9000 \
DATABASE_USERNAME=ampy3 \
DATABASE_PASSWORD=secure_password \
AMPY3_IMAGE_TAG=0.1.0 \
    docker compose up --build -d
```

`DATABASE_USERNAME` and `DATABASE_PASSWORD` are required; Compose fails fast when either is unset. Compose forwards only bootstrap/deployment environment variables from the host environment to `web` and `worker` (see [Configuration](../getting-started/configuration.md)): database connection variables (`DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`), `APP_ENV`, `DEBUG`, `AMPY3_SECRET_WRAP_KEY`, `CELERY_BROKER_URL`, and `CELERY_RESULT_BACKEND` (`worker` also receives `VALKEY_HOST`/`VALKEY_PORT`). Runtime settings — App URL, OIDC, retention, auth mode, trusted proxies, timeout/cache tuning, Plex client ID, logging level/format, worker concurrency, DB pool/statement timeouts, and the bulk-operation limit — are UI-owned, stored in PostgreSQL, and edited in the browser; Compose does not forward them. `SECRET_KEY` is setup-owned and neither forwarded nor read (the master key is stored in the database by the setup wizard). Legacy runtime env vars for any UI-owned setting are imported at most once when no stored row exists and are ignored afterwards (startup logs a names-only warning). Third-party images are pinned by manifest digest — update the digest in `compose.yaml` deliberately when upgrading Postgres or Valkey. `POSTGRES_INITDB_ARGS` applies only when `postgres_data` is empty; recreate the volume if you change connection settings on an existing deployment.

Security and runtime configuration are handled by the setup wizard on first boot and the Settings UI afterwards, stored in the database.

See [Configuration](../getting-started/configuration.md) for the full env-var reference.

## Updating

```bash
git pull
docker compose pull                # pull base images (postgres, valkey)
docker compose up --build -d       # rebuild the app image if code changed
```

Migrations run automatically at API startup via `init_db()` in `app/db.py`. If a migration fails, the API exits non‑zero and `docker compose ps` will show `web` as unhealthy — check `docker compose logs web`.

!!! warning "Upgrading from PostgreSQL 18 (or earlier)"
    `docker compose pull` and `docker compose up` are not a drop-in database major upgrade: the PostgreSQL 19 entrypoint refuses an existing PostgreSQL 18 data volume. Take a `pg_dumpall` backup and back up `postgres_data`, then restore into a fresh PG19 volume or run `pg_upgrade`; see [Backup & restore](backup-restore.md#major-postgresql-upgrades).

## Networking

The `web` and `worker` containers reach each other over the default Compose network. The browser reaches `web` over the host port (`APP_PORT`, default 8000). Plex/Jellyfin can be on the same host (use `host.docker.internal` on macOS/Windows, or `--network host` on Linux) or a different machine.

## Resource limits

None are set by default - if you run into OOMs, add `deploy.resources.limits.memory` to each service in `compose.yaml`. The worker is the most likely candidate (matching large playlists expands every artist's catalogue).

## Where to look next

- [Monitoring](monitoring.md) — where to look when something goes wrong
- [Backup & restore](backup-restore.md) — protecting your data
- [`compose.yaml`](https://github.com/JakePeralta7/Ampy3/blob/main/compose.yaml) — source of truth