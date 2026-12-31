# Architecture

Ampy3 is a fairly conventional FastAPI + Celery stack, but a few opinionated choices are worth understanding before you start hacking.

## Repo layout

```
app/                       # Python backend (FastAPI + Celery)
  main.py                  # App entrypoint, lifespan, SPA serving
  api/                     # Route handlers + response presenters, registered via register_routers
  services/                # Service layer with lazy singletons
  core/                    # Domain code: clients, sources, targets, matching, nodes, explore
  auth/                    # Plex SSO, optional OIDC sign-in, session middleware
  worker/                  # Celery tasks, SyncPipeline, phases
  match_rules/             # YAML rule schema, parser, loader, defaults
  db.py                    # SQLAlchemy engines (async + sync)
  settings.py              # Pydantic BaseSettings - env-var config
  models.py                # ORM models (SQLAlchemy 2.0)
  schemas/                 # Pydantic request/response schemas
alembic/                   # Database migrations
alembic.ini                # Alembic config (URL overridden at runtime)
web/                       # React SPA (Vite + Tailwind + Biome)
clients/python/            # Published ampy3-client (src/ampy3_client + py.typed)
mcp/ampy3-mcp/             # Published ampy3-mcp (src/ampy3_mcp + py.typed)
docs/                      # MkDocs site
tests/                     # Pytest
tools/ scripts/ docker/    # CI gates/generators, utilities, entrypoints
```

## Dual database engines

`app/db.py` creates **two** SQLAlchemy engines from URLs built in `app/settings.py` (host/port/database hardcoded; credentials from the `DATABASE_USERNAME`/`DATABASE_PASSWORD` env vars, quote-encoded via `URL.create` so reserved characters in passwords cannot corrupt the URL):

| Engine | Driver | Used by | Session factory |
|--------|--------|---------|-----------------|
| `async_engine` | `asyncpg` | FastAPI routes, lifespan, scheduler | `AsyncSessionLocal()` |
| `sync_engine` | `psycopg` (v3) | Celery tasks | `SessionLocal()` |

Mixing the two is the most common bug — an async session inside a Celery task will deadlock; a sync session inside an async route will block the event loop. If you're not sure, ask: *am I in a request handler or a Celery task?*

## ServiceContainer (lazy singletons)

`app/services/__init__.py` provides a small dependency-injection layer. Instead of creating clients at import time, you call factories:

```python
from app.services import get_valkey_client, get_sync_target

valkey = get_valkey_client()  # returns ValkeyService.get_instance()
target = await get_sync_target()  # TargetService — async because construction is
```

Each service subclasses [`ServiceBase`][app.services.base.ServiceBase] and exposes `get_instance()` / `reset()`. `reset()` is used in tests to drop state between cases.

## Shared source clients (`core/clients/`)

The sync sources and the Explore providers hit the **same** upstream platforms (YouTube Music, Deezer). To avoid duplicating network calls, `app/core/clients/` holds one client class per platform:

- `YouTubeMusicClient` — wraps the synchronous `ytmusicapi` SDK behind an async interface. Calls are serialised through one `asyncio.to_thread` under a lock (the SDK is not thread-safe); the lock rebinds to the current running loop because Celery workers use `asyncio.run()` — a fresh event loop per task.
- `DeezerClient` — wraps `httpx` against `api.deezer.com`.
- `MusicSourceClient` — base class with the Valkey cache machinery (`_cached` / `_cache_get` / `_cache_set`).

Both sync sources and Explore providers obtain these via `get_ytmusic_client()` / `get_deezer_client()` (from `app.core.clients` or the service container), so they share the same cache entries. Playlist fetches cache under `SOURCE_PLAYLIST_CACHE_TTL_SECONDS`, Explore under `EXPLORE_CACHE_TTL_SECONDS`. `get_home()` keys are annotated with the current auth-session fingerprint so a re-auth never serves the previous session's personalized feed.

## Lifespan

`app/main.py` defines an async `@asynccontextmanager` lifespan that runs on startup/shutdown:

1. Fails closed on a configured instance (a `secret_key` config row exists) when no usable stored master key (≥32 chars) is available — in any `APP_ENV`; a fresh, unconfigured instance boots only into the setup wizard (every `/api/*` route except the setup POST is denied until setup completes). The legacy `SECRET_KEY` env var is ignored (setup-owned, never auto-imported).
2. Calls `init_db()` — creates schema or runs Alembic upgrades (see [Migrations](#migrations))
3. Purges expired sessions
4. Initialises the Plex client (sections probe)
5. Starts APScheduler

Failure of any individual step is logged but **does not crash the API** — Ampy3 stays up in a degraded state rather than refusing to serve requests.

## SPA serving

When `web/dist/` exists, FastAPI:

- Mounts `/assets` from `web/dist/assets/` (cacheable long-term)
- Falls through to `web/dist/index.html` for every non-`/api/*` path
- Bypasses this for `/api/*` so 404s there go through the JSON handler

This means you can deploy Ampy3 behind a single reverse proxy — no separate static-file server.

## Realtime dashboard bridge

The dashboard WebSocket (`/api/v1/ws/dashboard`) is owner-scoped and sends a
complete protocol v1 snapshot on connect, then ordered `dashboard.delta`
batches and ~30s heartbeats (contract:
[Realtime dashboard WebSocket](../guides/realtime-dashboard.md)). Web-process
mutations broadcast deltas directly to
local sockets through `WebSocketConnectionManager`; each dashboard connection
uses an `OutboundConnection` held until its snapshot is sent so deltas cannot
race ahead of the snapshot and all later sends are serialized by one writer
task.

Because Celery workers run in a separate process/container, worker lifecycle
code publishes only a small internal signal (`v`, `user_id`, `schedule_ids`,
`deleted_ids`) to the Valkey channel `ampy3:dashboard:events` after durable
commits. The API lifespan owns `DashboardSubscriber`, a resilient async
subscriber that validates messages, queries fresh owner-scoped schedule state
through the async engine and broadcasts to that owner's local sockets. Broker
outages fail open (logged, never failing mutations/tasks), and web-process
direct broadcasts do not publish to the channel, avoiding duplicate delivery.
Existing `/api/v1/ws/syncs` and `/api/v1/ws/pipeline/{sync_id}` channels keep
their previous protocol and behavior.

## CORS

CORS is handled by a dynamic middleware (`app/core/cors.py`) that is registered at import time but reads the current `require_auth` and `app_url` settings from the settings object on every request. This avoids the "Cannot add middleware after an application has started" error while still honouring runtime changes to the DB-backed settings.

- When `require_auth=true`: only the configured `app_url` origin (Settings → Server) is allowed (with credentials)
- When `require_auth=false`: `*` is allowed (without credentials)
- Invalid config (`require_auth=true` without `app_url`): deny-all, requests fail closed

The React frontend proxies `/api` to the backend during development (`pnpm run dev` → Vite on `:5173` → `:8000`), so CORS doesn't bite there. In production both run from the same origin.

## Migrations

Alembic is configured in `alembic.ini` — but the `sqlalchemy.url` placeholder is overridden at runtime from `settings.sync_database_url` (the psycopg URL built from `DATABASE_USERNAME`/`DATABASE_PASSWORD`; `alembic/env.py` sets it explicitly). **Do not edit the ini's URL.**

The 0.1.0 first public release collapsed the historical migration chain into the single no-op baseline `001_orm_schema_baseline` (`down_revision = None`); fresh databases are created from the current ORM metadata and stamped at head. Databases stamped at a removed pre-0.1.0 revision (for example `002_sync_run_execution_id` or any of the historical 002–010 revisions) are detected as unknown, logged at ERROR, restamped to `001_orm_schema_baseline`, and upgraded to head with data preserved. Application tables without a version stamp are stamped at the baseline and upgraded instead of being silently stamped at head.

The bootstrap logic in `init_db()`:

1. If the DB has no application tables and no version stamp → `Base.metadata.create_all()` + `alembic stamp head`
2. If application tables exist without a version stamp → `alembic stamp 001_orm_schema_baseline` + `alembic upgrade head`
3. If it **is** Alembic-managed → restamp to `001_orm_schema_baseline` when any stamp names an unknown/deleted revision, then `alembic upgrade head`

Every path that can migrate the schema — `init_db()` (API startup and `python migrate.py bootstrap`) and `python migrate.py upgrade` — serialises its baseline-stamp + upgrade + recovery decision with a PostgreSQL session-level advisory lock on a dedicated connection: `MIGRATION_ADVISORY_LOCK_KEY = -0x416D70334C4F434B` (the ASCII bytes of `Amp3LOCK` as a signed 64-bit integer, negated). The key is negative because the only other advisory lock in Ampy3, the per-sync stat lock in `app/worker/phases.py`, passes `hash(sync_id) & 0x7FFFFFFFFFFFFFFF` and is therefore always non-negative, so the two lock spaces cannot collide. The lock is released in `finally` on success and failure (connection loss also ends the session lock server-side), so concurrent web/worker/`migrate.py` starters wait for the first migrator and then proceed at head. The Celery worker runs the same locked `upgrade_to_head()` at startup only for a configured instance (`app/worker/app.py`); fresh/unreadable states keep the existing safety valve (web owns fresh bootstrap, and the worker entrypoint waits for the configured database before starting Celery in compose).

Revision history must stay linear with a single head; `tests/test_migration_heads.py` asserts `ScriptDirectory.get_heads()` has exactly one entry and verifies the guard fails on a temporary two-head fixture.

### Expand/contract migration lint

`scripts/migration_lint.py` (a thin wrapper over the exact-pinned `quoin-devtools` shared rules) statically checks every revision's `upgrade()` (and local helpers it calls; `downgrade()` is out of scope as an unsafe undo, and raw SQL in `op.execute(...)` is not parsed) and fails on contract-stage or write-blocking DDL while code from the previous release may still be serving:

- `op.drop_column` (MIG001), `op.drop_table` (MIG002) and `op.drop_constraint` (MIG003) are contract-stage only: remove the code path, ship a release, then drop in a later revision.
- `op.alter_column` with `type_`/`type` (MIG004), `new_column_name` (MIG005) or `nullable=False` (MIG007): a retype or in-place rename is add + backfill + switch + drop, and NOT NULL tightening comes after old writers are gone.
- `op.rename_table` (MIG006) is forbidden in place: create the new table, dual-write/backfill, switch, then drop the old table later.
- `op.add_column` with `nullable=False` and no non-null `server_default` (MIG008) breaks old replicas' inserts, which omit the new column.
- `op.create_index` on a table that existed before the revision (MIG009) must pass `postgresql_concurrently=True` inside `with op.get_context().autocommit_block():`, so it does not block writes on a live table. Tables created in the same revision are exempt: the index cannot block writes on pre-existing rows.

```python
def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index("ix_example", "example", ["created"], postgresql_concurrently=True)
```

Alembic `op` aliases (`from alembic import op as aop`, `ops = op`, `import alembic.op as aop`) and batch operations inside `with op.batch_alter_table(...) as b:` are checked the same way. One `alter_column` call can raise several rules at once (rename + retype + NOT NULL); each rule needs its own waiver.

Existence-guarded `drop_column` exemption (MIG001 only, non-batch calls only): a drop is exempt only when a membership test on that very column, against a container that is `get_columns(...)`-derived for the drop's table at the guard, proves the column present (positive branch), absent in the `else` branch, or absent before an early-exit guard. "Derived at the guard" means the container's latest assignment before the test in source order (a reassignment before the guard kills it; an assignment after the guard does not count) is an `inspector.get_columns(...)` result -- directly or under a comprehension/call over it, with the inspector reaching that expression from `sqlalchemy.inspect(...)` -- or a helper call whose every non-None return is derived the same way from the helper's own `get_columns(...)`. Table arguments resolve from literals and string constants/locals (helper parameters from the call site); where both sides resolve, the tables must match. Non-column containers (`get_table_names()`/`get_indexes()` results, the bare inspector object), literal sets, parameters, dead-code inspector calls in a helper returning something else, and wrong-table guards never qualify. This remains a lint feature for future existence-guarded revisions (so a guard that reconciles databases created from ORM metadata stays idempotent). The guard never exempts `create_index`: creation still blocks writes when it runs, so MIG009 still applies to guarded indexes.

Already-shipped revisions cannot be edited, so their accepted hits are recorded in `alembic/migration_lint_exemptions.toml` -- one `[[exemptions]]` entry per file and rule (`file`, `rule`, `reason`), suppressing every violation of that rule in that file. Malformed TOML, unknown keys or rule ids, blank or non-specific reasons, duplicate entries and stale entries matching no violation all fail. The registry is **empty** after the 0.1.0 baseline collapse (the historical 002–010 revisions were removed, leaving only the no-op `001_orm_schema_baseline`). Do not add entries for new revisions as a substitute for the patterns above; a genuinely intentional contract-stage operation in a new revision instead carries a line-scoped waiver with the exact form `# migration-lint: waive MIG001 -- <reason>` on the statement's line or directly above it (no blank line between). Unknown rule ids, malformed syntax, blank or non-specific reasons and stale waivers all fail, and invalid waivers never suppress a violation.

Run the lint standalone with `uv run --frozen --extra dev python scripts/migration_lint.py`; `tests/test_migration_expand_contract.py` runs the same check service-free under `pytest`, so the gate applies locally and in CI. The default versions directory is anchored at the repository root; `--repo-root PATH` selects another checkout (relative `--exemptions` and versions paths resolve against it, while without `--repo-root` explicit relative paths resolve against the process cwd and keep their relative output form). Missing or invalid versions/registry paths fail closed. Note the limits of the static check: raw SQL in `op.execute(...)` and `op.create_unique_constraint(...)` are not parsed, so review those manually in new revisions.

In a development environment you usually want `python migrate.py bootstrap` (creates + stamps) or `python migrate.py upgrade` (applies pending).

## AsyncCelery

The Celery worker uses `app.worker.tasks` with the **sync** SQLAlchemy session inside. Async is bridged via `app.worker.session.run_async` for cases where an underlying library (e.g. `ytmusicapi`) requires it.

## Match-rule DSL

Match rules are a tiny DAG stored in the `MatchRule` table. The DAG is a dict-of-nodes + list-of-edges, executed by [`NodeGraphExecutor`][app.core.services.matcher.NodeGraphExecutor] in topological order. See [Metadata matching → Match-rule YAML](../guides/metadata-matching.md#match-rule-yaml) for the schema.

## Where to look next

- [Sync pipeline](../guides/sync-pipeline.md)
- [Sources and targets](../guides/sources-and-targets.md)
- [Reference → Services](../reference/services.md) — lazy singletons in detail
- [Implementation notes and gotchas](implementation-notes.md) — settings/secrets, worker, CSRF and tooling details