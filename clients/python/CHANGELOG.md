# Changelog

All notable changes to `ampy3-client` are documented here. The format follows
Keep a Changelog and the project uses SemVer, with the client major tracking
the Ampy3 API path major.

## [Unreleased]

### Changed

- Adopt the shared `quoin-client==0.1.0` PyPI runtime dependency for generic
  HTTP transport/retry/testing primitives (bounded httpx transports with TLS
  verification always on, redirects off, `trust_env` off, no cookie replay, and
  bounded response reads; retry/status constants; fake transports). Ampy3 keeps
  its own error taxonomy/messages, registry, executor, pagination, operation
  table, typed resources, client facade, generated models and contract/codegen
  scripts. Ampy3-owned request/response type identity and 429-only
  `Retry-After` semantics are preserved. Oversized responses from quoin
  transports now map to a non-retryable `ProtocolError` in both sync and async
  execution.

- Development scripts now use the exact-pinned dev dependency
  `quoin-devtools==0.1.0` (PyPI, zero core runtime dependencies; `uv.lock`
  refreshed): `scripts/generate_models.py` delegates deterministic generator
  command construction, isolated ruff formatting/lint fixing, `__all__`
  export, generated-file freshness checking and the `--output` CLI to
  `quoin_devtools.client` while preserving the pinned
  `datamodel-code-generator` options and model export policy, and adds a
  `--check` flag that verifies freshness without rewriting;
  `scripts/check_openapi_contract.py` delegates schema/ref/path-parameter/
  bearer-reachability/request-response/generated-model checks to
  `quoin_devtools.client` and operation iteration to `quoin_devtools.openapi`
  while preserving the Ampy3 operation registry, model-none policy and exact
  operator report layout/counts; delegated diagnostics now use package
  "contract" wording (`not declared in the contract operation`,
  `has no schema in the contract`, `contract schema does not`) instead of the
  earlier "snapshot" wording; `scripts/check_wheel.py` delegates wheel/sdist
  metadata, contents, filename and POSIX/pax tar-header checks to
  `quoin_devtools.client` while preserving Ampy3's project/dist paths,
  required generated-model entry and exact CLI output/exit code. Generated
  wire models are unchanged; the documented script dev requirements and
  `publish-ampy3-client.yml` inspection environment now ensure
  `quoin-devtools` is installed.
- Build backend upgraded to `uv_build` 0.14.x, producing pax source
  distributions with POSIX tar headers (PyPI's GNU-tar deprecation);
  `scripts/check_wheel.py` now validates the sdist name and headers too.
- Dev generator `datamodel-code-generator` bumped to 0.115.0; wire models are
  regenerated, and the generator script's isolated ruff pass now uses the
  Python 3.14 target and applies its safe/unsafe fixes so output stays lint-clean.

## [0.1.0] - 2026-12-24

### Added

- Initial `ampy3-client` package (`ampy3_client`) for Ampy3's bearer-token API:
  synchronous and asynchronous client facades, typed resources, and the
  `execute()` escape hatch.
- Generated pydantic wire models from the committed OpenAPI snapshot, with a
  deterministic generation script and a CI freshness gate.
- Declarative operation registry covering exactly the bearer-reachable
  operations (44 at release), validated by `--check` and cross-checked against
  the snapshot by `scripts/check_openapi_contract.py`.
- httpx transport protocols with TLS verification always on, redirects always
  off, bounded timeouts and an origin-based base URL that keeps `/api/v1` and
  `/api/auth` reachable.
- RFC 9457 problem-envelope error hierarchy (`code`, `detail`, `request_id`,
  field `errors`), safe-method retries with `Retry-After`, pagination helpers
  and network-free test doubles in `ampy3_client.testing`.