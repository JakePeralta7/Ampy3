# ampy3-mcp

MCP server (stdio) for the Ampy3 sync API, maintained in `mcp/ampy3-mcp` in the
[Ampy3](https://github.com/JakePeralta7/Ampy3) repository. It is a standalone
adapter over [`ampy3-client`](../../clients/python): every tool maps to one
declared client operation, configuration is environment-only, and it never
imports the Ampy3 server application.

## Install and run

Python 3.14 or newer is required. This is an independent uv project (not a
workspace member of Ampy3):

```console
uv sync --group dev
AMPY3_URL=https://ampy3.example.test AMPY3_API_TOKEN=amp_test_example uv run python -m ampy3_mcp
```

The server speaks MCP over stdio only: stdout carries the protocol, logs go to
stderr. There is no HTTP port.

`ampy3-client` is pinned exactly to the shared release version and resolved
from PyPI. The dev-only `quoin-devtools==0.1.0` pin supplies shared
distribution-check helpers for `scripts/check_wheel.py` (PyPI, zero core
runtime dependencies).

## Configuration

Environment only. The server never reads the Ampy3 database and never imports
`app`.

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `AMPY3_URL` | yes | -- | Ampy3 server origin, optionally with a deployment path prefix. No `/api` path. |
| `AMPY3_API_TOKEN` | yes | -- | Bearer token (`amp_...`), held as `SecretStr`. Mint it in Ampy3 Settings -> API Tokens. |
| `AMPY3_TIMEOUT` | no | `30` | HTTP read timeout in seconds (positive, finite, capped by the client at 120). |
| `AMPY3_READ_ONLY` | no | `true` | When true, no write tool is registered and the client seam refuses writes. Writes need an explicit `false`. |
| `AMPY3_MAX_ROWS` | no | `100` | Hard cap on rows returned by a paginated list tool; also clamps `list_unmatched_tracks`' optional `limit`. The other non-paginated list tools return bounded collections and are not truncated. |

Booleans accept `true/false/1/0/yes/no/on/off` (case-insensitive). An invalid
value aborts startup naming the variable. `.env.example` is the canonical list.

## Safety model

- **Read-only by default.** `AMPY3_READ_ONLY` defaults to true: only read tools
  are registered. Write tools register only when it is explicitly false.
- **Two read-only seams.** Registration (write modules are wired only through
  `register_writes()`) and the client (`ReadOnlyGuard` refuses any unsafe
  operation before it reaches the transport). The Ampy3 API's server-side scope
  check remains the authorization boundary (hub ADR 0022); annotations and
  guards are defense in depth.
- **Token scope policy (fail closed).** The EAB-75 API contract exposes no token
  scope introspection: `GET /api/auth/me` returns identity only. The MCP
  therefore cannot attest that a token has write scope. Write registration
  requires the operator's explicit `AMPY3_READ_ONLY=false`, and a read-scope
  token still fails closed at the API with `403 insufficient_scope`, mapped to
  the `FORBIDDEN` tool error. The server logs a startup warning when writes are
  enabled because the scope is unattested; server-side enforcement remains the
  boundary (hub ADR 0022; Ampy3 profile in hub ADR 0033). Never set
  `AMPY3_READ_ONLY=false` with a read-only token.
- **Annotations.** Every tool is `READ_ONLY`, `WRITE_SAFE` or
  `WRITE_DESTRUCTIVE`. Destructive tools (`delete_schedule`,
  `bulk_delete_schedules`, `delete_match_rule`) require `confirm=true` and
  reject the call before touching the client otherwise.
- **Secrets.** The token is never logged, never echoed in a tool result and
  never placed in a golden snapshot. Tool arguments whose names look sensitive
  are logged as `[REDACTED]`; error text is redacted again before it reaches the
  model (Authorization headers, Bearer values, `amp_` tokens, `token=` pairs,
  URL userinfo).
- **Correlation.** Each call gets a correlation id used in logs, sent to the
  API as the `X-Request-ID` header, and exposed in list envelopes (`query_id`,
  preferring the Ampy3 request id when present).

## Tools

### Reads (always registered, 28)

| Tool | Operation | Purpose |
| --- | --- | --- |
| `get_version` | `system.version` | Running version and repository URL. |
| `get_me` | `auth.me` | Whoami. |
| `list_playlists` | `playlists.list` | Target playlists (optional target). |
| `search_playlists` | `playlists.search` | Search target playlists. |
| `list_playlist_sources` | `playlists.sources` | Registered music sources. |
| `get_explore_home` | `explore.home` | Explore home sections. |
| `get_explore_charts` | `explore.charts` | Provider charts bundle. |
| `list_explore_moods` | `explore.moods` | Mood categories. |
| `list_mood_playlists` | `explore.mood_playlists` | Playlists for one mood. |
| `list_explore_providers` | `explore.providers` | Explore providers. |
| `search_explore` | `explore.search` | Search provider playlists. |
| `get_sync_status` | `syncs.status` | Celery status for a task id. |
| `list_unmatched_tracks` | `syncs.unmatched_tracks` | Unmatched tracks from recent syncs. |
| `get_sync_diff` | `syncs.diff` | Diff two runs. |
| `list_sync_history` | `syncs.history` | Run history (paginated). |
| `get_sync_open_url` | `syncs.open_url` | Open a synced playlist in the target. |
| `get_sync_pipeline` | `syncs.pipeline` | Pipeline view. |
| `list_sync_tracks` | `syncs.tracks` | Sync tracks (paginated). |
| `list_schedules` | `schedules.list` | Scheduled syncs. |
| `get_schedule` | `schedules.get` | One scheduled sync. |
| `list_match_rules` | `match_rules.list` | Match rules. |
| `get_match_rule` | `match_rules.get` | One match rule. |
| `list_match_rule_nodes` | `match_rules.nodes` | Rule node types. |
| `get_match_rule_template` | `match_rules.template` | Starter rule. |
| `list_targets` | `targets.list` | Sync targets. |
| `list_configured_targets` | `targets.configured` | Configured target ids. |
| `list_sources` | `sources.list` | Music sources. |
| `list_audit_logs` | `audit.logs` | Audit entries (paginated). |

### Writes (registered only when `AMPY3_READ_ONLY=false`, 16)

| Tool | Operation | Annotation | Confirm |
| --- | --- | --- | --- |
| `trigger_sync` | `syncs.trigger` | `WRITE_SAFE` | -- |
| `match_track` | `syncs.match_track` | `WRITE_SAFE` | -- |
| `create_schedule` | `schedules.create` | `WRITE_SAFE` | -- |
| `update_schedule` | `schedules.update` | `WRITE_SAFE` | -- |
| `delete_schedule` | `schedules.delete` | `WRITE_DESTRUCTIVE` | `confirm=true` |
| `bulk_delete_schedules` | `schedules.bulk_delete` | `WRITE_DESTRUCTIVE` | `confirm=true` |
| `bulk_sync_now` | `schedules.bulk_sync_now` | `WRITE_SAFE` | -- |
| `bulk_toggle_schedules` | `schedules.bulk_toggle_active` | `WRITE_SAFE` | -- |
| `reload_scheduler` | `schedules.reload_scheduler` | `WRITE_SAFE` | -- |
| `sync_schedule_now` | `schedules.sync_now` | `WRITE_SAFE` | -- |
| `create_match_rule` | `match_rules.create` | `WRITE_SAFE` | -- |
| `update_match_rule` | `match_rules.update` | `WRITE_SAFE` | -- |
| `delete_match_rule` | `match_rules.delete` | `WRITE_DESTRUCTIVE` | `confirm=true` |
| `reorder_match_rules` | `match_rules.reorder` | `WRITE_SAFE` | -- |
| `clone_match_rule` | `match_rules.clone` | `WRITE_SAFE` | -- |
| `test_match_rules` | `match_rules.test` | `WRITE_SAFE` | -- |

`test_match_rules` evaluates rules without mutating anything, but the API
classifies it as an unsafe `POST` requiring write scope, so it stays behind
the write gate. `trigger_sync` accepts `execution_id` as the idempotency key.

## Excluded operations

The server exposes no tool for these families, and none is reachable through
the client registry:

- Settings, configuration and secrets (`/api/v1/settings*`).
- Integrations and their connections/tests (`/api/v1/integrations*`).
- Credential tests (`/api/v1/sources/test`, `/api/v1/targets/test`).
- Token management (`/api/v1/tokens*`).
- Auth lifecycle: Plex/OIDC login and callbacks, setup, logout
  (`/api/auth/*` except `GET /api/auth/me`).
- WebSocket tickets and the unauthenticated health probes.

`tests/test_excluded_endpoints.py` pins this as a table over the committed
OpenAPI snapshot: every operation reachable from a tool is in the allowlist
and no tool resolves to a forbidden path.

## Errors

Failures surface as coded tool errors: `INVALID_INPUT` (400/422),
`AUTH_FAILED` (401), `FORBIDDEN` (403), `NOT_FOUND` (404), `CONFLICT` (409),
`RATE_LIMITED` (429), `UPSTREAM_ERROR` (5xx or transport), `HTTP_ERROR`
(other status), `READ_ONLY`, `CONFIRMATION_REQUIRED`, `CONFIG_ERROR` and
`INTERNAL_ERROR`. RFC 9457 problem members (`code`, `detail`, field errors,
`request_id`) are preserved, with credentials redacted.

## Pagination

Paginated list tools (`list_audit_logs`, `list_sync_history`,
`list_sync_tracks`) take `page`/`limit`, request one probe row, and return
`items`, `total_count`, `returned_count`, `has_more`, `next_page` and
`query_id`. `AMPY3_MAX_ROWS` clamps the page size; server caps (500/1000/5000)
apply too. A short upstream page is topped up from its `next_offset` before the
envelope is returned, so one page always covers `limit` consecutive rows and
`next_page` never skips rows when a total is present.

## Testing

```console
uv run pytest -q            # network-free unit and golden tests
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv build --no-sources
uv run python scripts/check_wheel.py
```

`scripts/check_wheel.py` is wheel-only and fails on a wrong wheel count or
name, metadata name/version/`Requires-Python` drift, missing
`ampy3_mcp/__init__.py`, `py.typed` or `server.py`, or forbidden entries
(tests, scripts, caches, dotenv files, the lockfile, `pyproject.toml` and
`.coverage*`). The shared default forbidden policy is broader than the old
local regex: it also rejects tool cache dirs, `pyproject.toml` and
`.coverage*`, and matches `.env`/`.venv`/`uv.lock` as path segments/names
rather than arbitrary substrings. Generic wheel/metadata checks delegate to
the exact-pinned `quoin-devtools` dev dependency; problem text uses the shared
`missing wheel entries` / `forbidden wheel entries` / `METADATA ...` wording
while `wheel check failed:` on stderr and the exit codes remain unchanged.

Unit tests drive the real `ampy3-client` executor with its `FakeTransport`;
no test touches the network. Golden snapshots pin the tool surface
(`tests/golden/tools.json`) and the status-to-error-code table
(`tests/golden/error_codes.json`); regenerate `tools.json` only after an
intentional tool-surface change with `python tests/test_golden_parity.py`.

The live integration suite is opt-in and never silently skips:
`AMPY3_INTEGRATION=1 AMPY3_TEST_URL=... AMPY3_TEST_TOKEN=... uv run pytest -q -m integration`.
It needs a running Ampy3 instance; the write round-trip additionally requires
`AMPY3_READ_ONLY=false`. Without the variables the tests are skipped with an
explicit reason.

## Docker and release (operator-gated)

`Dockerfile` is digest-pinned (same `python:3.15-slim` digest as the Ampy3
image), resolves the exact `ampy3-client` pin (matching the shared release
version) from PyPI via `uv.lock`, and runs as a non-root user with a stdio
entrypoint. Build from the `mcp/ampy3-mcp` project directory (independent
build context; `.dockerignore` keeps caches and tests out):

```console
docker build -t ampy3-mcp:dev mcp/ampy3-mcp
```

`.github/workflows/publish-ampy3-mcp.yml` uses the shared Ampy3 release tag
(`v<version>`, one tag releases the app, `ampy3-client` and `ampy3-mcp`) and
is operator-gated (the `ghcr-ampy3-mcp` environment). It verifies the shared
versions agree, waits for `ampy3-client==<version>` to appear on PyPI before
building (the client publish is separately approved), builds and inspects the
local wheel with the locked dev environment, and publishes
`ghcr.io/jakeperalta7/ampy3-mcp` with the shared version, `latest` and
`sha-*` tags. A
digest-pinned mcp-gateway catalog entry can only be added after a real
published digest exists (ADR 0005); the hub's `ghcr` edge from `ampy3` to
`mcp-gateway` in `repos.yaml` likewise waits for that digest. Adding such an
entry is a separate operator decision.

### High-privilege notes

The token acts as the single Ampy3 owner (there are no roles), so a write-scope
token can change schedules and match rules for the whole instance. Use a
dedicated token, keep the default read-only posture unless writes are really
needed, prefer the narrowest tool for the job, and revoke the token in Ampy3
Settings when the MCP client is retired. This server is an admin-grade MCP:
never catalog it in a shared gateway without an explicit operator decision.

## License

MIT. See [LICENSE](LICENSE).
