# Backup & restore

Two things to protect: the **Postgres database** (the source of truth for sync state, match rules, audit log, sessions, **and YouTube Music auth**), and any **custom match rules or schedules** you have (those live in the DB but are worth naming explicitly).

## Postgres backup

The database container exposes `pg_dump` / `pg_restore`. The simplest approach:

```bash
# Logical backup — works across Postgres major versions
docker compose exec -T postgres pg_dump -U "${DATABASE_USERNAME:-ampy3}" -Fc ampy3 > backup-$(date +%F).dump

# Restore (DESTRUCTIVE — wipes existing DB)
docker compose exec -T postgres dropdb -U "${DATABASE_USERNAME:-ampy3}" ampy3 --if-exists
docker compose exec -T postgres createdb -U "${DATABASE_USERNAME:-ampy3}" ampy3
docker compose exec -T postgres pg_restore -U "${DATABASE_USERNAME:-ampy3}" -d ampy3 --no-owner < backup-YYYY-MM-DD.dump
```

!!! tip "Schedule it"
    Run this from a cron job on the host, or from a separate "backup" container, with daily retention. The audit log table grows monotonically — most users want at least 30 days of history, with a longer cold-storage tier.

!!! danger "A database backup may contain the master key itself"
    Sensitive config values are Fernet-encrypted under the deployment's master key (`secret_key`), which lives in the same `config` table. When `AMPY3_SECRET_WRAP_KEY` is **not** set, the stored `secret_key` is legacy plaintext — so a `pg_dump` alone contains the master key and every credential encrypted under it. Treat such backups as secrets (encrypt at rest, restrict access). When `AMPY3_SECRET_WRAP_KEY` **is** set, the stored key is only usable wrapped under that env-only key (`wrapped:v1:`), so a leaked dump alone cannot decrypt the credential table — but you must then back up the wrap key separately, or the instance cannot be restored from the dump.

## Continuous WAL archiving (advanced)

For point-in-time recovery, enable Postgres WAL archiving in a custom override of `compose.yaml`:

```yaml
services:
  postgres:
    command: >
      postgres
      -c archive_mode=on
      -c archive_command='test ! -f /var/lib/postgresql/wal/%f && cp %p /var/lib/postgresql/wal/%f'
    volumes:
      - postgres_wal:/var/lib/postgresql/wal
```

Combined with a daily logical backup, this gives you both PITR and simple restores.

## Valkey

Valkey is configured with **RDB snapshots every 60s + AOF everysec**, so it can lose at most ~1 second of broker state on a crash. For most Ampy3 deployments this is fine — tasks re-enqueue on the next scheduler tick or manual run.

If you want zero broker loss, configure replication (`--replicaof ...`) or run a managed Redis-compatible service.

```bash
# Manual RDB snapshot
docker compose exec valkey redis-cli BGSAVE

# List RDB files
docker compose exec valkey ls -la /data
```

## YouTube Music auth

YouTube Music authentication is stored in the Postgres `config` table (key `ytmusic_auth`) — it is automatically covered by the database backups above. No separate cookie file to protect.

## Migration workflow

The `migrate.py` CLI manages schema changes:

```bash
# Show what's applied
python migrate.py status

# Apply pending migrations
python migrate.py upgrade

# Bootstrap a fresh database (creates schema from ORM models + stamps baseline)
python migrate.py bootstrap

# Generate a new migration after changing ORM models
python migrate.py autogen
```

`bootstrap` is what runs automatically at API startup via [`init_db()`][app.db.init_db] — see [`src/app/db.py`][app.db] for the exact behaviour. In a fresh DB it creates the schema from the ORM models and stamps it at head. In an existing DB it runs `upgrade()`. Both `init_db()` and `migrate.py upgrade` take the PostgreSQL session-level migration advisory lock (`MIGRATION_ADVISORY_LOCK_KEY = -0x416D70334C4F434B`, a fixed negative key disjoint from the non-negative per-sync worker lock), so concurrent starters wait instead of racing Alembic and the lock is released on success or failure. Revision history must remain single-headed (`tests/test_migration_heads.py`).

New revisions must also pass the expand/contract migration lint (`scripts/migration_lint.py`, exercised service-free by `tests/test_migration_expand_contract.py` under `pytest`): destructive or write-blocking DDL in `upgrade()` is contract-stage only, and indexes on pre-existing tables must be built with `postgresql_concurrently=True` inside an autocommit block. The few pre-lint shipped revisions are dispositioned in `alembic/migration_lint_exemptions.toml`, each with a stated reason. See the expand/contract migration lint section of the [architecture documentation](../development/architecture.md).


!!! warning "Downgrading after a bad release"
    `migrate.py` has no `downgrade` command, and the web service upgrades the schema to head on every startup — so never run old code against a schema it doesn't understand, and never downgrade while `web` is running (startup would immediately re-upgrade). To roll back:

    1. Stop the app: `docker compose stop web worker`
    2. Downgrade one step (or to the release you are rolling back to) with Alembic in a one-off web container. The web image's entrypoint (`docker/entrypoint.py`) ignores its arguments and starts Uvicorn, so a plain `docker compose run … web python -m alembic …` would boot the server instead of running Alembic — override the entrypoint: `docker compose run --rm --no-deps --entrypoint python web -m alembic -c alembic/alembic.ini downgrade -1`. This resolves in-image because the image's `WORKDIR` is `/app` with `alembic/` copied in, `PYTHONPATH=/app/src` is set, and Docker Compose forwards `DATABASE_USERNAME`/`DATABASE_PASSWORD` (plus the `AMPY3_*` vars) to the web service; Alembic takes its URL from `settings.sync_database_url` at runtime
    3. Deploy the old code/images (`AMPY3_IMAGE_TAG=<previous-release> docker compose up -d --build` or checkout the previous tag) and start the stack
    4. Verify `python migrate.py status` shows the expected revision and `/health/ready` is green

    Prefer restoring the pre-upgrade `pg_dump` when the bad release may have written data the downgrade migrations don't reverse.

!!! warning "Don't edit `alembic.ini`'s `sqlalchemy.url`"
    The placeholder URL is overridden at runtime from `settings.sync_database_url`. Editing the ini directly is a no-op at best, breakage at worst.

## Restore-from-zero procedure

Total loss (new VM, empty disks):

1. `git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3 && cd Ampy3`
2. Restore Postgres: `docker compose up -d postgres && docker compose exec -T postgres pg_restore ...` (this restores your YouTube Music auth too)
3. `docker compose up --build -d`
4. Verify: `curl http://localhost:8000/health`

## What to back up

| Data | Where | Backup method |
|------|-------|---------------|
| Sync state, match rules, schedules, audit log, sessions, owner token | Postgres | `pg_dump` (above) |
| YouTube Music auth | Postgres `Config` table (`ytmusic_auth`) | Covered by `pg_dump` |
| Plex SSO owner token | Postgres `Config` table | Covered by `pg_dump` — *but rotating your Plex password invalidates it* |
| Custom node handlers / source adapters | Source code in this repo | Git, not Postgres |
| Custom match-rule canvases | Postgres | Covered by `pg_dump` |

## Where to look next

- [Docker](docker.md) — service topology
- [Monitoring](monitoring.md) — verify your backups with the audit log query
- [`migrate.py`](https://github.com/JakePeralta7/Ampy3/blob/main/migrate.py) — migration CLI source