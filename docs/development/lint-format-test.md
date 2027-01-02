# Lint, format & test

The repo uses **Ruff (lint + format), mypy, and pytest** on the backend and
**Biome** on the frontend. CI (`.github/workflows/ci.yml`) enforces
`ruff check`, `ruff format --check`, Biome, `tsc -b`, pytest (backend coverage
floor `--cov-fail-under=76`; frontend coverage gate in `web/vitest.config.ts`),
and mypy on PRs against `main`. For mypy, CI runs `--strict` on a **ratchet
list** of modules that already pass (10 modules; baseline in `pyproject.toml`
under `[tool.ampy3] mypy_ratchet`, guarded by `tests/test_ci_integrity.py`).
The rest of `app/` is not type-checked in CI yet. There are no pre-commit
hooks. `python tools/verify.py` runs the CI sequence locally.

ADR 0023 suite-health ratchets are documented in
[Test-suite health & ADR 0023 ratchets](suite-health.md): PR runtime budget,
slow-test lane, flake/quarantine policy, diff coverage, critical-module
mutation floors, invariants register, contract-surface test map and the
new-test justification gate. The global coverage floors above stay in place.

## Python - Ruff format

```bash
# Format the codebase (CI covers the same paths)
ruff format app/ tests/ scripts/ tools/ migrate.py docker/

# Verify (no changes) - useful in CI
ruff format --check app/ tests/ scripts/ tools/ migrate.py docker/
```

Line length is **100**, target version is **py315** (see `pyproject.toml`).
Ruff handles both linting and formatting.

## Python - Ruff

```bash
ruff check app/ tests/ scripts/ tools/ migrate.py docker/

# Apply auto-fixes
ruff check --fix app/ tests/ scripts/ tools/ migrate.py docker/
```

Enabled rule sets: `E, F, I, N, W, UP, B, SIM`. `F401` (unused imports) is
**intentionally ignored**.

## Python - mypy

CI runs mypy `--strict` on the ratchet list only (see the intro). To preview
exactly what CI checks:

```bash
python -m mypy --strict --follow-imports=silent \
  app/api/error_handlers.py app/core/errors.py app/core/urls.py \
  app/services/__init__.py app/services/schedule_service.py \
  app/services/sync_errors.py app/services/sync_presenters.py \
  app/core/http_middleware.py app/metrics.py app/backup.py
```

When you fix a module to pass `--strict`, add it to the CI list **and** to
`[tool.ampy3] mypy_ratchet` in `pyproject.toml`; never remove one. (Running
`mypy app/` locally checks everything and will currently report errors in
not-yet-ratcheted modules - that is expected, not a CI gate.)

`strict = true` is on. A few third-party libs (`celery.*`, `apscheduler.*`,
`celery.result`) are ignored via `[[tool.mypy.overrides]]` in `pyproject.toml`.

## Python - pytest

```bash
pytest                       # all tests (bare run works in a clean env:
                             # tests/conftest.py setdefaults the required
                             # DATABASE_* env vars and pyproject.toml sets
                             # pytest's pythonpath=["."])
pytest tests/test_db_initialization.py
pytest -k "match"            # by name pattern
pytest --co                  # collect-only, no run
```

PostgreSQL-gated tests (migrations, the Celery E2E) skip with a reason unless
`AMPY3_TEST_DATABASE_URL` is set; CI's `test`/`migration-tests` jobs set it to
the disposable `ampy3_test` service database and `tools/verify.py` provisions
the same name. `tests/postgres.py` normalizes the URL for `psycopg`/`asyncpg`
and fails closed through exact-pinned `quoin-devtools`: non-PostgreSQL schemes
are rejected without echoing credentials, and the database name must contain
`_test` unless `AMPY3_TEST_ALLOW_DESTRUCTIVE=1` explicitly acknowledges
destruction (for example a throwaway local database with another name). Never
point the tests at a live deployment database (`ampy3`).

`asyncio_mode = "auto"` is set in `pyproject.toml` - async tests don't need
`@pytest.mark.asyncio`.

Tests measured slow (above the 2.0s threshold at baseline) carry
`@pytest.mark.slow`: the PR lane runs `pytest -m "not slow"` and the nightly
workflow runs `pytest -m slow`. New tests must name the behaviour and failure
mode they protect (`Protects:` docstring in Python, `// Protects:` comment in
TS/JS); snapshot-only/mock-call-only tests are rejected by the
`tools/check_suite_health.py` gate. See [Test-suite health](suite-health.md).

## Frontend - Biome

```bash
cd web
pnpm install --frozen-lockfile
pnpm run lint                # biome check
pnpm run format              # biome format --write
pnpm run build               # tsc + vite build
pnpm run dev                 # Vite dev server on :5173
```

Biome config lives at `web/biome.json` - space indent, line width 100. The
recommended preset is on with a few rules downgraded to `warn`; the four listed
a11y rules (`noStaticElementInteractions`, `useKeyWithClickEvents`,
`useButtonType`, `noLabelWithoutControl`) are at `error` and **none are
disabled**. See `web/AGENTS.md` for the full frontend check list.

Playwright is a CI gate: `pnpm run test:e2e` runs the mocked-API responsive
suite and `pnpm run test:e2e:critical` runs the real-backend critical journey
(fresh scratch PostgreSQL database plus a loopback Valkey from
`AMPY3_E2E_VALKEY_URL` or a throwaway Docker container, provisioned by
`tools/e2e_stack.py`). CI's `e2e` job and `tools/verify.py` run both.

## Pre-commit checklist

Before opening a PR:

```bash
# Python
ruff format --check app/ tests/ scripts/ tools/ migrate.py docker/
ruff check app/ tests/ scripts/ tools/ migrate.py docker/
pytest

# Frontend
cd web && pnpm run lint && pnpm run test:coverage && pnpm run build
```

## Where to look next

- [Local setup](local-setup.md)
- [Architecture](architecture.md)
- [Implementation notes and gotchas](implementation-notes.md)
- [Test-suite health & ADR 0023 ratchets](suite-health.md)
- [Contributing](contributing.md)
