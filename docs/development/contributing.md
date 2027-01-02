# Contributing

Thanks for taking the time to improve Ampy3. The repo is a small, focused project — please keep contributions aligned with the existing patterns.

## Code of conduct

Be kind, assume good faith, and keep technical disagreement focused on the code. There is no formal CoC file in this repo; the standard open-source norms apply.

## Branching

- Fork or branch from `main`
- Use a short, descriptive branch name: `fix/plex-timeout`, `feat/jellyfin-playlists`, `docs/auth-flow`
- One logical change per branch — easier to review, easier to revert

## Commit messages

This repo doesn't enforce a convention. Recommended:

```
<scope>: <imperative summary>

<body explaining why, not what>
```

`<scope>` is usually the affected module (`worker`, `auth`, `docs`, `infra`, …). Keep the summary under ~70 chars.

## Coding conventions

These are baked into the existing code — please follow them.

- **Python 3.15**, line length 100, Ruff (lint + format); mypy `--strict` is CI-enforced on a ratchet list of modules (see [Lint, format & test](lint-format-test.md)) — when you fix a module to pass, add it to the list.
- **Async in FastAPI routes**, **sync in Celery tasks**. Don't mix.
- **Type hints everywhere** — `pyproject.toml` sets mypy `strict = true`; CI enforces it on the ratchet-listed modules.
- **Pydantic** for all request/response shapes — see `app/schemas/`.
- **SQLAlchemy 2.0** `mapped_column` / `Mapped[...]` style — see `app/models.py`.
- **Registry pattern** for sources, targets, nodes, and explore providers — see [Sources and targets](../guides/sources-and-targets.md).
- **No comments** unless they explain something non-obvious. The code should read like prose.
- **`F401` is intentionally ignored** — don't fight it for new modules. If you genuinely don't need an import, remove it; otherwise leave the `# noqa: F401`.

## Secrets

**Never commit secrets.** This includes:

- Plex tokens (`plex_token`, `owner_plex_token`)
- `SECRET_KEY` values
- YouTube Music auth JSON (`ytmusic_auth` in the `config` table)
- Database passwords, even for dev

If you accidentally commit one, rotate it immediately and use `git filter-repo` or BFG to scrub history — don't just amend.

## Pull request workflow

1. Open a PR against `main`
2. CI runs (lint + tests) — if it doesn't pass, the PR isn't mergeable
3. Request review from a maintainer
4. Squash-merge once approved

PR description should answer:

- **What** does this change?
- **Why** is it needed? (link the issue if there is one)
- **How** did you test it? (commands run, screenshots for UI changes)
- Any **breaking changes** or follow-ups?

## Testing

- Add or update tests for any behavioural change
- Don't add tests for cosmetic refactors
- Shared fixtures live in `tests/conftest.py` (async `session`/`session_factory`, sync `sync_db_factory`); a bare `pytest` from the repo root works in a clean environment — conftest `setdefault`s the required `DATABASE_*` env vars and `pyproject.toml` sets pytest's `pythonpath`
- Async tests don't need `@pytest.mark.asyncio` — `asyncio_mode = "auto"`
- Follow ADR 0023 (see [Test-suite health](suite-health.md)): every new test names the behaviour and failure mode it protects (`Protects:` Python docstring / `// Protects:` TS comment), snapshot-only and mock-call-only tests are rejected, and any quarantine entry needs an owner, expiry and `@pytest.mark.quarantine`. Keep authentication, migrations, backup/restore, retention/redaction, realtime, idempotency and public-contract coverage; add a contract-map entry when you add a route, MCP tool, client export or event.

## Adding a registry plugin

If you're adding a new source, target, explore provider, or node:

1. Subclass the corresponding ABC.
2. Decorate with the appropriate `@register_*` decorator.
3. Drop the module (or a package) into the domain directory (`app/core/targets/`, `app/core/sources/`, …) — the package `__init__` runs `autoload()`, which recursively imports every submodule at startup, so no manual import wiring is needed.
4. Document the new plugin in the relevant guide page.

## Dependency updates (Dependabot)

`.github/dependabot.yml` watches the **uv** ecosystem (plus npm, docker, and GitHub Actions) weekly. Dependabot updates `uv.lock`, but it does **not** regenerate the exported hashed lockfiles — after merging a uv PR, re-export them (see the `uv export` commands in `AGENTS.md`) and commit `requirements.lock`/`requirements-dev.lock` in the same change, or the lockfile CI job will fail.

## Documentation

If your change adds a user-facing feature or changes behaviour:

- Update the relevant page under `docs/guides/` or `docs/operations/`.
- If you added a public Python API, add a docstring — `mkdocstrings` will pull it into the reference section automatically.

To preview docs locally:

```bash
pip install -e ".[docs]"
mkdocs serve
```

## Release process

The app, `ampy3-client` and `ampy3-mcp` share one release version. Releases are tag-driven:

1. Bump the version with `python tools/bump_version.py patch` (or `minor`/`major`, or an explicit `X.Y.Z`) to a version higher than every existing release tag (`v0.1.0` already exists, so the next unified release starts at a bumped version such as `0.1.1` or `0.2.0`). It updates all five version files (`pyproject.toml`, `app/__init__.py`, `web/package.json`, `clients/python/pyproject.toml`, `mcp/ampy3-mcp/pyproject.toml`) and mcp's exact `ampy3-client==<version>` pin via the exact-pinned `quoin-devtools` versioning helper (Ampy3 keeps the target map and strict `X.Y.Z` rule); commit the bump.
2. Verify every location agrees with `python tools/bump_version.py check`.
3. Run `uv lock` in the root, `clients/python` and `mcp/ampy3-mcp`, regenerate the root `requirements.lock`/`requirements-dev.lock` exports, refresh `contracts/openapi-v1.json` with `python tools/export_openapi.py` (and run `pnpm run gen:api` in `web/` only if generated types change), and commit the refreshed files.
4. Tag the commit `vX.Y.Z`, then push the commit and tag.
5. CI must pass before the release workflows publish. One `vX.Y.Z` tag triggers all three: `release.yml` verifies the tag matches `pyproject.toml`, pushes the single `ghcr.io/jakeperalta7/ampy3` image (used by both `web` and `worker`) and creates a GitHub Release; `publish-ampy3-client.yml` publishes `ampy3-client` to PyPI after `pypi-ampy3-client` approval; `publish-ampy3-mcp.yml` waits for that exact client version on PyPI, builds and inspects the local wheel with the locked dev environment, then publishes `ghcr.io/jakeperalta7/ampy3-mcp` after `ghcr-ampy3-mcp` approval. The old separate per-component tag prefixes are retired for future releases.

## Where to look next

- [Local setup](local-setup.md)
- [Architecture](architecture.md)
- [Lint, format & test](lint-format-test.md)