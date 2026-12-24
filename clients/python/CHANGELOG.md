# Changelog

All notable changes to `ampy3-client` are documented here. The format follows
Keep a Changelog and the project uses SemVer, with the client major tracking
the Ampy3 API path major.

## [Unreleased]

### Changed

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