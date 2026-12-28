# Backup & restore

Two things to protect: the **Postgres database** (the source of truth for sync state, match rules, audit log, sessions, **and YouTube Music auth**), and — when the master key is wrapped — the **deployment wrap key** that makes the credential table decryptable (see [The wrap-key pair rule](#the-wrap-key-pair-rule)). Everything else the app needs is either in the database, re-derivable (Valkey broker/cache), or versioned in this repository (source code, match-rule defaults).

## Backup producer

The supported way to take a backup is the in-repo producer, which runs `pg_dump -Fc` (custom format) against the configured database and writes one timestamped backup set: a dump file plus a JSON manifest.

```bash
# From a checkout (needs a pg_dump with major >= the server major on PATH,
# or AMPY3_PG_DUMP_BIN pointing at one):
python -m app.backup --output-dir /path/to/backups

# In the app image (mount the output directory; --entrypoint overrides the
# web entrypoint, exactly as for the Alembic downgrade runbook below):
docker compose run --rm --no-deps -v "$PWD/backups:/backups" --entrypoint python web -m app.backup --output-dir /backups
```

Configuration, in precedence order:

| Setting | CLI | Environment | Default |
|---------|-----|-------------|---------|
| Output directory | `--output-dir` | `AMPY3_BACKUP_DIR` | `<cwd>/data/backups` |
| `pg_dump` binary | `--pg-dump-bin` | `AMPY3_PG_DUMP_BIN` | `pg_dump` on `PATH` |
| Database connection | — | `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME` / `DATABASE_USERNAME` / `DATABASE_PASSWORD` | `app/settings.py` |

The database password is passed to `pg_dump` via the `PGPASSWORD` environment variable — never on the command line, in the manifest, or in logs.

!!! warning "`pg_dump` major version must be >= the server major"
    `pg_dump` refuses to dump a server newer than itself ("server version mismatch"). The app image ships `postgresql-client-19` from the PostgreSQL apt repository to match the Postgres 19 major pinned in `compose.yaml` — check with `pg_dump --version` against the server version, and if you run a newer server major, point `--pg-dump-bin` / `AMPY3_PG_DUMP_BIN` at a matching binary (run the producer operator-side, or use the database container's own tools). The producer does not care which compatible binary you supply; it fails fast with a clear error when none is found.

A finished set looks like:

```text
20261215T161939-237747Z-ampy3.dump      # pg_dump custom-format dump
20261215T161939-237747Z-manifest.json   # written last — see below
```

The manifest records the dump SHA-256 and byte size, a UTC timestamp, the database name (never credentials), the Alembic version stamp read from the database, the app version, whether the stored master key is wrapped, and the separate-custody items the set depends on (by name only — see below).

**Atomicity:** each file is staged under a temporary name and renamed into place, with the manifest renamed **last**. A set without a manifest is incomplete — do not restore from it. A failed run (non-zero `pg_dump`, missing binary, unreadable version stamp) exits non-zero and leaves no publishable files behind. Re-runs never overwrite earlier sets; same-second runs get a `-N` suffix.

**Consistency:** `pg_dump` takes a single-transaction snapshot (repeatable read), so the dump is internally consistent at one point in time and the app may stay live while it runs — concurrent writes appear whole or not at all. The trade-off is duration: a long dump holds its snapshot open for the whole run (delaying vacuum cleanup of rows deleted mid-dump), and table sizes dominate the cost on large databases. There is no separate file state to skew against the dump: the app writes no local files (all state is in Postgres; Valkey holds only re-derivable broker/cache data).

## What's in / what's out

| Data | In the backup set? | Notes |
|------|-------------------|-------|
| Sync state, match rules, schedules, audit log, sessions, owner token | Yes — in the dump | The database is the source of truth |
| YouTube Music auth (`ytmusic_auth`) | Yes — in the dump | Encrypted at rest; see the pair rule below |
| Encrypted credentials (`plex_token`, `jellyfin_api_key`, target secrets) | Yes — in the dump | Ciphertext only; decryptable only with the master key |
| Stored master key (`secret_key` config row) | Yes — in the dump | Wrapped (`wrapped:v1:`) or legacy plaintext, per below |
| Trusted custom CA certificates (`trusted_cas`) | Yes — in the dump | Canonical PEM rows; the in-memory TLS trust context is derived and rebuilt at startup |
| `AMPY3_SECRET_WRAP_KEY` | **No — separate custody** | Env-only by design; the producer never reads or copies it. Back it up separately from the dump |
| Database credentials for the restored instance | No | Operator connection config (`DATABASE_*` env), set again on the restored instance |
| Valkey broker/cache state | No | Tasks re-enqueue on the next scheduler tick; caches rebuild |
| Source code, match-rule default YAML | No | Versioned in git; defaults re-seed into the DB at startup |

## The wrap-key pair rule

!!! danger "A dump without its wrap key cannot decrypt the credential table"
    Sensitive config values are Fernet-encrypted under the deployment master key (`secret_key`). When `AMPY3_SECRET_WRAP_KEY` is set, the stored master key is wrapped (`wrapped:v1:`) under that env-only key, so a leaked dump alone cannot decrypt anything — but the dump is then **unrestorable on its own**: without the separately custodied wrap key, startup fails closed (the wrapped master key cannot be unwrapped, so encrypted credentials, session signing and CSRF signing are all unavailable). When the wrap key is **not** set, the stored `secret_key` is legacy plaintext, so the dump alone contains the master key and every credential encrypted under it — restorable from the dump alone, but the backup set must then be treated as a secret. The manifest's `master_key_wrapped` boolean tells you which case a given set is in; the producer warns on stderr for the unwrapped case.

## Restore procedure

1. **Verify the set.** Check the dump against its manifest (a set without a manifest is incomplete):

    ```bash
    sha256sum <stamp>-ampy3.dump   # compare with dump.sha256 in <stamp>-manifest.json
    ```

2. **Restore into a fresh database** (destructive to any existing database of the same name in the target instance):

    ```bash
    docker compose exec postgres createdb -U "${DATABASE_USERNAME:-ampy3}" ampy3   # if the DB does not exist yet
    docker compose exec -T postgres pg_restore -U "${DATABASE_USERNAME:-ampy3}" -d ampy3 --no-owner < <stamp>-ampy3.dump
    ```

    (`pg_restore` major must also be >= the dump's server major — for a dump taken per the version rule above, any current `pg_restore` from a matching-or-newer client works.)

3. **Place the wrap key.** If the manifest says `master_key_wrapped: true`, set `AMPY3_SECRET_WRAP_KEY` in the restored instance's environment to the separately custodied value before starting the app. Skip this only when it is `false` (legacy plaintext — and treat the set as a secret).

4. **Check the migration head.** `python migrate.py status` should show the manifest's `alembic_version` (or newer). On startup the app upgrades an older stamp to head automatically ([`init_db()`][app.db.init_db]); a stamp newer than the deployed code expects means you restored onto older code — deploy matching code first.

5. **Boot and verify.** Start the stack, then:

    - `curl http://localhost:8000/health/ready` is green;
    - sign in and confirm Settings shows your credentials as saved (the UI only ever shows `*_set` booleans, never values);
    - confirm sync history / audit entries from before the backup are present;
    - optionally trigger a manual sync and watch it complete.

## Scheduling, encryption, shipping

The producer deliberately stops at writing one finished, timestamped set (dump + manifest) to a directory you choose. Scheduling it, encrypting the set at rest, copying it off the host, and alerting on missing or stale sets are operator tooling concerns that wrap the producer from the outside — the set format (manifest last, hash-verified, never overwritten) is the contract such tooling picks up, and a restore drill like the one above is how you prove the whole chain works. Nothing in the committed code names a scheduler, encryption tool, or destination.

## Valkey

Valkey is configured with **RDB snapshots every 60s + AOF everysec**, so it can lose at most ~1 second of broker state on a crash. It is not part of the backup set: tasks re-enqueue on the next scheduler tick or manual run, and caches rebuild. For most Ampy3 deployments this is fine.

## YouTube Music auth

YouTube Music authentication is stored in the Postgres `config` table (key `ytmusic_auth`) — it is automatically covered by the backup producer. No separate cookie file to protect.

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

`bootstrap` is what runs automatically at API startup via [`init_db()`][app.db.init_db] — see [`app/db.py`][app.db] for the exact behaviour. In a fresh DB it creates the schema from the ORM models and stamps it at head. In an existing DB it runs `upgrade()`. Both `init_db()` and `migrate.py upgrade` take the PostgreSQL session-level migration advisory lock (`MIGRATION_ADVISORY_LOCK_KEY = -0x416D70334C4F434B`, a fixed negative key disjoint from the non-negative per-sync worker lock), so concurrent starters wait instead of racing Alembic and the lock is released on success or failure. Revision history must remain single-headed (`tests/test_migration_heads.py`).

New revisions must also pass the expand/contract migration lint (`scripts/migration_lint.py`, exercised service-free by `tests/test_migration_expand_contract.py` under `pytest`): destructive or write-blocking DDL in `upgrade()` is contract-stage only, and indexes on pre-existing tables must be built with `postgresql_concurrently=True` inside an autocommit block. The `alembic/migration_lint_exemptions.toml` registry is empty after the 0.1.0 baseline collapse (the historical 002–010 revisions were removed); accepted hits in future shipped revisions are recorded there with a stated reason. See the expand/contract migration lint section of the [architecture documentation](../development/architecture.md).

!!! warning "Downgrading after a bad release"
    `migrate.py` has no `downgrade` command, and the web service upgrades the schema to head on every startup — so never run old code against a schema it doesn't understand, and never downgrade while `web` is running (startup would immediately re-upgrade). To roll back:

    1. Stop the app: `docker compose stop web worker`
    2. Downgrade one step (or to the release you are rolling back to) with Alembic in a one-off web container. The web image's entrypoint (`docker/entrypoint.py`) ignores its arguments and starts Uvicorn, so a plain `docker compose run … web python -m alembic …` would boot the server instead of running Alembic — override the entrypoint: `docker compose run --rm --no-deps --entrypoint python web -m alembic -c alembic.ini downgrade -1`. This resolves in-image because the image's `WORKDIR` is `/app` with `alembic/` and `alembic.ini` copied in, `PYTHONPATH=/app` is set, and Docker Compose forwards `DATABASE_USERNAME`/`DATABASE_PASSWORD` (plus the `AMPY3_*` vars) to the web service; Alembic takes its URL from `settings.sync_database_url` at runtime.
    3. Deploy the old code/images (`AMPY3_IMAGE_TAG=<previous-release> docker compose up -d --build` or checkout the previous tag) and start the stack.
    4. Verify `python migrate.py status` shows the expected revision and `/health/ready` is green.

    Prefer restoring a pre-upgrade backup set (matched by its manifest's `alembic_version`) when the bad release may have written data the downgrade migrations don't reverse.

!!! warning "Don't edit `alembic.ini`'s `sqlalchemy.url`"
    The placeholder URL is overridden at runtime from `settings.sync_database_url`. Editing the ini directly is a no-op at best, breakage at worst.

## Restore-from-zero procedure

Total loss (new host, empty disks):

1. `git clone --recurse-submodules https://github.com/JakePeralta7/Ampy3 && cd Ampy3`
2. Restore Postgres from your newest complete set (dump + manifest) — see [Restore procedure](#restore-procedure) (this restores your YouTube Music auth too). If the manifest says the master key is wrapped, set `AMPY3_SECRET_WRAP_KEY` from separate custody first.
3. `docker compose up --build -d`
4. Verify: `curl http://localhost:8000/health/ready`

## Major PostgreSQL upgrades

The Compose stack pins PostgreSQL 19. Existing data volumes from PostgreSQL 18 (and earlier) cannot be used in place: PostgreSQL 18 stores its cluster under `/var/lib/postgresql/18/docker` inside the `/var/lib/postgresql` mount, and the official PG19 entrypoint refuses to start when those guarded old-version data paths are present. This is not a drop-in `pull`/`up` upgrade.

To carry existing data forward:

1. With the old stack running, take a `pg_dumpall` dump using the database container's matching-major tools (this includes roles and all databases), and separately copy or snapshot the entire `postgres_data` volume as a rollback safety net.
2. Stop the old stack. Start a fresh PostgreSQL 19 cluster on a new, empty volume and restore the `pg_dumpall` SQL dump into it with the matching client; then start the app stack against that fresh database and verify `/health/ready` and the persisted data.
3. Alternatively, perform an explicit `pg_upgrade` with matching old/new binaries, or relocate the old data directories out of the guarded `/var/lib/postgresql/*/docker` paths before starting PG19. Never start PG19 against an unmodified PG18 volume.

The regular backup producer above is also usable before a major-version migration; its custom-format dump can be restored into a fresh PG19 cluster with a matching `pg_restore`.

## What to back up

| Data | Where | Backup method |
|------|-------|---------------|
| Sync state, match rules, schedules, audit log, sessions, owner token | Postgres | Backup producer (`python -m app.backup`) above |
| YouTube Music auth | Postgres `Config` table (`ytmusic_auth`) | Covered by the dump |
| Trusted custom CA certificates | Postgres `trusted_cas` table | Covered by the dump; the derived in-memory TLS context is rebuilt from the table on startup |
| Plex SSO owner token | Postgres `Config` table | Covered by the dump — *but rotating your Plex password invalidates it* |
| Wrap key (`AMPY3_SECRET_WRAP_KEY`) | Deployment environment | **Separate custody** — backed up independently of the dump, never inside it |
| Custom node handlers / source adapters | Source code in this repo | Git, not Postgres |
| Custom match-rule canvases | Postgres | Covered by the dump |

## Where to look next

- [Docker](docker.md) — service topology
- [Monitoring](monitoring.md) — verify your backups with the audit log query
- [`migrate.py`](https://github.com/JakePeralta7/Ampy3/blob/main/migrate.py) — migration CLI source
- [`app/backup.py`](https://github.com/JakePeralta7/Ampy3/blob/main/app/backup.py) — backup producer source
