# Changelog

All notable changes to `ampy3-mcp` are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Dev tooling now uses the exact-pinned `quoin-devtools==0.1.0` dev
  dependency from PyPI (zero core runtime dependencies; `uv.lock` refreshed, no
  path sources): `scripts/check_wheel.py` delegates generic wheel
  name/metadata/required-entry/forbidden-entry inspection to
  `quoin_devtools.client` while staying wheel-only (`check_sdist=False`) and
  preserving Ampy3's project/dist paths, `ampy3-mcp` package identity
  (`ampy3_mcp/__init__.py`, `ampy3_mcp/py.typed`, `ampy3_mcp/server.py`),
  `Requires-Python` metadata check, `wheel check failed:` stderr prefix,
  `wheel OK: <name> (<n> entries)` stdout line and exit codes. Delegated
  diagnostics now use the shared wording (`missing wheel entries`,
  `forbidden wheel entries`, `METADATA Name`/`Version`/`Requires-Python`); the
  shared default forbidden policy is broader than the old regex (also rejects
  tool cache dirs, `pyproject.toml` and `.coverage*`, and matches
  `.env`/`.venv`/`uv.lock` as path segments/names rather than arbitrary
  substrings). The publish workflow installs the exact pin before version
  checks, syncs the locked dev environment and builds/inspects the wheel
  before the image build.
- Build tooling upgraded to uv CLI 0.14.0 and `uv_build` 0.14.x, producing
  pax source distributions with POSIX tar headers (PyPI's GNU-tar
  deprecation); the Dockerfile uv stage uses the uv 0.14.0 index digest.

## [0.1.0] - 2026-12-24

### Added

- Standalone stdio MCP server over the published `ampy3-client==0.1.0` from
  PyPI.
- 28 read tools and 16 write tools across system, auth, playlists, Explore,
  syncs, schedules, match rules, targets, sources and audit domains.
- Environment-only settings (`AMPY3_URL`, `AMPY3_API_TOKEN` as `SecretStr`,
  `AMPY3_TIMEOUT`, `AMPY3_READ_ONLY` defaulting to true, `AMPY3_MAX_ROWS`).
- Read-only enforcement at registration and at the client seam, tool
  annotations, `confirm=true` for destructive tools, RFC 9457 coded error
  mapping, secret redaction and correlation ids.
- Golden tool-surface and error-code snapshots, network-free unit tests and an
  opt-in live integration suite.
- Digest-pinned non-root Dockerfile and a tag/operator-gated GHCR workflow
  publishing `ghcr.io/jakeperalta7/ampy3-mcp` (`0.1.0`, `latest` and `sha-*`
  tags).
