# Monitoring

Ampy3 surfaces state in three places: structured logs, the audit log table, and the Celery broker. Knowing where to look is half the battle.

## Service health

```bash
docker compose ps
# Look for "healthy" — postgres, valkey, web
```

```bash
curl -s http://localhost:8000/health | jq
# {"status":"ok", ...}
```

The worker has an entrypoint-aware Docker healthcheck (`celery inspect ping` once Celery has started; see [Docker](docker.md#healthchecks)). Verify it's actually consuming with:

```bash
docker compose exec worker celery -A app.worker.app inspect ping
# -> pong
```

## Prometheus metrics (/metrics)

The web service serves a [Prometheus](https://prometheus.io/) scrape endpoint at `GET /metrics` (job-scrape shape: a Prometheus `scrape_configs` entry pointing at `http://<web-host>:8000/metrics` with job name `ampy3` works as-is). **No Prometheus or Alertmanager is shipped by this repo** (fleet ruling DP9): the endpoint is collector-ready/scrape-only, and any collector you point at it is yours to run.

!!! warning "Unauthenticated by design -- restrict at the proxy"
    `/metrics` requires no session, including when `require_auth=true` (authentication enabled) and before setup completes (the auth gate only applies to `/api/*`). That is deliberate fleet precedent so scrapes need no credentials, but the response discloses process and usage metadata. Restrict it with your reverse proxy (allowlist the collector's source/address on this path only) or a network ACL, and never expose it beyond your scrape network. The default compose bind is loopback (`APP_BIND=127.0.0.1`), which already keeps it off the LAN unless you widen the bind.

Series served on one registry:

| Series | Labels | Meaning |
|--------|--------|---------|
| `ampy3_http_requests_total` | `method`, `endpoint`, `status` | HTTP requests completed, counted (RED rate/errors) |
| `ampy3_http_request_duration_seconds` | `method`, `endpoint` | HTTP latency histogram — time to first byte (response start), buckets 1ms–5s |
| `process_*`, `python_*` | (collector-owned) | Process/platform/GC collectors for the **web process** |
| `ampy3_sync_runs` | `status` (`pending`/`running` only) | Domain gauge: sync runs claimed but not terminal |

Cardinality discipline: `endpoint` is always the matched **route template** (e.g. `/api/v1/syncs/{sync_id}`), never a raw path, id, or query string; unmatched, and requests rejected before routing collapse to the bounded `unmatched` fallback (or the SPA catch-all template where built). `/metrics` scrapes and `/assets/` static files are not counted. WebSocket connections are not recorded (long-lived; `websocket` scopes pass through). Recording is fail-open: a metrics error never breaks a request.

Process disposition: only the **web** service serves `/metrics` (single uvicorn process; the collectors describe that process). The Celery **worker** has no HTTP listener, so worker-process metrics are not exposed — exposing them would need a multiprocess/push redesign, deliberately out of scope. The `ampy3_sync_runs` gauge is not worker-local: the web process refreshes it lazily on each scrape with one grouped `COUNT` over `sync_runs` (bounded to 2s; on database failure the scrape still returns 200 with the last known values).

Symptom alert rules and runbooks for an operator-provided Prometheus over these series live in [Alerting and runbooks](alerting.md); this repo ships no Prometheus/Alertmanager (DP9).

## Logs

```bash
docker compose logs -f --tail=200 web      # API + scheduler
docker compose logs -f --tail=200 worker   # Celery worker
docker compose logs -f --tail=200 postgres # DB
docker compose logs -f --tail=200 valkey   # broker
```

Useful log lines to grep for:

| Pattern | Meaning |
|---------|---------|
| `Registered source` / `Registered target` / `Registered node` | Startup side-effects — if you don't see them for something you expected, an import is missing. |
| `SyncPipeline` / `PhaseResult` | Per-track sync progress |
| `MatchEngine` / `MatchPhase` | Match-rule execution activity |
| `Failed to write audit log` | DB-side problem during an event — check disk + Postgres health. |
| `Owner registered` / `Login rejected` / `Plex target configured` | Auth flow milestones |

Set **Log Level** to `debug` for noisier (more diagnostic) API/worker output and **Log Format** to `console` for human-readable logging on a single node on **Settings → Infrastructure** (both are UI-owned, stored in PostgreSQL, and applied after the API and Celery worker restart).

### Log format

Both services log one JSON object per line (unless Log Format is `console`), so they're safe to feed straight into a log aggregator. Every line carries the worker/request context:

```json
{"timestamp": "2026-09-10T12:00:00.000Z", "level": "INFO", "logger": "app.worker.tasks",
 "service": "ampy3", "version": "0.1.0",
 "message": "Target sync completed: sync_id=17 target=Plex matched=82 failed=3 (12.41s)",
 "task_id": "b2f4…", "task_name": "app.worker.tasks.sync_target_task",
 "sync_id": "17", "target_id": "Plex", "exc_info": null}
```

- `timestamp` (RFC 3339, UTC), `level`, `logger`, `service`, `version`, `message`, `exc_info` — the shared fleet vocabulary (traceback text is embedded in `exc_info` when present; it is `null` otherwise). API lines additionally carry `request_id` while a request is being handled. Credential-shaped values (tokens, passwords, Authorization headers, DSN userinfo) are redacted at emission; the one exception is the per-boot setup token printed at unconfigured startup, which the operator retrieves from exactly this log.
- `task_id` / `task_name` — the Celery task that produced the line.
- `sync_id` / `target_id` — the sync execution and target platform, set while a sync task runs.
- Exception handlers log with tracebacks at `WARNING` (retries, expected errors) or `ERROR` (permanent failure).

Use `jq` to filter structured fields, e.g. `docker compose logs -f worker | jq 'select(.level=="ERROR")'`.

## Audit log

Every meaningful action is recorded via [`log_event`][app.services.audit.log_event] (async) or [`log_event_sync`][app.services.audit.log_event_sync] (sync, used inside Celery tasks).

| `event_type` | Triggered by |
|--------------|--------------|
| `owner_registered` | First Plex SSO or OIDC login |
| `login`, `logout`, `login_rejected` | Plex SSO and OIDC sign-in events |
| `plex_target_configured` | Plex setup wizard completion |
| `sync.started` | Worker begins `sync_playlists_task` |
| `sync.completed` | Worker finishes successfully |
| `sync.failed` | Worker raises |
| `sync.manually_triggered` | User clicks **Run now** in the UI |
| `sync.bulk_triggered` | Bulk "sync now" from the Schedules page |
| `track.matched` | Per-track match inside the legacy matcher |
| `settings.updated` | PUT `/api/v1/settings/` |
| `schedule.created` / `schedule.updated` / `schedule.deleted` | Schedule CRUD |
| `schedule.bulk_updated` / `schedule.bulk_deleted` | Bulk schedule operations |
| `scheduler.reloaded` | `POST /api/v1/schedules/scheduler/reload` |
| `match_rule.created` / `match_rule.cloned` / `match_rule.reordered` / `match_rule.updated` / `match_rule.deleted` | Match rule CRUD |

View via the **Audit log** page in the UI, or query the table directly:

```bash
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c \
  "SELECT event_type, summary, created_at FROM audit_log ORDER BY created_at DESC LIMIT 20;"
```

The audit log is append-only from the application's point of view; a bounded daily retention sweep prunes it (and old sync-run history) — see [Retention](#retention) below.

## Scheduler

[`SchedulerService`][app.services.scheduler.SchedulerService] is an APScheduler instance that runs *in the API process*. It reads scheduled syncs from the DB and enqueues Celery tasks when their interval fires.

- Schedule intervals are defined in [`app/constants.py`](https://github.com/JakePeralta7/Ampy3/blob/main/app/constants.py) (`INTERVAL_DELTAS`): `every_6h`, `every_12h`, `every_24h`, `daily`, `weekly`. A scheduled sync with no interval ("manual") never fires automatically.
- A scheduled sync missing its trigger is skipped, not queued late.
- Restarting the API re-loads schedules from the DB on startup — no manual resync needed.

Inspect:

```bash
docker compose logs web | grep -i scheduler
docker compose logs web | grep -i 'apscheduler'
```

## Celery broker

Valkey doubles as the Celery broker. Inspect queue depth:

```bash
docker compose exec valkey redis-cli LLEN celery
docker compose exec valkey redis-cli KEYS '*' | head
```

Inspect active workers and tasks:

```bash
docker compose exec worker celery -A app.worker.app inspect active
docker compose exec worker celery -A app.worker.app inspect scheduled
docker compose exec worker celery -A app.worker.app inspect reserved
```

Cancel a stuck task:

```bash
docker compose exec worker celery -A app.worker.app control revoke <task_id> --terminate
```

## Valkey cache

Upstream platform data is cached inside the shared clients in `app.core.clients` (used by both syncs and Explore): playlist fetches for `SOURCE_PLAYLIST_CACHE_TTL_SECONDS` (default 300s) and Explore content for `EXPLORE_CACHE_TTL_SECONDS` (default 900s). Keys look like `youtube_music:get_playlist:PL…:session:…:limit:None`, `youtube_music:get_home:session:…`, `deezer:get_moods`.

Missing Artists caches sanitized Lidarr lookup results for 1800s and the existing Lidarr artist MusicBrainz ID set for 300s under `ampy3:lidarr:listing:v1:{lookup,existing}:<connection_id>:<revision>:…`; a successful artist-add worker run invalidates the artist-ID key, and **Refresh** bypasses cached reads. Clear a namespace if you need a fresh lookup outside the UI:

```bash
docker compose exec valkey redis-cli --scan --pattern 'ampy3:lidarr:listing:v1:*'
docker compose exec valkey redis-cli DEL <key>
```

Clear upstream source caches if you've changed a playlist on the source and want a fresh fetch *now*:

```bash
docker compose exec valkey redis-cli FLUSHDB
```

!!! warning "FLUSHDB clears the Celery broker too"
    Both the broker and the cache share the same Valkey instance. Prefer per-key deletion (`DEL <key>`) over `FLUSHDB` in production.

## Postgres

```bash
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c "\dt"      # list tables
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c "\di"      # list indexes
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c "SELECT version();"
```

Largest tables (often candidates for archival):

```sql
SELECT relname, pg_size_pretty(pg_total_relation_size(relid))
FROM pg_catalog.pg_statio_user_tables
ORDER BY pg_total_relation_size(relid) DESC
LIMIT 10;
```

## Database connection budget

Postgres is provisioned with `max_connections=200` (`POSTGRES_INITDB_ARGS` in `compose.yaml`). Each process owns explicit SQLAlchemy pools sized in `app/db.py` / `app/services/scheduler.py`:

| Process | Pool | Max connections |
|---------|------|-----------------|
| web — API async engine | 20 + 10 overflow | 30 |
| web — APScheduler datastore engine (same process) | 2 + 3 overflow | 5 |
| web — sync `SessionLocal` pool (same process; fingerprint derivation in `config_fingerprint.py` and other sync reads) | 20 + 10 overflow | 30 |
| worker — sync engine, per Celery process | 20 + 10 overflow | 30 |

Default compose topology (one web + one worker at concurrency 1) worst case: **35 + 30 (web sync) + 30 = 95 of 200**, leaving headroom for migrations and `psql`. Every additional worker replica — or each prefork child added via the UI-owned **Worker Concurrency** setting (`celery_worker_concurrency`, Settings → Infrastructure) — adds up to 30 more, so keep `35 + 30 (web sync) + 30 × (worker processes)` comfortably below `max_connections` (minus ~20 reserved for admin/migration work); raise `POSTGRES_INITDB_ARGS` if you scale workers past that.

All pools set `pool_timeout` (UI-owned `db_pool_timeout_seconds`, default 30s, Settings → Infrastructure): borrowers fail fast instead of queueing unboundedly when Postgres is saturated. Connections also carry a server-side `statement_timeout` (UI-owned `db_statement_timeout_ms`, default 60s; `0` disables) so one runaway query cannot pin a connection forever. Both are persisted in the config table and take effect when the API and Celery worker restart (startup rebuilds the engines with the stored values); legacy `DB_POOL_TIMEOUT_SECONDS`/`DB_STATEMENT_TIMEOUT_MS` env vars are imported once only when no stored row exists and ignored afterwards.

## Retention

`sync_runs` history (with track snapshots) and `audit_log` grow monotonically. The sweep is enabled by default and runs daily:

- **On by default**: the sweep runs unless **History retention enabled** is turned off on **Settings → Infrastructure** (`history_retention_enabled`, default `true`). These four retention settings are UI-owned and stored in PostgreSQL: ages/batch size default to `365` sync-run days, `365` audit-log days, and `500` rows per batch. The web-process APScheduler enqueues `prune_history_task` daily — there is no Celery beat process in the default topology — and a worker runs the sweep. Saves apply immediately in the API/scheduler process; **restart the Celery worker** for worker sweeps to use the new values (the UI shows a restart notice listing the affected settings). Legacy `HISTORY_RETENTION_ENABLED`/`*_RETENTION_DAYS`/`RETENTION_BATCH_SIZE` environment variables are imported once at startup only when no stored value exists and are ignored afterwards; Compose no longer forwards them.
- It runs automatically every day via the Celery maintenance task `prune_history_task`; you can also dispatch it manually (e.g. `celery -A app.worker.app call prune_history_task`) or call `run_retention_sweep()` from `app.services.retention` in a worker shell.
- Safety rails: only terminal (`completed`/`failed`/…) runs are deleted — never `running`/`pending`; the newest run per `(sync, target)` is always kept even when older than the cutoff; deletes run in committed batches of `retention_batch_size` with child rows removed by the `ON DELETE CASCADE` foreign keys. Each batch commits separately, so a large first-run backlog is deleted batch-by-batch rather than in one long transaction; if the task time limit interrupts the loop, already-committed batches stay deleted and the next daily run continues with the remainder.

Deleted history is gone for good (the diff/history endpoints will no longer see those runs) — back up first if you need it, see [Backup & restore](backup-restore.md).

There is deliberately no Prometheus alert for the sweep itself — no metric is exported for its outcome, only log lines — so a missing sweep is a manual check, not an alert; see the prune gap and its manual check in [Alerting and runbooks](alerting.md#known-signal-gaps).

## Security headers

Every response carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, HSTS (HTTPS/production), and a `Content-Security-Policy-Report-Only` header (`default-src 'self'`; `object-src 'none'`; `img-src 'self' data:`; …).

The CSP is **Report-Only, not enforced**: it ships the intended policy so violations can be observed before anything is blocked. There is currently **no report collector** configured (no `report-uri`/`report-to`), so violations surface only in the browser console — check there after upgrades. Enforcement is a pending one-flag follow-up (rename the header in `app/core/http_middleware.py`) once Report-Only violations have been reviewed; it is deliberately not flipped yet.

## Healthchecks from the API

The web container exposes `/health` (basic liveness) and the standard FastAPI `/docs` (Swagger UI) at `http://localhost:8000/docs`. Use `/docs` to poke at any route by hand without going through the React UI.

## Where to look next

- [Docker](docker.md) — service topology and ops commands
- [Backup & restore](backup-restore.md) — protect the data you just learned how to query
- [`app.services`][app.services] — lazy singletons used by both API and worker