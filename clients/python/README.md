# ampy3-client

Python client for the Ampy3 sync API, maintained in `clients/python` in the
[Ampy3](https://github.com/JakePeralta7/Ampy3) repository.

The client speaks bearer-token auth against Ampy3's existing `/api/v1` surface
plus `GET /api/auth/me`. It is layered: httpx behind injectable transport
protocols, a typed RFC 9457 error hierarchy, a bounded retry policy, list
pagination helpers, a declarative operation registry, typed resources and the
`Ampy3Client` / `AsyncAmpy3Client` facades. Generated wire models come from the
committed OpenAPI snapshot; everything else is hand-written.

## Install

Python 3.14 or newer is required.

`ampy3-client` is published to PyPI via Trusted Publishing from the shared
Ampy3 release tag `v<version>` (one tag releases the app, `ampy3-client` and
`ampy3-mcp` together), with `0.1.0` as the initial release.

Install the exact pin:

```console
uv add ampy3-client==0.1.0
```

or with pip:

```console
pip install ampy3-client==0.1.0
```

## Create a token

In Ampy3 open **Settings -> API Tokens**, create a token with the `read` or
`write` scope and an expiry, and copy the plaintext immediately: it is shown
once. Store it in a secret manager or an environment variable, never in the
repository.

Tokens are bound to the instance owner, are stored only as a SHA-256 digest and
can be revoked or rotated at any time. `read` allows safe methods; `write`
allows read plus unsafe methods. The token cannot manage tokens, settings,
integrations, credential tests or the auth lifecycle. See
`docs/guides/api-tokens.md` in the Ampy3 repository.

## Quick start

```python
import os

from pydantic import SecretStr

from ampy3_client import Ampy3Client

with Ampy3Client(
    "https://ampy3.example.test",  # the server origin, not /api/v1
    SecretStr(os.environ["AMPY3_API_TOKEN"]),
) as client:
    version = client.system.version()  # OperationResult; .data is VersionResponse
    me = client.auth.me()  # GET /api/auth/me
    playlists = client.playlists.list()
    print(version.data.version, me.data.username, len(playlists.data.root))
```

The base URL is the server origin (optionally with a deployment path prefix
such as `https://host/ampy3`). The client adds `/api/v1` or `/api/auth` itself;
a base URL that already contains an `/api` path is rejected.

## Typed resources

| Resource | Methods |
| --- | --- |
| `auth` | `me` |
| `audit` | `logs(limit, offset, event_type)` |
| `explore` | `charts`, `home`, `moods`, `mood_playlists`, `providers`, `search` |
| `match_rules` | `list`, `create`, `nodes`, `reorder`, `template`, `test`, `delete`, `get`, `update`, `clone` |
| `playlists` | `list`, `search`, `sources` |
| `schedules` | `list`, `create`, `bulk_delete`, `bulk_sync_now`, `bulk_toggle_active`, `reload_scheduler`, `delete`, `get`, `update`, `sync_now` |
| `sources` | `list` |
| `syncs` | `trigger`, `status`, `unmatched_tracks`, `diff`, `history`, `match_track`, `open_url`, `pipeline`, `tracks` |
| `system` | `version` |
| `targets` | `list`, `configured` |

Every method returns an `OperationResult` with the HTTP `status`, the typed
`data`, the response `headers`, the `request_id` and the number of `attempts`.
Request bodies are generated pydantic models, for example:

```python
from ampy3_client import models

client.schedules.create(
    models.CreateScheduledSyncInput(playlist_url="https://music.example.test/playlist/1")
)
```

Triggering a sync takes an idempotency key in the body: the same
`execution_id` for the same request target returns the existing sync instead of
starting another one.

```python
from ampy3_client import models

result = client.syncs.trigger(
    models.SyncTriggerRequest(
        playlist_url="https://music.example.test/playlist/1",
        execution_id="job-42",
    )
)
```

## Pagination

`iter_all` walks a `limit`/`offset` listing with a `limit + 1` probe per page
and a hard row cap, so a misbehaving server can never loop forever:

```python
for entry in client.iter_all("audit.logs", page_size=100, max_rows=500):
    print(entry.id, entry.event_type)
```

`client.iter_all` reads the operation's envelope metadata (`audit.logs`
uses `logs`/`total`, `syncs.tracks` uses `tracks`/`total_count`) and sends
`limit + 1` per page. The lower-level `iter_all(fetch, ...)` and
`Page.from_result(result, ...)` are available when you drive the calls
yourself; they normalize bare arrays, named envelopes and totals, with an
`x-total-count` header taking precedence over a body total.

## Errors

Failures raise the typed hierarchy; the RFC 9457 problem envelope is parsed
once and keeps `code`, `detail`, `request_id` and the field `errors`:

```python
from ampy3_client import (
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitedError,
    ValidationFailedError,
)

try:
    client.schedules.get(7)
except NotFoundError as error:
    print(error.code, error.detail, error.request_id, error.fields)
except PermissionDeniedError as error:
    print("token lacks a scope or path access:", error.code)
except ValidationFailedError as error:
    print(error.fields)
except RateLimitedError as error:
    print("retry after", error.retry_after)
except AuthenticationError:
    print("token is invalid, expired or revoked")
```

The hierarchy also has `ConflictError` (409), `ServerError` (5xx),
`TransportError` (no HTTP response), `ProtocolError` (unexpected body),
`ConfigurationError` and the `Ampy3ClientError` base.

## Retries and transport

Safe methods (`GET`, `HEAD`, `OPTIONS`, `TRACE`) retry transport failures and
`429`/`502`/`503`/`504` up to a bounded attempt and elapsed budget, honoring
`Retry-After` on 429. `PUT` and `DELETE` retry only when the operation is
declared idempotent. `POST` and `PATCH` are never retried by default: the write
may have applied before the connection failed.

TLS verification is always on and redirects are never followed; there is no
switch for either. Timeouts are finite and capped (`Timeout(connect=5,
read=30, write=10, pool=5)` by default). The bearer token is a
`pydantic.SecretStr`: it is written only into the `Authorization` header and
never appears in reprs, logs or error messages.

## Async and the escape hatch

`AsyncAmpy3Client` mirrors the facade with an awaitable transport; resource
methods return awaitables:

```python
from pydantic import SecretStr

from ampy3_client import AsyncAmpy3Client

async with AsyncAmpy3Client("https://ampy3.example.test", SecretStr(token)) as client:
    version = await client.system.version()
```

Every registered operation is also reachable directly:

```python
result = client.execute("syncs.history", path_params={"sync_id": 7}, query={"limit": 10})
```

`python -m ampy3_client --check` prints the operation table.

## Excluded operations

The client covers exactly the operations a bearer token may reach. The other
snapshot operations are deliberately absent: the unauthenticated health probes
(`GET /health`, `GET /health/ready`, `GET /readyz`) and the session-only
families -- token management (`/api/v1/tokens`), settings/config/secrets,
integrations, source and target credential tests, and the auth lifecycle except
`GET /api/auth/me` (Plex/OIDC login and callbacks, logout, setup). The
session-only families are browser-session operations with CSRF protection,
refused to bearer callers by the server.

## Testing without a network

`ampy3_client.testing` ships `FakeTransport`, `AsyncFakeTransport`,
`RecordedTransport`, `make_response` and `make_problem`, so consumers can drive
the real executor and resources with scripted responses:

```python
from ampy3_client.testing import FakeTransport, make_response
from ampy3_client import Ampy3Client
from pydantic import SecretStr

transport = FakeTransport(
    [make_response(200, {"version": "0.1.0", "repository_url": "https://example.test"})]
)
client = Ampy3Client("https://ampy3.example.test", SecretStr("amp_test"), transport=transport)
assert client.system.version().data.version == "0.1.0"
```

## Development

Runtime transport/retry/testing primitives come from the exact-pinned
`quoin-client==0.1.0` dependency; Ampy3-owned errors, registry/executor,
operations, resources and the public facade remain in this package.

This is an independent uv project (not a workspace member of Ampy3):

```console
uv sync --group dev
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run lint-imports
uv run python -m ampy3_client --check
uv run python scripts/check_openapi_contract.py
uv run python scripts/generate_models.py   # then commit models/_generated.py
uv run python scripts/generate_models.py --check
uv run pytest -q
uv build --no-sources
uv run python scripts/check_wheel.py
```

`scripts/check_wheel.py` validates the wheel contents/metadata and that the
single sdist matches the project name/version with POSIX/pax tar headers
(GNU-style sdists are rejected). The dev scripts delegate generic codegen,
contract-check and distribution-check mechanics to the exact-pinned
`quoin-devtools` package while keeping Ampy3's paths, generator options and
required generated-model entry.

The generated models read `contracts/openapi-v1.json` from the Ampy3 repository
root; never edit `src/ampy3_client/models/_generated.py` by hand.

## Releasing

Releases use the shared Ampy3 release tag `v<version>` (the app,
`ampy3-client` and `ampy3-mcp` are released together from one tag) and are
published to PyPI with Trusted Publishing after the `pypi-ampy3-client`
environment is approved; there is no API token anywhere. The tag must match
`pyproject.toml`'s version. SemVer:
the client major tracks the API path major (1.x is `/api/v1`), minor adds
operations, patch fixes. Never delete a release -- yank it and publish a patch
(PEP 592). The changelog entry ships in the same change as the code.

## License

MIT. See [LICENSE](LICENSE).