# Dispatch integration

Dispatch is an **optional** task-board integration for Ampy3. Ampy3 stays a
complete standalone application without it: install and configure your
library, sources, targets, sync schedules, Explore and audit views first.
Nothing in the core sync path requires Dispatch, and no Dispatch service is
started by Ampy3.

The integration is off until an operator saves an **enabled** connection for a
sync target. With no connection, the integration endpoints report the target
as `unconfigured`/`disabled` and make no outbound requests.

## Optional setup

1. Complete the normal Ampy3 standalone setup (database, secret key, Plex or
   Jellyfin target) and confirm your syncs work.
2. Have a Dispatch instance, a project that should receive Ampy3's managed
   artist tasks, and an API token with access to that project. A read-only
   token cannot create or update tasks; use a token with write access.
3. In Ampy3 open **Settings → Connections**, find the **Dispatch** section,
   and fill in the card for each sync target you want to connect:

   - **Dispatch URL** — base URL of your Dispatch instance (HTTPS by default;
     see [Network and credential safety](#network-and-credential-safety)).
   - **Project ID** — Dispatch project that receives managed artist tasks.
   - **API token** — write-only; stored encrypted at rest and never shown
     again. Leave it blank when editing to keep the saved token, enter a new
     value to replace it, or use the clear action to remove it.
   - **Resolve status ID** — the done-category Dispatch status used when an
     artist task is fully matched. Use **Test connection** first to load the
     project's statuses, then pick one from the selector. Ampy3 never creates
     statuses.
   - Optional controls: **Include ad-hoc syncs**, **Allow private network**,
     **Allow plain HTTP**, threshold/subtask controls, and history retention.

4. Click **Test connection**. It probes Dispatch with the draft values (and
   the saved token when no draft token is supplied), returns the project and
   status metadata, and **persists nothing** — not even the draft URL, project
   ID or token.
5. Review the choices, enable **Enable connection**, choose whether
   **Auto-push after sync** is on, and save. Changing `project_id` on an
   existing connection asks for confirmation because it abandons local managed
   rows for the old project (Dispatch tasks themselves are left untouched).

The connection is UI-owned: there are no Dispatch environment variables to
set, and the saved configuration lives in Ampy3's database like other
UI-owned settings (ADR 0009). Settings routes use Ampy3's authenticated
operator session and global CSRF protection; Ampy3 has no separate admin role
model, so any authenticated operator can edit them.

## Threshold and subtask meanings

All controls are per connection and apply on the next delivery.

| Setting | Default | Meaning |
| --- | --- | --- |
| Minimum unique tracks per artist | `1` (range 1–10) | Create an artist task only when at least this many unique unmatched tracks belong to that artist. A track appearing in multiple playlists counts once. Raising the threshold does not delete or stop maintenance of tasks that already exist; lowering it allows new tasks. |
| Track subtasks | `off` | `off`: never create track subtasks. `auto`: create a subtask for a track after it has remained unmatched for the configured number of consecutive completed-run reconciles. `always`: create a subtask for every unique unmatched track (still subject to the cap). |
| Subtask after runs | `2` | In `auto` mode, the number of consecutive unmatched completed-run reconciles before a subtask is created. |
| Maximum track subtasks | `20` | Maximum managed track subtasks per artist task; `0` disables the cap. Writes are still bounded per delivery. |
| History retention (days) | `365` | How long terminal managed task rows and old track pointers are kept before the bounded retention sweep prunes them. Active work is never pruned. |
| Include ad-hoc syncs | `false` | Also include one-off (`once`) syncs in reconciliation, not only scheduled syncs. |

A task's description contains a marker-delimited managed block listing the
unmatched tracks (at most 50 lines, with an "Ampy3" link when truncated).
Ampy3 only rewrites content between the markers; human text outside them and
human-renamed task titles are preserved. Task creation is idempotent: a retry
or timeout after a commit is reconciled by re-reading Dispatch rather than
creating a second task.

### Human edits and reappearance

Moving a managed task between non-done columns (for example Todo to In
Progress) is normal board workflow: Ampy3 follows the observed status, keeps
updating the managed block and subtasks, and still auto-resolves it to the
done-category status when every listed track is matched. Managed track subtasks
follow the same rule for non-done column moves.

If an operator closes or deletes a managed task in Dispatch, Ampy3 detects the
conflict and stops writing to it: closed/deleted tasks become terminal and
their listed tracks are suppressed (suppressed tracks are not resurrected,
including across a reconnect). A human-added open subtask makes the parent
operator-owned and stops writes. Tracks of a resolved
task that reappear within the 7-day cooldown are marked flapping instead of
creating a new task. After the cooldown, a genuinely new unmatched track opens
a new episode (a new task) — a terminal task is never reopened.

## "Push unmatched now" and manual recovery

**Push unmatched now** on the connection card enqueues one manual reconcile
delivery, deduplicated per connection-minute (clicking twice in the same
minute returns the same delivery). The delivery scans eligible unmatched
tracks, then:

- creates tasks for missing artist groups that meet the threshold;
- updates only the managed description of existing tasks whose content
  changed;
- resolves eligible tasks when all their tracks are matched and a unique or
  configured done status is available;
- performs zero writes when nothing changed.

Reconcile counts (created, updated, unchanged, resolved, skipped, and so on)
are recorded on the delivery row and in the
`integration.dispatch.reconcile_completed` audit event. A permanent validation
error from Dispatch (HTTP 422) marks the delivery `dead` with a visible
`validation_failed` error and does not retry or leave a partial/duplicate
task; fix the payload/configuration and use **Retry** when appropriate.

## Failure behavior

Dispatch failures never change a sync's terminal result. After a completed
sync, the worker calls a post-sync hook in a guarded block that inserts a
durable delivery row and makes a best-effort enqueue; if Dispatch is
unreachable or the broker enqueue fails, the sync still completes normally and
the daily sweep processes the pending delivery later.

- **Delivery retries:** up to 5 attempts with bounded jittered backoff
  (1 min, 5 min, 15 min, 1 h, 6 h), then the delivery becomes `dead` with a
  visible error summary. **Retry** resets dead deliveries that failed on their
  own; rows retired by disconnect or a project change stay dead.
- **Circuit breaker:** five consecutive connection-level delivery failures
  open a 15-minute circuit. During the open window new deliveries are skipped
  with no outbound call; after the window one half-open probe is allowed and
  success closes the circuit. A 401 opens a credential circuit that stays open
  until the token is updated or cleared.
- **HTTP classification:** `401` → `credential_rejected` (no automatic retry
  until token update/clear); `403`/`404` project → `config_error` explaining
  the token role/scope and project visibility (no retry loop); `429` →
  bounded `Retry-After`; `5xx`/timeout/DNS/TLS → transient bounded backoff;
  `409` version conflict → re-read and retry once; `422` → permanent
  `validation_failed`.
- **Visible status:** the connection card shows the state
  (`ok`/`disabled`/`disconnected`/`circuit_open`/`half_open`/`unconfigured`),
  last success/use, latest delivery summary, last error code/summary and the
  managed-task table. **Retry** resets eligible dead deliveries.
- **Caps:** each delivery scans at most 100 unmatched rows and performs at most
  20 artist writes and 20 subtask writes; task creation is capped at 50 per
  connection per day. Remaining work is deferred to a later delivery.
- **Readiness:** Ampy3's `/health` and `/readyz` check only Ampy3 itself
  (readiness checks the database) and are unaffected by Dispatch outages.
- **Disabled connection:** disabled connections make zero outbound requests;
  any pending delivery for a disabled or disconnected connection is retired.

## Revocation and disconnect

- **Disconnect** in **Settings → Connections** is a soft disconnect: Ampy3
  clears the stored token, disables the connection, abandons local managed
  task/pointer bookkeeping, retires open deliveries and records an audit
  event. Dispatch tasks are **not** deleted — they remain exactly as the
  operator sees them in Dispatch. Suppressed-track memory is preserved across
  reconnects.
- **Clearing the token** (explicit clear in the connection config) removes the
  encrypted secret; if the connection was enabled it must be disabled or
  given a new token before enabling again.
- **Revoking the token in Dispatch** causes the next delivery to receive 401,
  which marks the connection `circuit_open` with `credential_rejected` and
  stops automatic retries. Save a replacement token in Settings (or clear and
  disable the connection) to recover; updating the token re-arms the
  credential-failed delivery and related pending deliveries.
- Changing the configured Dispatch project requires `confirm_abandon=true`
  (the UI confirms it), which abandons local rows for the previous project and
  retires old deliveries; Dispatch tasks in the old project are untouched.

## Deep links

Managed task descriptions include canonical links to Ampy3's sync view:
`/syncs?sync=<sync_id>&tab=<Target>` (or `/syncs?tab=<Target>` when no
single sync applies). The links contain ids only — never tokens or credentials.

- Opening a link while signed out takes you to Ampy3's login page. After Plex
  sign-in the SPA restores the exact sync/target URL it was asked to return to
  (stored locally in the browser, not in a URL token).
- When OIDC sign-in is configured, the login action carries the local `next`
  path; the OIDC callback validates that it is an absolute local path and
  redirects to the exact sync/target view. Unsafe redirect values fall back to
  `/`.
- Rejected or unauthorized logins redirect to `/login?error=...` and show
  Ampy3's explanatory message (for example "not authorized to access this
  application"). Session credentials live only in HttpOnly cookies; tokens are
  never placed in login redirects or query strings.

## Network and credential safety

- Dispatch URLs must be absolute HTTPS URLs without userinfo, query or
  fragment. Plain HTTP is rejected unless **Allow plain HTTP** is explicitly
  enabled for that connection.
- The Dispatch client's URL guard blocks loopback, private, link-local,
  metadata and other non-global hosts by default. **Allow private network** and
  **Allow plain HTTP** are explicit per-connection opt-ins for a local Dispatch
  test instance; leave them off for remote instances.
- Redirects are not followed, and TLS certificate verification is always on
  and cannot be disabled by configuration. Unlike Lidarr, OIDC, Plex server
  and Jellyfin outbound TLS, Dispatch connections do not trust custom CAs
  added under **Settings → Trusted CAs** yet and remain on the public root
  store only: `dispatch-client` hardcodes `verify=True` upstream, so
  private-CA Dispatch deployments remain a follow-up.
- The token is write-only: it is encrypted at rest, never returned by GET
  endpoints or OpenAPI examples, scrubbed from errors/logs/audit records, sent
  only in the `Authorization` header, and never placed in query strings.

## Optional live test

The default test suite runs offline with fake transports and clocks. An
operator-provided Dispatch instance can be smoke-tested with the opt-in live
test, which creates a scratch workspace/project/task and cleans them up; it is
skipped unless all three variables are supplied:

```bash
DISPATCH_INTEGRATION=1 DISPATCH_TEST_URL=... DISPATCH_TEST_TOKEN=... uv run --no-sync python -m pytest tests/test_dispatch_live.py -q
```

For a local HTTP/private-network test instance only, also set
`DISPATCH_TEST_ALLOW_PRIVATE_NETWORK=1` and/or
`DISPATCH_TEST_ALLOW_INSECURE_HTTP=1`. Never commit hostnames, tokens or other
secrets. The measured pilot is a separate operator-gated step and is not
claimed by the integration's automated acceptance tests.
