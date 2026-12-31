# AGENTS.md

Guidance for AI agents working on `ampy3-mcp` (`mcp/ampy3-mcp`).

## This is an independent uv project

`mcp/ampy3-mcp` has its own `pyproject.toml`, `uv.lock` and `.venv`, exactly
like `clients/python`. It is **not** a uv workspace member: do not add
`[tool.uv.workspace]` anywhere, and run uv commands from this directory. Its
exact `ampy3-client` pin (matching the shared release version) resolves from
PyPI (no path source).

## Commands

- Install: `uv sync --group dev` (Python >= 3.14).
- Lock: `uv lock` (commit `uv.lock`).
- Lint/format: `uv run ruff check .` and `uv run ruff format --check .`.
- Types: `uv run mypy src`.
- Tests: `uv run pytest -q` (no network, no real sleeps).
- Build: `uv build --no-sources`, then `uv run python scripts/check_wheel.py`
  (validates the wheel shape, metadata and required entries; shared inspection
  comes from the exact-pinned `quoin-devtools` dev dependency).
- Run: `uv run python -m ampy3_mcp` with `AMPY3_URL` and `AMPY3_API_TOKEN`.
- Integration tier (live, opt-in): `AMPY3_INTEGRATION=1 AMPY3_TEST_URL=... AMPY3_TEST_TOKEN=... uv run pytest -q -m integration`;
  the write round-trip additionally requires `AMPY3_READ_ONLY=false`.
- Build the image from the project directory (dependencies come from PyPI):
  `docker build -t ampy3-mcp:dev mcp/ampy3-mcp` (or `cd mcp/ampy3-mcp && docker build -t ampy3-mcp:dev .`)

## Layout / architecture

- `src/ampy3_mcp/runtime.py` -- the single `MCPServer`, the injected guarded
  client, the `ContextVar` correlation id, tool annotations
  (`READ_ONLY`, `WRITE_SAFE`, `WRITE_DESTRUCTIVE`), `Ampy3McpError`, the
  status-code table, `require_confirm`, the read-only flag, log-safe argument
  helpers and the `ampy3_errors` decorator. Helpers import runtime; it imports
  no helpers.
- `src/ampy3_mcp/guards.py` -- `ReadOnlyGuard`, the client-seam proxy that
  refuses unsafe operations while read-only.
- `src/ampy3_mcp/redaction.py` -- secret redaction for messages and logs.
- `src/ampy3_mcp/operations.py` -- the tool table as data (`ToolSpec`:
  name, operation id, annotation, confirm, summary) plus `validate()`.
- `src/ampy3_mcp/results.py` -- `ListResult`, `DeletedResult`,
  `SuccessResult` TypedDicts and JSON conversion.
- `src/ampy3_mcp/schema.py` -- shared `Annotated` argument aliases.
- `src/ampy3_mcp/tools/` -- one module per domain plus `_shared.py`
  (`execute`, `one`, `payload`, `paged`, `write`, `deleted`, `success`).
  Read tools register at import; `register_writes()` is the only write entry
  point. **Never** call write registration at module import time and never copy
  the read-only flag into a helper module.
- `src/ampy3_mcp/server.py` -- `load_settings(env)` -> `Settings` ->
  `create_client` -> stderr logging -> `register_helpers(read_only)` ->
  `mcp.run(transport="stdio")`. `api_token` is a `SecretStr` with
  `repr=False`.
- `scripts/check_wheel.py` -- wheel-only shape/metadata gate after a build;
  thin adapter over `quoin_devtools.client` distribution helpers while keeping
  Ampy3's package/server entry list and CLI output.

## Tool conventions

- Every tool maps to exactly one operation in the `ampy3-client` registry;
  add it to `operations.py` and the matching domain module together.
- Every tool has annotations: `READ_ONLY` for reads, `WRITE_SAFE` for
  non-destructive writes, `WRITE_DESTRUCTIVE` for deletes and similar.
- Destructive tools take `confirm: Confirm = False` and call
  `runtime.require_confirm(confirm, "<tool>")` before touching the client.
- Use explicit keyword arguments, not `**kwargs`: the SDK renders `**kwargs`
  as one unusable string parameter.
- Tool docstrings are one line; parameter descriptions come from `schema.py`.
- Never log API tokens or request bodies. `runtime._safe_args` redacts by
  parameter name (`SENSITIVE_KEY` in `redaction.py`).

## Error handling

- Decorate every `do_*` helper with `@runtime.ampy3_errors`.
- Raise `runtime.Ampy3McpError(code, message)` for anticipated failures.
  Codes: `INVALID_INPUT`, `AUTH_FAILED`, `FORBIDDEN`, `NOT_FOUND`,
  `CONFLICT`, `RATE_LIMITED`, `UPSTREAM_ERROR`, `HTTP_ERROR`, `READ_ONLY`,
  `CONFIRMATION_REQUIRED`, `CONFIG_ERROR`, `INTERNAL_ERROR`.
- The decorator sets and resets the correlation id, logs safe arguments and
  redacts credentials. A plain `RuntimeError` reaches the model as a generic
  error, so never raise one from a helper.

## Config / env conventions

- `.env.example` is the canonical list. `load_settings(env)` accepts a mapping
  so tests do not monkeypatch `os.environ`.
- Required: `AMPY3_URL` + `AMPY3_API_TOKEN`. Optional: `AMPY3_TIMEOUT` (30),
  `AMPY3_READ_ONLY` (true), `AMPY3_MAX_ROWS` (100).
- Booleans accept `true/false/1/0/yes/no/on/off`; invalid values abort startup
  naming the variable.
- No database environment, no `import app`, no session cookies: bearer only.

## Testing rules

- No network calls in unit tests. Use the real `Ampy3Client` with
  `ampy3_client.testing.FakeTransport` (and `make_response`/`make_problem`).
- `tests/test_golden_parity.py` pins the tool surface
  (`tests/golden/tools.json`) and the status -> error code table
  (`tests/golden/error_codes.json`). Both are deterministic (sorted keys, no
  timestamps). Regenerate `tools.json` only after an intentional tool-surface
  change: `python tests/test_golden_parity.py`.
- `tests/test_excluded_endpoints.py` is the table test that no tool can reach
  a forbidden endpoint family.
- Read-only registration is asserted in a subprocess so an earlier test that
  registered writes cannot mask it.

## Releasing

`ampy3-client` is consumed at the exact published PyPI pin matching the shared
release version. The GHCR workflow uses the shared Ampy3 release tag
(`v<version>`, which releases the app, client and MCP together) and is
operator-gated (`ghcr-ampy3-mcp` environment). It verifies the shared version
files agree (`python tools/bump_version.py check`), waits for
`ampy3-client==<version>` to be available on PyPI before the Docker build (the
client publish is separately approved), builds and inspects the local wheel
through the locked dev environment, and publishes
`ghcr.io/jakeperalta7/ampy3-mcp`. The version lives in `pyproject.toml`;
`__version__` reads the installed metadata. Never add an mcp-gateway catalog
entry without a real published digest (ADR 0005).
