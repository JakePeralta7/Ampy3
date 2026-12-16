# Alerting and runbooks

## What this repo ships (and what it does not)

Ampy3 ships **no Prometheus/Alertmanager deployment and no monitoring
profile** (fleet ruling DP9). This page is a docs-only set of
Prometheus-style alert rules and runbooks for an operator-provided
Prometheus/Alertmanager, if one exists. Copy the rules below into your
own monitoring; nothing here adds instrumentation, exporters, or code
to Ampy3, and no rule depends on new Ampy3 instrumentation (the
readiness rule uses an existing endpoint via an optional operator
prober, described below). The series semantics are the ones the
existing `/metrics` endpoint already serves — see
[Monitoring](monitoring.md#prometheus-metrics-metrics).

## Scrape shape

Point your scraper at the existing unauthenticated metrics endpoint:

```yaml
scrape_configs:
  - job_name: "ampy3"
    metrics_path: "/metrics"
    static_configs:
      - targets: ["<web-host>:8000"]  # replace with your deployment's address
```

`/metrics` and `/readyz` are unauthenticated and reveal process and
usage metadata; restrict them at your proxy or firewall so only your
scraper can reach them (see [Monitoring](monitoring.md)). The default
Compose bind is loopback (`APP_BIND=127.0.0.1`), so a scraper on another
host needs a reachable bind or proxy path in your deployment — adjust
that in your own deployment config, not here.

Optionally, for the readiness rule below, add an HTTP prober (for
example a blackbox exporter module) that requests `GET /readyz` and
exposes `probe_success`. Ampy3 exposes no native readiness series on
`/metrics`; the prober job name used by the rule is `ampy3-readyz`,
path `/readyz`. Without a prober, skip that one rule — a database
outage is then only visible indirectly (see
[Known signal gaps](#known-signal-gaps)).

## Alert rules

Starting thresholds, tuned to Ampy3's defaults. Adjust `for:`
durations if your tolerances differ (for example a non-default Celery
task time limit, which changes what "running too long" means below);
the signals themselves are fixed by the code.

```yaml
groups:
  - name: ampy3
    interval: 30s
    rules:
      # Several consecutive missed scrapes (rule interval 30s over a typical
      # 15-60s scrape interval), not one transient failure.
      - alert: Ampy3ScrapeDown
        expr: up{job="ampy3"} == 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "Ampy3 is not scrapeable"
          description: "Prometheus cannot scrape job ampy3 (/metrics) for over 2m. The web process may be down, or the scrape path may be unreachable."
          runbook: "docs/operations/alerting.md#runbook-ampy3scrapedown"

      # Only fires with an operator HTTP prober on /readyz (see above); there
      # is no native readiness series. 2m matches the scrape rule: a few
      # consecutive failed probes, not one.
      - alert: Ampy3ReadinessUnavailable
        expr: probe_success{job="ampy3-readyz"} == 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "Ampy3 reports not ready"
          description: "/readyz is returning not_ready: the database leg is unavailable or not configured. See checks.database in the /readyz body."
          runbook: "docs/operations/alerting.md#runbook-ampy3readinessunavailable"

      # 5xx burn from the RED counter. The status label is the numeric
      # HTTP status as a string, so "5.." is 500-599; /metrics scrapes and
      # /assets/ static files are not counted, so instrumentation cannot
      # feed its own denominator. The volume guard (>= 10 requests in the
      # window) keeps a near-idle deployment from firing on one failed
      # request out of one. Tune both numbers to your traffic.
      - alert: Ampy3Http5xxBurn
        expr: sum(rate(ampy3_http_requests_total{status=~"5.."}[5m])) / sum(rate(ampy3_http_requests_total[5m])) > 0.05 and sum(increase(ampy3_http_requests_total[5m])) >= 10
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Ampy3 HTTP 5xx rate above 5%"
          description: "Over 5% of Ampy3 HTTP requests have returned 5xx for over 5m (at least 10 requests in the window). Group the counter by endpoint to find the failing route."
          runbook: "docs/operations/alerting.md#runbook-ampy3http5xxburn"

      # Work is queued but nothing is running. With worker concurrency
      # >= 1, a pending run is claimed promptly when no run is running, so
      # 15m of pending-with-idle means the queue is not being consumed
      # (worker down or not yet consuming, broker trouble). Pending
      # behind a running run is normal and is covered by the next rule,
      # not this one; 15m also absorbs restarts and deploys. The
      # on()/sum() form is required: default `and` matching compares all
      # labels, so pending-vs-running status labels would never match.
      # sum() collapses running to one unlabeled sample, which the
      # pre-seeded gauge always yields (0 when nothing is running).
      - alert: Ampy3PendingSyncsStuck
        expr: ampy3_sync_runs{status="pending"} > 0 and on() (sum(ampy3_sync_runs{status="running"}) == 0)
        for: 15m
        labels:
          severity: warning
        annotations:
          summary: "Sync runs pending but none running"
          description: "Sync runs have been pending with nothing running for over 15m. The Celery worker is probably not consuming the queue."
          runbook: "docs/operations/alerting.md#runbook-ampy3pendingsyncsstuck"

      # Growth companion: the pending count itself is rising (gauge delta
      # over 30m), so intake is outpacing consumption, not just draining
      # slowly. The gauge is a level (a count per scrape refresh), not an
      # age series; delta() is the honest derivative available.
      - alert: Ampy3PendingSyncsGrowing
        expr: ampy3_sync_runs{status="pending"} > 0 and delta(ampy3_sync_runs{status="pending"}[30m]) > 0
        for: 10m
        labels:
          severity: warning
        annotations:
          summary: "Pending sync runs still growing"
          description: "The pending sync-run count is higher than 30m ago and still rising. Scheduled or manual triggers are arriving faster than the worker drains them."
          runbook: "docs/operations/alerting.md#runbook-ampy3pendingsyncsgrowing"

      # Running-age proxy. A legit run is bounded by the Celery hard task
      # time limit (3600s; soft limit 3480s), and the orphan-recovery
      # sweep cuts off running rows older than that limit plus a 300s
      # grace (3900s = 65m of created_at age). 70m of continuous
      # presence exceeds both. The gauge carries no run id or age, so
      # continuous presence can also be successive legitimate runs; the
      # runbook separates the two with the oldest running row.
      - alert: Ampy3RunningSyncsPresent
        expr: ampy3_sync_runs{status="running"} > 0
        for: 70m
        labels:
          severity: warning
        annotations:
          summary: "Sync runs have been continuously running for over 70m"
          description: "At least one sync run has been in running state continuously for over 70m, past the Celery hard time limit plus recovery grace. It may be an orphaned row or back-to-back legitimate runs; check the oldest running row."
          runbook: "docs/operations/alerting.md#runbook-ampy3runningsyncspresent"
```

The `runbook:` annotations are repo-relative paths; rewrite them to
wherever you publish these docs internally if your Alertmanager needs
absolute URLs.

There is deliberately no "pending > 0 alone" rule: pending behind a
running run is normal (default worker concurrency is 1, and a run can
legitimately occupy the worker for up to the ~1h hard time limit), so
presence alone would false-fire on every long sync. The two pending
rules above split the symptom into its two actionable shapes instead:
queued-but-idle, and growing.

There is also deliberately no retention-prune rule and no latency rule;
both are recorded as signal gaps (with manual checks) under
[Known signal gaps](#known-signal-gaps) rather than papered over with
invented series.

## Shared checks

Defined once; the runbooks just refer to these.

```bash
# Base URL of your deployment, no trailing slash. In PowerShell, set
# $env:AMPY3_URL instead.
export AMPY3_URL="http://<web-host>:8000"

curl -fsS "$AMPY3_URL/health"; echo
curl -sS "$AMPY3_URL/readyz"; echo   # 200 {"status":"ready","checks":{"database":"ok"}} or 503 {"status":"not_ready","checks":{"database":"unavailable"|"not_configured"}}
curl -fsS "$AMPY3_URL/metrics" | grep -E '^ampy3_(http_requests_total|sync_runs)'
docker compose ps
docker compose exec worker celery -A app.worker.app inspect ping
docker compose logs worker --tail 100
```

Active sync-run rows, oldest first (the database view behind the
`ampy3_sync_runs` gauge). `created_at` is when the run row was
created — the same column the orphan-recovery sweep cuts off on — so
for a running row it overstates how long the run has been executing,
but it is the age signal the codebase itself uses:

```bash
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c \
  "SELECT status, count(*), min(created_at) AS oldest_created_at FROM sync_runs WHERE status IN ('pending', 'running') GROUP BY status;"
docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c \
  "SELECT id, sync_id, target_id, status, created_at FROM sync_runs WHERE status IN ('pending', 'running') ORDER BY created_at LIMIT 20;"
```

## Runbook: Ampy3ScrapeDown

**Symptom.** `up{job="ampy3"} == 0` for over 2m: the web process is
down, stuck, or unreachable from the scraper. Note this rule can only
fire if the job is actually configured and was reachable before; a
never-configured job is invisible to it.

**Check.** From the scraper's host (not just anywhere):

```bash
curl -fsS "$AMPY3_URL/metrics" | head -5
curl -fsS "$AMPY3_URL/health"; echo
docker compose ps
docker compose logs web --tail 50
```

**Likely causes.** Web container stopped or crash-looping (a failed
migration at startup exits the process); published port bound to
loopback while the scraper is on another host; proxy/firewall change
in front of `/metrics`. A `/metrics` 500 alone is unlikely: the endpoint
serves last-known gauge values when the database refresh fails, and
only a failure rendering the registry itself can 500 there.

**Action.** Fix the reachability or restart the service
(`docker compose restart web` as a last resort after reading the
logs). If the container is crash-looping, read the last log lines
before restarting again — a loop usually means a deployment problem
(volume, database reachability, image), not runtime config content.

**Restore / escalate.** Restored when `up{job="ampy3"}` is 1 again
and `/health` and `/readyz` answer. Escalate outside Ampy3 when
the failure is the host, volume, or network path the scraper uses.

## Runbook: Ampy3ReadinessUnavailable

**Symptom.** `/readyz` returns `503 not_ready` for over 2m, as seen
by the operator prober. The body's `checks.database` value names the
leg: `unavailable` (the bounded 2s database probe timed out or
errored) or `not_configured` (no async database engine was
constructed). `/health` is liveness only and stays `ok` throughout —
it is deliberately not the readiness signal. If
[Ampy3ScrapeDown](#runbook-ampy3scrapedown) fires at the same time,
the process or scrape path is down and this rule is the same outage
from the prober's side. A database outage does **not** take
`/metrics` down (it serves last-known gauge values), so without a
prober this leg has no native Prometheus signal.

**Check.**

```bash
curl -sS "$AMPY3_URL/readyz"; echo
curl -fsS "$AMPY3_URL/health"; echo
docker compose ps
docker compose logs web --tail 50
docker compose logs postgres --tail 50
```

First confirm the prober itself is honest: probe `/readyz` by hand
from the prober's host. If the hand probe returns 200, the prober's
path (DNS, port, proxy) is the problem, not Ampy3. Note that a prober
hitting the web service directly also lands in the RED counter as
`endpoint="/readyz"` 5xx while the database is down, so
[Ampy3Http5xxBurn](#runbook-ampy3http5xxburn) may fire for the same
outage; treat the readiness alert as primary.

**Likely causes.** Postgres down, saturated, or unreachable from the
web process (`unavailable`); database connection environment missing
so no engine was built (`not_configured`); pool exhaustion under load
making the 2s probe time out; disk full on the database volume.

**Action.** Fix whichever leg `checks.database` names. For
`unavailable`, check Postgres health and free space first, then the
web logs for the readiness-probe error lines. Do not restart-loop the
web service at a database outage — restarting web cannot fix Postgres.

**Restore / escalate.** Restored when `/readyz` returns 200 with
`checks.database` = "ok". Escalate to the database/host owner when
Postgres is reachable by hand but the probe still fails, or when the
database volume itself is unhealthy.

## Runbook: Ampy3Http5xxBurn

**Symptom.** More than 5% of counted HTTP requests returned 5xx over
the trailing 5m window, sustained for 5m (with at least 10 requests in
the window). The counter `ampy3_http_requests_total` is labelled by
route template, method, and numeric status string; `/metrics`
scrapes and `/assets/` static files are excluded, WebSocket scopes
are not recorded, and an unhandled downstream exception is recorded
as a 500. 401/403/413 rejections are counted too, but as 4xx they do
not feed this rule.

**Check.**

```bash
curl -fsS "$AMPY3_URL/metrics" | grep -E '^ampy3_http_requests_total'
docker compose logs web --tail 100
```

In Prometheus, break the ratio down before acting:
`sum by (endpoint) (rate(ampy3_http_requests_total{status=~"5.."}[5m]))`
against the same grouping without the status filter shows which route
template is failing. A single-route failure and an everything-500
failure are different incidents (route bug or downstream dependency
versus database/process trouble).

**Likely causes.** Database errors surfacing as 500s; a source or
target platform failure propagated as a 5xx by the route handler; a
bad deploy (migration or code) breaking one endpoint; downstream
exceptions before response start, which are recorded as 500 and
re-raised.

**Action.** Fix the named leg: the route's recent deploy, the database
(see [Ampy3ReadinessUnavailable](#runbook-ampy3readinessunavailable)),
or the unreachable source/target shown in the web logs. If the burn
started exactly at a deploy and no external cause is visible, roll
that deploy back rather than debugging forward under fire.

**Restore / escalate.** Restored when the 5xx ratio falls back under
the threshold for a full window and the failing endpoint answers by
hand. Escalate to the failing downstream platform's owner when Ampy3
logs show its calls being rejected while Ampy3 itself is healthy.

## Runbook: Ampy3PendingSyncsStuck

**Symptom.** `ampy3_sync_runs{status="pending"} > 0` while
`ampy3_sync_runs{status="running"} == 0` for over 15m: runs are
queued in the database but nothing is executing. (Both series are
always present — the gauge is pre-seeded at 0 for each status — so
`== 0` is a real sample, not absence.)

**Check.**

```bash
curl -fsS "$AMPY3_URL/metrics" | grep -E '^ampy3_sync_runs'
docker compose ps
docker compose exec worker celery -A app.worker.app inspect ping
docker compose exec worker celery -A app.worker.app inspect active
docker compose exec valkey redis-cli LLEN celery
docker compose logs worker --tail 100
```

Plus the oldest-active-runs database check in
[Shared checks](#shared-checks). If `inspect ping` does not answer
`pong`, the worker is not consuming, whatever the queue depth says.

**Likely causes.** Worker container down or crash-looping; worker
alive but not yet consuming (on a fresh install the worker entrypoint
waits for setup to complete before starting Celery — that wait can be
indefinite until the instance is configured); valkey/broker down so
tasks cannot be delivered; a task reserved by a worker that died,
which only becomes visible to other workers after the broker
visibility timeout (4h in the default Celery config) — in that case
the queue looks stuck until the timeout expires and a live worker
consumes the redelivered message.

**Action.** Restart the worker service after reading its logs
(`docker compose restart worker`); on a fresh install, finish setup
so the entrypoint releases the worker. If tasks were reserved by a
dead worker, they only reappear after the visibility timeout — make
sure a live worker is consuming so it picks them up then; do not edit
`sync_runs` rows by hand to force them forward.

**Restore / escalate.** Restored when a pending run flips to running
(running gauge > 0, then drains) or the pending count reaches 0.
Escalate to the broker/host owner when valkey is down or the worker
host itself is unhealthy.

## Runbook: Ampy3PendingSyncsGrowing

**Symptom.** The pending count is rising (`delta()` over 30m > 0)
and pending runs are present, sustained for 10m: intake (scheduler
firings and manual/bulk triggers) is outpacing consumption. Unlike
[Ampy3PendingSyncsStuck](#runbook-ampy3pendingsyncsstuck), work may be
running here — just not fast enough for the queue behind it.

**Check.**

```bash
curl -fsS "$AMPY3_URL/metrics" | grep -E '^ampy3_sync_runs'
docker compose exec worker celery -A app.worker.app inspect active
docker compose exec worker celery -A app.worker.app inspect scheduled
docker compose logs worker --tail 100
```

Plus the oldest-active-runs database check in
[Shared checks](#shared-checks). Compare the pending count over time:
rising while a run is active is a throughput problem; rising with
nothing active is
[Ampy3PendingSyncsStuck](#runbook-ampy3pendingsyncsstuck) instead. The
**Audit log** page (`sync.manually_triggered` /
`sync.bulk_triggered` events) shows whether a human bulk-triggered
the backlog.

**Likely causes.** Default worker concurrency is 1, so one long sync
(up to the ~1h hard time limit) blocks every run behind it; a burst of
manual or bulk triggers; a wedged running run (see
[Ampy3RunningSyncsPresent](#runbook-ampy3runningsyncspresent)) holding
the single slot; downstream source/target slowness stretching each run.

**Action.** If a run is actively progressing, let it drain — pending
work behind a healthy run is not lost. If the backlog is unwanted,
deactivate the triggering schedules in the UI rather than deleting
rows. Raise worker concurrency or replicas only within the database
connection budget in [Monitoring](monitoring.md) (each worker process
adds its own pool against `max_connections=200`).

**Restore / escalate.** Restored when the pending trend flattens and
falls back to 0 as runs complete. Escalate when pending keeps growing
while the worker is demonstrably idle (that is the stuck rule's
incident) or when runs stay wedged on a downstream platform.

## Runbook: Ampy3RunningSyncsPresent

**Symptom.** `ampy3_sync_runs{status="running"} > 0` continuously
for over 70m. The 70m is grounded, not decorative: Celery's hard task
time limit is 3600s (soft limit 3480s), and the orphan-recovery sweep
treats running rows older than 3600s + 300s grace of `created_at` age
(65m) as orphans — so 70m of presence exceeds every legitimate bound
the code sets. Honest caveat: the gauge has no run id and no age
label, so continuous presence can also be successive legitimate runs
back-to-back. The check below separates the two.

**Check.**

```bash
curl -fsS "$AMPY3_URL/metrics" | grep -E '^ampy3_sync_runs'
docker compose exec worker celery -A app.worker.app inspect active
docker compose logs worker --tail 100
```

Plus the oldest-active-runs database check in
[Shared checks](#shared-checks):

- Oldest running `created_at` **younger** than ~65m, or several
  running rows cycling: legitimate work (possibly just long). Compare
  counts over time — churn means successive runs, not one stuck run.
- Oldest running `created_at` **older** than ~65m and
  `inspect active` shows no matching live task (or no task at all):
  an orphaned row. Timed-out tasks are acked, not redelivered, so
  their rows stay `running` until the recovery sweep runs — and that
  sweep only runs at worker startup.

**Likely causes.** A run killed by the hard time limit leaving its row
behind; a worker that died mid-run before the row could be retired; a
genuinely long sync near the soft limit (legitimate, absorbed by the
70m `for:`); a downstream call hanging inside the run.

**Action.** For a confirmed orphan, restart the worker
(`docker compose restart worker`): startup runs the recovery sweep,
which marks running rows older than the cutoff `failed` with a
"Recovered stale run" message. Re-run the sync from the UI afterwards
if the result is still wanted. Do not flip rows by hand in SQL.
For a live-but-hanging task, fix the downstream cause first; the
Celery hard limit will kill the task, and the orphan path above then
applies.

**Restore / escalate.** Restored when the running gauge returns to 0,
or when the oldest-running check shows only young, cycling runs.
Escalate when tasks repeatedly hit the time limit on a downstream
platform that is healthy from everywhere except the worker.

## Known signal gaps

These are gaps in the existing instrumentation, recorded here instead
of papered over with invented rules:

- **No retention-prune metric.** The daily prune sweep's outcome is
  only log lines ("Enqueued prune_history_task", "Retention sweep
  deleted {...}", and the disabled-opt-out lines) plus a Celery task
  return value that is never exported. `ampy3_sync_runs` cannot proxy
  it: the sweep only deletes terminal rows, which the gauge never
  counts. So there is deliberately **no prune alert rule**. Manual
  check instead:

  ```bash
  docker compose logs web | grep -E 'prune_history|History retention' | tail -20
  docker compose logs worker | grep -E 'Retention sweep|prune_history|History retention' | tail -20
  docker compose exec postgres psql -U "${DATABASE_USERNAME:-ampy3}" ampy3 -c \
    "SELECT min(created_at) AS oldest_terminal_run FROM sync_runs WHERE status NOT IN ('pending', 'running');"
  ```

  The sweep is enabled by default and runs daily (365-day retention
  defaults for both tables); terminal rows much older than your
  configured retention ages, or no "Retention sweep deleted" line in
  the last day, mean the sweep is not running — check the retention
  settings on **Settings → Infrastructure** (`history_retention_enabled`
  and the retention days; UI-owned and stored in PostgreSQL) and the
  scheduler/worker logs, and see the Retention section of
  [Monitoring](monitoring.md). A deliberate opt-out on that page shows
  up as the disabled log lines and is a policy choice, not an incident.
  Restart the Celery worker after changing retention settings so worker
  sweeps use the saved values. The sweep can also be dispatched manually
  (`docker compose exec worker celery -A app.worker.app call
  prune_history_task`).

- **No readiness series on `/metrics`.** Readiness is only the
  `/readyz` endpoint (200/503 on the bounded database probe).
  `/metrics` deliberately stays up during a database outage, serving
  last-known gauge values. `Ampy3ReadinessUnavailable` therefore
  needs an operator HTTP prober; without one, a database-down leg is
  invisible to Prometheus except indirectly through the 5xx burn rule
  (when real traffic hits database errors) — and the sync-run gauge
  reads stale in the meantime, which can blind the three sync rules
  whose runbooks include the database spot-check as the backstop.

- **No sync-run age, duration, or identity series.** The domain gauge
  is a per-status count, refreshed from `sync_runs` on each scrape
  and pre-seeded at 0 per status. The sync rules use continuous
  presence (`for:`), a gauge `delta()`, and the running-presence
  proxy against the Celery limits; none of them can name the specific
  run. The database spot-checks in [Shared checks](#shared-checks)
  carry the per-run detail (`created_at` per status), with the caveat
  that `created_at` predates the pending-to-running flip.

- **No worker-process metrics.** Only the web service serves
  `/metrics` (single uvicorn process; the collectors describe that
  process). The Celery worker has no HTTP listener, so worker CPU,
  memory, and task-level durations are not Prometheus signals here —
  use the Docker healthcheck, `celery inspect` commands in
  [Monitoring](monitoring.md), and worker logs. Worker loss is covered
  indirectly: pending-stuck and pending-growing fire when consumption
  stops, and the scrape rule covers the web process.

- **No latency rule.** `ampy3_http_request_duration_seconds` (time to
  first byte, buckets 1ms–5s) exists, but this repo documents no
  latency SLO, so this page invents no threshold for it. Operators
  with their own SLO can derive a rule from
  `ampy3_http_request_duration_seconds_bucket` in their Prometheus.
