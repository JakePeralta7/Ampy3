# AGENTS.md

Guidance for AI agents working on `ampy3-client` (`clients/python`).

## This is an independent uv project

`clients/python` has its own `pyproject.toml`, `uv.lock` and `.venv`, exactly
like `mcp/ampy3-mcp` will. It is **not** a uv workspace member: do not add
`[tool.uv.workspace]` anywhere, and run uv commands from this directory.

## Commands

- Install: `uv sync --group dev` (Python >= 3.14).
- Lock: `uv lock` (commit `uv.lock`).
- Lint/format: `uv run ruff check .` and `uv run ruff format --check .`.
- Types: `uv run mypy src`.
- Layering: `uv run lint-imports` (contracts live in `[tool.importlinter]`).
- Registry: `uv run python -m ampy3_client --check` prints the
  operation table and validates it.
- API contract: `uv run python scripts/check_openapi_contract.py` cross-checks
  the registry against `contracts/openapi-v1.json`; the registry must equal the
  bearer-reachable operation set.
- Tests: `uv run pytest -q` (no network, no real sleeps).
- Regenerate wire models: `uv run python scripts/generate_models.py`; commit the
  result and keep `git diff --exit-code -- src/ampy3_client/models/_generated.py`
  clean. `--check` verifies freshness without rewriting.
- Build: `uv build --no-sources`, then `uv run python scripts/check_wheel.py`
  (validates the wheel and that the sdist uses POSIX/pax tar headers).

## Layout

- `src/ampy3_client/models/` -- generated wire models only (`_generated.py`
  comes from `contracts/openapi-v1.json`; never hand-edit it).
- `src/ampy3_client/errors.py` -- the error hierarchy and the single problem
  envelope parser.
- `src/ampy3_client/transport.py` -- protocols, httpx implementations, timeouts
  and base-URL normalization (the origin, never a forced `/api/v1`).
- `src/ampy3_client/retry.py` -- retry classification and backoff policy.
- `src/ampy3_client/pagination.py` -- `Page[T]` and capped iteration.
- `src/ampy3_client/registry.py` -- `Operation`, `OperationRegistry`, scope and
  pagination enums, validation and the `--check` CLI.
- `src/ampy3_client/operations.py` -- the default operation table as data (the
  bearer-reachable operations only).
- `src/ampy3_client/executor.py` -- operation resolution, request preparation,
  retry owner, typed `OperationResult`/error mapping.
- `src/ampy3_client/resources/` -- typed methods that only call
  `self._execute(operation_id, ...)`; each method is tagged with
  `@operation("<id>")` and `typed_operation_ids()` collects the tags.
- `src/ampy3_client/client.py` -- `Ampy3Client` / `AsyncAmpy3Client`.
- `src/ampy3_client/testing.py` -- fake transports and response builders for
  consumers' tests.
- `scripts/generate_models.py` -- thin adapter over
  `quoin_devtools.client` codegen/freshness helpers; reads
  `../../contracts/openapi-v1.json`, writes `models/_generated.py`.
- `scripts/check_openapi_contract.py` -- registry vs snapshot coverage,
  security reachability, path parameters and model checks, delegating generic
  OpenAPI/contract helpers to `quoin_devtools.client`/`openapi`.
- `scripts/check_wheel.py` -- thin adapter over `quoin_devtools.client`
  wheel/sdist inspection plus Ampy3's required generated-model entry and
  host CLI output.

Layering (enforced by import-linter): models at the bottom, then errors,
transport, registry, executor, pagination, resources, client. `models` never
imports the rest of the package; `pagination` may import `executor` but not the
reverse.

## Conventions

- Runtime depends on exact-pinned `quoin-client==0.1.0` (PyPI) for generic
  transport/retry/testing primitives; Ampy3-owned error taxonomy/messages,
  registry/executor/pagination semantics, operations/resources and public API
  remain in this package.
- Never import the Ampy3 server (`app`), any MCP package or another
  app's client: this client talks to a URL, never to in-process server code.
- No network and no sleeps in unit tests; use `ampy3_client.testing`.
- TLS verification is always on and redirects are always off; do not add a
  switch for either.
- The bearer token is a `pydantic.SecretStr`; never put it in a URL, repr,
  log line or error message.
- The base URL is the server origin (optionally with a deployment path
  prefix); operations carry their full `/api/v1` or `/api/auth` path.
- Keep the one-version-source rule: `version` lives in `pyproject.toml`, and
  `ampy3_client.__version__` reads the installed metadata.
- Register only operations the OpenAPI snapshot marks bearer-reachable;
  non-bearer operations (health probes and session-only families) stay out of
  the client.

## Releasing

Releases use the shared Ampy3 release tag `v<version>` (one tag releases the
app, `ampy3-client` and `ampy3-mcp` together) and are published to PyPI with
Trusted Publishing after the `pypi-ampy3-client` environment is approved; there
is no API token anywhere. The workflow is
`.github/workflows/publish-ampy3-client.yml`: it gates on the reusable
`ci.yml`, verifies the shared version files agree (`python tools/bump_version.py
check`), rebuilds the wheel and sdist from the tag (`uv build --no-sources`),
checks the `v`-stripped tag against `pyproject.toml`'s `version` and the
distribution contents (including POSIX/pax sdist headers), uploads the
artifact, and publishes it from an environment-protected job that never checks
out source. The tag must match `pyproject.toml`'s `version`. SemVer: the client
major equals the API path major, minor adds operations, patch fixes. Never
delete a release -- yank it and publish a patch (PEP 592). The changelog entry
ships in the same change as the code.