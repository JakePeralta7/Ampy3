# Lidarr integration

Lidarr is an **optional** music-library integration for Ampy3. Ampy3 stays a
complete standalone application without it: configure your library, sources,
targets, sync schedules, Explore and audit views first. Nothing in the core
sync path requires Lidarr, and no Lidarr service is started by Ampy3.

The integration is off until an operator saves an **enabled** global Lidarr
connection. With no enabled connection, Missing Artists and add endpoints
return a configuration conflict and make no outbound requests.

## Scope and current limits

- **One global Lidarr server**, shared by all sync targets. Settings →
  Connections renders a single **Lidarr** card (`All sync targets`) instead of
  duplicating a card per Plex/Jellyfin target, with a link to the dedicated
  **Missing Artists** page.
- **Missing Artists page.** The top-level **Missing Artists** navigation item
  (`/missing-artists`) is always visible. Before Lidarr is configured it shows
  setup guidance and a link to **Settings → Connections**; once an enabled
  connection is saved it auto-loads unmatched artists and exposes the paged
  list, filter/search, selection and add tools. The Settings card no longer
  embeds the artist list.
- **Manual approval only.** Ampy3 lists unmatched local artists, classifies
  Lidarr lookup matches, and adds only the artists an operator explicitly
  selects and confirms. **Automatic add after sync is not available
  yet**: the connection card hides the auto-push switch and always saves
  `auto_push=false`; a few capabilities are reserved for a later release.
- Ampy3 never deletes artists from Lidarr. Disconnecting clears the stored API
  key, disables the connection and retires local pending rows only.

## Optional setup

1. Complete the normal Ampy3 standalone setup (database, secret key, Plex or
   Jellyfin target) and confirm your syncs work.
2. Have a Lidarr instance and an API key from **Lidarr → Settings → General →
   Security → API Key**.
3. If your Lidarr server presents a certificate from a private or self-signed
   certificate authority, first add that CA under **Settings → Trusted CAs**
   (see [Trusted CA certificates](#trusted-ca-certificates)). The CA is stored
   in Ampy3's database and trusted in addition to the public root store; no
   environment variable, bundle file or container restart is required. After
   adding or removing a CA, re-run **Test connection** on the Lidarr card to
   confirm the new trust state.
4. In Ampy3 open **Settings → Connections**, find the **Lidarr** section, and
   fill in its single card:

   - **Lidarr URL** — base URL of your Lidarr instance, for example
     `https://lidarr.example.com:8686` (HTTPS by default; see
     [Network and credential safety](#network-and-credential-safety)).
   - **API key** — write-only; stored encrypted at rest and never shown again.
     Leave it blank when editing to keep the saved key, enter a new value to
     replace it, or use the clear action to remove it.
   - **Root folder** — where Lidarr creates artist folders. Use **Test
     connection** first to load the folders configured in Lidarr, then choose
     one.
   - **Quality profile** and **Metadata profile** — server-specific profiles
     Lidarr applies to added artists. Use **Test connection** to load them.
   - **Monitor new artist albums** — the one-time monitoring choice applied
     when an artist is added (`future` by default). Choices are `all`,
     `future`, `missing`, `existing`, `latest`, `first` and `none`.
   - **Start search for missing albums** — off by default. When enabled,
     Lidarr immediately searches indexers for monitored missing albums after
     adding; this can trigger many downloads.
   - Optional network controls: **Allow private network** and **Allow plain
     HTTP** (both off by default).

5. Click **Test connection**. It probes Lidarr with the draft URL/key/network
   flags (and the saved API key when no draft key is supplied) and **persists
   nothing** — not even the draft URL, key or profile selections. On success
   it reports the Lidarr version and counts of discovered root folders,
   quality profiles and metadata profiles, and populates the selectors. A
   unique option is selected automatically; multiple options are never
   guessed and show a warning until you choose one. Changing the URL, key or
   network flags invalidates the test result so you can test again.
6. Choose the required options, enable **Enable connection**, and save.
   Open **Missing Artists** in the main navigation to find and add artists.
   Changing the Lidarr URL on an existing connection asks for confirmation
   because pending local artist-add runs belong to the previous server; a
   confirmed change retires open runs and clears local artist/attempt history
   so artists can be added to the newly configured server (artists already in
   Lidarr are left untouched).

The connection is UI-owned: there are no Lidarr environment variables, and the
saved configuration lives in Ampy3's database like other UI-owned settings
(ADR 0009). Settings routes use Ampy3's authenticated operator session and
global CSRF protection.

### Trusted CA certificates

Ampy3 verifies outbound TLS for Lidarr, OIDC, Plex and Jellyfin connections
against certifi's public roots plus any certificate authorities added under
**Settings → Trusted CAs**. Adding or removing a CA through
`POST /api/v1/settings/trusted-cas` (or the Settings page) takes effect without
a restart or re-save: the web process refreshes its in-memory trust context
and invalidates cached target clients, and the worker refreshes it at task
entry (dropping cached Plex/Jellyfin target clients when trust changed) and
before Lidarr operations. Existing Lidarr connections should still be retried
with **Test connection** after a trust change; a failed verification remains a
safe `config_error`. The web and worker processes load the trusted CA set from
PostgreSQL at startup and refresh it on changes and before outbound target
operations, so there is no shared CA bundle file or extra Docker volume.

Permanent `failed` artist rows (for example a TLS `config_error` from before
the CA was trusted) are not reset automatically: fix the CA and re-run **Test
connection**, then explicitly reselect those artists in a new missing-artists
run. See [Trusted CAs troubleshooting](#troubleshooting).

## Missing Artists workflow

Once the connection is saved and enabled, open **Missing Artists** in the main
navigation. The page automatically loads unmatched artists when it opens (use
**Refresh** to bypass cached Lidarr lookups and reload the listing plus the
connection status/last add run) and shows summary tiles, search by artist or
match name, a match-status filter, bulk **Select exact matches**, per-row
selection, sortable **Artist**, **Tracks** and **Playlists** columns, and
Previous/Next pagination. Loading and listing are read-only: they persist no
artist rows and do not change the connection revision.

- Ampy3 groups every local playlist track that is not matched for at least one
  active sync target by artist, across all active syncs, and asks Lidarr to
  look up each name. Results are returned in pages of 20 artists; the response
  echoes the effective `offset` and `page_size` (clamping a stale out-of-range
  offset to the last valid page). `sort_by` (`artist`, `tracks` or `playlists`)
  and `sort_order` (`asc` or `desc`) apply to the full unmatched list before
  pagination, so sorting is not limited to the current page. Each row includes
  the artist's unique unmatched track count and the number of distinct
  playlists featuring those tracks.
- Lidarr lookups and the existing Lidarr artist-ID set are cached in Valkey
  per connection revision (30-minute lookup TTL and 5-minute artist-ID TTL,
  fail-open when Valkey is unavailable). An add run invalidates the cached
  artist-ID set so newly added artists classify as already in Lidarr; saving
  or reconnecting a connection changes its revision and naturally starts a
  fresh cache namespace. **Refresh** passes `refresh=true` to bypass cached
  reads for that request. Cache values contain only sanitized public artist
  metadata, never API keys or local track details.
- Lookup uses bounded request spacing and a 55-second overall deadline;
  exceeding it returns an upstream timeout error instead of holding the
  request open. The unmatched artist count covers all active unmatched tracks,
  and Previous/Next pages let you browse them without changing the 20-artist
  outbound lookup bound.
- Each row shows a text **Match** badge and explanation:

  | State | Meaning | Selectable |
  | --- | --- | --- |
  | Exact match (`ready`) | One Lidarr candidate has the same normalized artist name and is not already in Lidarr. | Yes. |
  | Choose match (`ambiguous`) | Multiple exact-name candidates exist (for example regional artists with the same name). Choose one candidate first. | Yes, after choosing a candidate. |
  | No exact match (`low_confidence`) | Lidarr returned only fuzzy/different-name candidates. | No; disabled with explanation. |
  | No match (`not_found`) | Lidarr returned no candidates. | No. |
  | Already in Lidarr (`exists`) | Lidarr confirmed the artist is already in its library. | No. |

- Select the exact matches and any ambiguous matches with a chosen candidate,
  then click **Add N selected artists to Lidarr**. A final confirmation names
  the saved root folder, quality profile and metadata profile and reminds you
  that the action adds artists only; files are downloaded only when **Start
  search for missing albums** was enabled.
- On confirmation Ampy3 queues one durable, idempotent artist-add run and
  shows a toast and an inline queued notice. The listing and selection clear;
  use **Refresh** to check remaining artists. **Last add run** on the Missing
  Artists server card and in the Settings status banner shows the
  queued/running/finished run id, state and counts.

The selection sent to the API is `{selection: [{artist_key,
foreign_artist_id}]}`. The server re-validates that each artist is still an
unmatched local artist and that each selection appears once; stale selections
return a validation error asking you to refresh Missing Artists.

## Caps, idempotency, retries and circuit behavior

- **Bounded work:** at most 20 artists are selected/queued per run, only one
  open add run is allowed per connection (serialized per connection and
  enforced by a database partial unique index on pending/in-flight runs), and
  the worker makes at most 50 outbound artist-add attempts per connection per
  local day. Each attempt is recorded in a transactional
  `lidarr_add_attempt` ledger before the outbound call, so retries consume
  daily slots and a cap-skipped artist is not counted or mutated. Lookups and
  adds are spaced rather than fired in a burst. Runs carry a fenced lease
  token that is validated and refreshed per item, so a stale worker cannot
  continue or finalize a run after lease takeover.
- **Idempotency:** the worker records one local `lidarr_artist_add` row per
  `(connection_id, foreign_artist_id)`. Before each add it re-reads Lidarr by
  MusicBrainz id; already-added artists become `exists` without another POST.
  A duplicate-add HTTP 400 ("This artist has already been added.") is also
  treated as `exists`. Locally `added` and `exists` rows are idempotent
  terminals for that server; changing the Lidarr base URL clears the local
  artist and attempt history so the same artists can be added to the new
  server.
- **Minimal payload and monitoring:** the POST body contains sanitized
  `foreignArtistId` and `artistName` plus the configured root folder,
  quality/metadata profile ids, `monitored: true` and add options. Every added
  artist is explicitly monitored (this is not configurable and can never be
  saved as false); the configured **Monitor new artist albums** choice
  controls which of that artist's albums are monitored. Full lookup objects
  are not forwarded.
- **Retries:** timeouts and HTTP 429/5xx failures retry with bounded backoff
  (up to 3 artist attempts and 3 run attempts). An uncertain POST failure is
  reconciled by re-reading Lidarr by MusicBrainz id before reporting a
  transient error. HTTP 409 is also re-read and retried as transient if the
  artist is still absent. After a permanent failure (for example a fixed
  config/setting) or exhausted transient attempts, explicitly reloading and
  selecting the artist again in a new run resets its local `failed` row to
  `pending` with fresh attempts/error state and retries it. Rows retired by a
  disconnect or server change are likewise re-attemptable when selected again
  (subject to the daily cap).
- **Permanent failures:** HTTP 400 validation errors, 3xx redirects, TLS
  certificate verification failures and invalid saved configuration fail the
  artist/run without endless retry and surface a visible error code/summary
  until an operator explicitly reselects the artist after fixing the cause.
- **Credential circuit:** HTTP 401 opens a `circuit_open` state with
  `credential_rejected` error. Missing Artists and add requests are blocked with a
  configuration conflict, and no outbound calls are made until the operator
  replaces/clears the API key, or disables and re-enables the connection. Saving
  unrelated fields (including resending the unchanged `enabled` flag) preserves
  an active `circuit_open`/`half_open` state. Replacing the key re-arms locally
  failed credential-rejected rows/runs even while the connection is disabled
  (without enqueuing until it is enabled), and enabling it later enqueues the
  re-armed pending run.
- **Audit:** events are logged with ids, counts and safe summaries only —
  `integration.lidarr.connection_tested`, `integration.lidarr.previewed` (the
  read-only unmatched-artist lookup audit event),
  `integration.lidarr.add_run_queued`, `integration.lidarr.artist_added`,
  `integration.lidarr.artist_exists`, `integration.lidarr.artist_skipped`
  and `integration.lidarr.add_failed`. The API key is never logged, stored in
  job payloads or returned by any endpoint.

## Network and credential safety

- The API key is sent only in Lidarr's `X-Api-Key` header, never in query
  strings. It is write-only in the API and encrypted at rest in
  `integration_connection.secrets`.
- The URL must be an absolute HTTP(S) URL with no userinfo, query string or
  fragment. Plain `http://` requires **Allow plain HTTP**.
- TLS certificate verification is always on and is not configurable in the
  UI. Trusted custom CAs added under **Settings → Trusted CAs** extend the
  public root store; verification can never be disabled. Redirects are never
  followed (a 3xx response is a configuration error).
- Ampy3 resolves the configured hostname and refuses loopback, private,
  link-local, reserved and metadata addresses unless **Allow private network**
  is enabled for a local Lidarr. The resolved public address is pinned for the
  connection while preserving the `Host` header and TLS SNI, so DNS rebinding
  cannot redirect the request to a private address.
- **Disconnect** asks for confirmation, clears the stored API key, disables
  the connection, marks local pending add rows/runs as retired and leaves
  every artist in Lidarr untouched. Retired rows can be attempted again if the
  same server is reconnected and the operator explicitly selects those artists.

## Troubleshooting

| Error code | Meaning / action |
| --- | --- |
| `credential_rejected` | Lidarr rejected the API key (HTTP 401). Replace the API key and save; the circuit re-arms failed rows. |
| `config_error` | Bad URL/network policy, redirect, TLS certificate failure, missing/unknown root folder or profile, or a rejected add payload. For a private-CA TLS failure, add the CA under **Settings → Trusted CAs** and re-run **Test connection**; then fix the setting and explicitly reselect the artists to retry. |
| `rate_limited` | Lidarr answered HTTP 429. The bounded add retry handles it; wait before starting another run. |
| `transient_error` | Timeout, connection failure or HTTP 5xx/503 (including Lidarr's metadata service being unavailable). Bounded retries/sweep reconcile uncertain adds by re-reading Lidarr. |
| `connection_not_configured` | The connection is missing, disabled, or has no saved API key. Save an enabled connection with a key before loading Missing Artists or adding. |
| `credential_circuit_open` | The credential circuit is open after a 401. Update the API key and save before loading Missing Artists or adding. |
| `lidarr_run_in_progress` | Another add run is queued or running for this connection. Wait for it to finish before starting another. |
| `validation_failed` | The selection was empty, stale or invalid (for example not a MusicBrainz id or artist no longer unmatched). Refresh Missing Artists and reselect. |
