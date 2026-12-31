# Realtime dashboard WebSocket

The dashboard display data is delivered over an authenticated, owner-scoped
WebSocket at `/api/v1/ws/dashboard`. A client that connects does **not** need an
initial REST fetch or display polling: the first message is a complete
authoritative snapshot, and every later change arrives as an ordered delta.
The REST `/api/v1/schedules` endpoints remain available unchanged for
mutations and other pages; this contract only replaces display reads/polling.

## Connection and security

- **URL:** `/api/v1/ws/dashboard` (same `/api/v1/ws` prefix convention as
  `/api/v1/ws/syncs` and `/api/v1/ws/pipeline/{sync_id}`).
- **Authentication:** the existing signed `ampy3_session` cookie, exactly like
  the other realtime endpoints. Bearer API tokens are forbidden on
  `/api/v1/ws` (including `/api/v1/ws/dashboard`).
- **Origin / CSWSH:** when `require_auth=true`, browser `Origin` must match the
  configured `app_url` or the socket's own origin. Rejections are closed after
  the handshake with the existing custom close codes:
  `4001` unauthorized, `4004` bad origin (plus `4005` session-expired lifetime
  cap).
- **Session lifecycle:** the socket revalidates its session cookie about every
  60s and is hard-capped at the session TTL. Logout closes that user's sockets
  (`close_user_connections`, code `4001`), and master-key rotation closes all
  sockets (`close_all`, code `4001`), including dashboard connections.
- **Ownership:** every connection is bound to the authenticated owner
  (`plex_user_id`). Snapshots and deltas never include another owner's
  schedules, and a connection never receives another owner's events.

## Protocol v1 envelope

Every server-to-client message is a single JSON text frame:

```json
{
  "v": 1,
  "type": "dashboard.snapshot",
  "topic": "dashboard",
  "ts": "2026-01-01T12:00:00+00:00",
  "data": {}
}
```

`ts` is server UTC time in ISO-8601 format. Unknown future message types must be
ignored by clients. There are no durable replay messages: every new connection
starts from a fresh snapshot.

### Initial snapshot — `dashboard.snapshot`

The first frame on every connection is complete and authoritative:

```json
{
  "v": 1,
  "type": "dashboard.snapshot",
  "topic": "dashboard",
  "ts": "2026-01-01T12:00:00+00:00",
  "data": {
    "schedules": [
      {
        "id": 1,
        "source": "youtube_music",
        "target_ids": ["Plex"],
        "source_url": "https://music.youtube.com/playlist?list=...",
        "target_playlist_name": "Morning Mix",
        "schedule_interval": "daily",
        "is_active": true,
        "last_synced_at": "2026-01-01T06:00:00+00:00",
        "next_sync_at": "2026-01-02T06:00:00+00:00",
        "created_at": "2025-12-01T10:00:00+00:00",
        "updated_at": "2026-01-01T06:00:00+00:00",
        "error_message": null,
        "status": null
      }
    ],
    "sources": [
      {"id": "youtube_music", "name": "YouTube Music"},
      {"id": "deezer", "name": "Deezer"}
    ],
    "generated_at": "2026-01-01T12:00:00+00:00"
  }
}
```

- `schedules` has the **exact `ScheduledSyncOut` / `GET /api/v1/schedules/`
  shape** (newest first), including `status` (`"running"` when any run for the
  row is running, otherwise `null`), `last_synced_at`, `next_sync_at`,
  `error_message`, `created_at`, `updated_at`, and `target_ids`. The owner's
  ad-hoc sync rows use the same list query as the REST list.
- `sources` is the sanitized source catalog from `SourceRegistry`
  (`[{id, name}]` only; never credentials or other source metadata).
- `generated_at` is server time when the snapshot was built.

### Deltas — `dashboard.delta`

After the snapshot, every change affecting dashboard display data is pushed as
one atomic batch:

```json
{
  "v": 1,
  "type": "dashboard.delta",
  "topic": "dashboard",
  "ts": "2026-01-01T12:00:05+00:00",
  "data": {
    "upserts": [ /* full ScheduledSyncOut objects, same shape as snapshot */ ],
    "deleted_ids": [7],
    "generated_at": "2026-01-01T12:00:05+00:00"
  }
}
```

- `upserts` are **full current schedule representations**, not partial
  patches. Clients replace by `id` (or insert if new).
- `deleted_ids` removes schedules that no longer exist for the owner.
- Apply `upserts` and `deleted_ids` together atomically, then update the last
  server-time marker from `generated_at`.
- Deltas are ordered per connection. They are produced only after the
  triggering database mutation commits (never for rolled-back or failed
  writes), and bulk operations are batched into one delta where possible.
- No per-track progress is sent on this channel; match/track progress stays on
  the existing pipeline WebSocket.

### Heartbeat — `dashboard.heartbeat`

While idle, the server sends a lightweight application heartbeat about every
30 seconds:

```json
{
  "v": 1,
  "type": "dashboard.heartbeat",
  "topic": "dashboard",
  "ts": "2026-01-01T12:00:30+00:00",
  "data": {"server_time": "2026-01-01T12:00:30+00:00"}
}
```

Clients should treat a missing heartbeat beyond a small multiple of the
interval as a stale connection and reconnect. On reconnect, discard local
state and replace it with the new snapshot.

## Snapshot/delta ordering and coverage

The connection registers with the server before its snapshot is built, while
incoming deltas are held in a per-connection buffer. The snapshot is sent
first; buffered deltas are released afterwards and all later sends are
serialized through one writer task. A delta therefore cannot arrive before the
snapshot and changes during snapshot construction are not lost.

Changes delivered as deltas include:

- **Web process schedule mutations** (after commit/effects): create, update,
  delete, bulk toggle active, bulk delete, manual trigger/bulk sync-now, and
  ad-hoc sync trigger creation, with fresh schedule representations and
  owner-scoped batches.
- **Worker run lifecycle** (after durable commit): pending/running/terminal
  `SyncRun` transitions affecting displayed status, pipeline completion/failure
  and stat updates (`last_synced_at`, `next_sync_at`, `error_message`),
  failed-run recording, pending-run failure, and orphan-run recovery.

## Worker-to-web bridge

The Celery worker runs in a separate container/process from the web API. It
publishes a tiny internal signal to the Valkey channel
`ampy3:dashboard:events` after durable commits:

```json
{"v": 1, "user_id": "owner-id", "schedule_ids": [1, 2], "deleted_ids": []}
```

The web API lifespan runs a resilient async subscriber
(`app.services.dashboard_realtime.DashboardSubscriber`) that:

1. validates the internal message strictly (version, owner id, positive
   integer id lists, bounded size) and ignores malformed messages;
2. opens a fresh async DB session and queries only the named owner's current
   schedule rows;
3. broadcasts a `dashboard.delta` to that owner's dashboard sockets only.

The subscriber reconnects with bounded exponential backoff. A Valkey outage or
DB failure is logged and fail-open: mutations and worker tasks still succeed,
and web-process direct events continue to work. Web-process direct mutations
broadcast locally and do not publish to the bridge channel, so the same
mutation is not delivered twice.

## Frontend integration

- The Home dashboard consumes this one dashboard WebSocket for all display
  state (schedules, source catalog, derived stats/charts); it does not fetch
  `/api/v1/schedules` or poll REST for dashboard rendering. The hook lives in
  `web/src/hooks/useDashboardRealtime.ts`. Mutations can remain REST calls
  (their responses/contracts are unchanged); the authoritative dashboard state
  arrives via the socket snapshot/delta protocol.
- Reconnect on close/heartbeat timeout and replace state from the fresh
  snapshot. Terminal close codes (`4001`, `4004`, `4005`) clear the stale
  snapshot and surface an error instead of reconnect-looping.
- **Dev proxy:** the Vite dev server proxies `/api` to the backend with
  WebSocket upgrades enabled (`ws: true`) so `/api/v1/ws/dashboard` works in
  local dev the same as production. Keep this enabled if the proxy config
  changes.
- **Reverse proxy:** forward `Upgrade` and `Connection: upgrade` headers for
  `/api/v1/ws/` and avoid response buffering/idle timeouts shorter than the
  heartbeat interval. Cookies are same-origin; no special token query
  parameter is used.
