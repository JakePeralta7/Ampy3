# Test-suite health & ADR 0023 ratchets

Ampy3 follows the ecosystem policy in hub ADR 0023
(`docs/decisions/0023-test-suite-right-sizing.md` in the master hub): tests
earn their place by confidence per CI minute, not by count. This page records
the reproducible baseline and the enforced ratchets. Thresholds live in
`[tool.ampy3.suite_health]` in `pyproject.toml`; registers live under
`tests/suite_health/`; the checker is `tools/check_suite_health.py`.

## Baseline (fixed commit `ef39658`, measured 2027-01-01/02)

The environment was the locked Python 3.15 venv (`.venv`, `uv sync --frozen
--extra dev`). Node/pnpm were not installed in this worktree; frontend numbers
below are the committed baseline from `web/vitest.config.ts` plus a static
inventory, and remain measured by `pnpm run test:coverage` in CI.

### Counts by layer

| Layer | Baseline count | Evidence / command |
| --- | --- | --- |
| Backend pytest | 126 test modules; 2764 tests collected (2738 passed, 26 PostgreSQL-gated skipped) | `uv run --frozen --extra dev pytest --collect-only -q` / baseline run |
| Backend runtime | 74.81s wall (full suite, local baseline) | `uv run --frozen --extra dev python -m pytest --tb=short -q --durations=40` |
| Web Vitest | 71 test files; 529 tests | `cd web && pnpm run test:coverage` (CI); static file count in this worktree |
| Web mocked Playwright | `web/e2e/responsive-320.spec.ts` over desktop + mobile-320 projects | `pnpm run test:e2e` |
| Web real-backend Playwright | `web/e2e-critical/critical-journey.spec.ts` | `pnpm run test:e2e:critical` |
| Client pytest | 14 test modules | `cd clients/python && uv run pytest -q` |
| MCP pytest | 12 test modules | `cd mcp/ampy3-mcp && uv run pytest -q` |

### Slowest backend tests at baseline

Full baseline run (`--durations=40`, call/teardown time):

| Test | Seconds |
| --- | --- |
| `tests/test_target_registry.py::test_importing_services_registers_all_targets` | 4.52 |
| `tests/test_dispatch_worker_hook.py::test_worker_bootstrap_registers_dispatch_tasks_from_celery_entrypoint` | 3.76 |
| `tests/test_log_redaction.py::test_redaction_ownership_is_thin_host_policy_over_quoin_web` | 3.47 |
| `tests/test_architecture_layers.py::test_services_import_without_celery` | 2.77 |
| `tests/test_lidarr_integration.py::test_preview_slow_cache_is_bounded_and_fail_open` | 2.60 |
| `tests/test_node_registry_contract.py::test_match_rules_fallback_tables_match_the_registry` | 2.37 |
| `tests/test_lidarr_integration.py::test_base_url_change_resets_history_and_re_adds_on_new_server` | 1.79 |

These seven tests are marked `@pytest.mark.slow` and excluded from the PR
pytest lane (`-m "not slow"`). They run in `.github/workflows/nightly.yml`
(`slow-lane` job). After the change, the slow lane ran 7 passed in 24.12s
wall; the PR lane ran 2743 passed, 26 skipped, 7 deselected with 85.03%
coverage (JUnit testcase-time sum 85-105s across loaded-host runs; wall
120-128s; budget 180s). The baseline counts table above is the fixed
`ef39658` collection (slow-marked tests included); the post-change PR-lane
numbers include the suite-health tests added with this change, so the
totals differ.

### Coverage

| Scope | Baseline | Floor (unchanged) |
| --- | --- | --- |
| Backend `app/` statements | 85.03% (19020 statements, 2848 missed) | **76%** (`--cov-fail-under=76` in CI/verify) |
| Backend critical modules (`app/auth/csrf.py`, `app/services/crypto.py`, `app/auth/tokens.py`, `app/core/urls.py`, `app/core/trusted_proxies.py`) | 95% / 94% / 97% / 93% / 98% | global floor only |
| Web statements / branches / functions / lines | 38.45% / 31.03% / 31.81% / 39.68% (committed 2026-12-13 baseline in `web/vitest.config.ts`) | **37 / 30 / 30 / 38** |

The global coverage floors were kept unchanged. New code is additionally
governed by diff coverage (below), not by raising/lowering the global floors.

### Mutation score on critical modules

Measured with `mutmut==3.10.0` (optional `mutation` extra) at `ef39658`:

```bash
uv sync --frozen --extra dev --extra mutation
uv run --frozen --extra dev --extra mutation mutmut run --max-children 4
uv run --frozen --extra dev --extra mutation python tools/check_suite_health.py mutation
```

| Critical module | Mutants | Killed | Survived | No tests | Score | Floor |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `app/auth/csrf.py` | 172 | 122 | 50 | 0 | 70.9% | **70** |
| `app/auth/tokens.py` | 167 | 123 | 44 | 0 | 73.7% | **73** |
| `app/core/trusted_proxies.py` | 74 | 54 | 18 | 2 | 73.0% | **72** |
| `app/core/urls.py` | 79 | 54 | 25 | 0 | 68.4% | **68** |
| `app/services/crypto.py` | 209 | 88 | 102 | 19 | 42.1% | **42** |

Score follows mutmut's badge formula `(killed + timeout) / (total - skipped)`;
`no_tests` mutants stay in the denominator. Floors sit just below the
measured baseline. `app/services/crypto.py` has the largest gap (many
error/alias branches and 19 no-tests mutants); improving it is follow-up
work, not a reason to lower the floor. The weekly `mutation` job in
`.github/workflows/nightly.yml` re-runs the floor check.

### Flake history

Checked the last 30 CI runs via GitHub's public Actions API
(`/repos/JakePeralta7/Ampy3/actions/workflows/ci.yml/runs?per_page=30`):
12 success, 15 failure, 3 cancelled, **0 rerun attempts**; no failing job was
re-run without a code change, so no CI flake was observed in this window. The
failures were code/dependency failures on `main`/Dependabot commits followed
by fixes, not reruns. The quarantine register is empty.

Reproduce when `gh` is available:
`gh run list --workflow=ci.yml --limit 30 --json databaseId,event,headSha,conclusion,attempt,createdAt`.

## Enforced ratchets

| Ratchet | Threshold / policy | Enforced by |
| --- | --- | --- |
| PR runtime budget | **180.0s** backend PR lane (JUnit testcase-time sum; baseline normal ~50-75s, 120s on loaded host) | `check_suite_health.py runtime` inside `pr-gate` |
| Slow lane | Tests measured **> 2.0s** move to `@pytest.mark.slow`; CI/verify exclude `-m "not slow"`, nightly runs `-m slow`. The runtime gate fails any unmarked testcase over **10.0s** (shared-runner noise headroom; baseline tests >=1.5s were proactively marked slow so the PR lane stays well below it) | pytest markers + `pr-gate` + nightly `slow-lane` |
| Flake budget / quarantine | Zero new flaky tests. Every entry in `tests/suite_health/quarantine.json` needs a named owner, ISO expiry date, reason, and `@pytest.mark.quarantine` on the test; expired entries fail. | `check_suite_health.py registers` + `tests/test_suite_health.py` |
| Diff coverage | **80%** of changed executable `app/**/*.py` lines (from `--cov-report=json`); files missing from coverage count as uncovered; no changed executable lines is an explicit pass | `pr-gate diff-coverage` in CI/verify |
| Mutation floors | Per-module floors above on 5 critical modules | `check_suite_health.py mutation` + weekly nightly job |
| Invariants register | 12 properties across authorization, authentication, secret storage, data integrity, backup/restore, retention/redaction, idempotency/concurrency and offline-queue durability, each naming a real proving test | `tests/suite_health/invariants.json` + `registers` |
| Contract surface map | 80 OpenAPI operations, 44 MCP tools, 38 client exports, 3 dashboard events + 3 WebSocket paths = 168 entries; exact match; every entry names an existing test node | `tests/suite_health/contract_surfaces.json` + `registers` |
| New-test justification | New Python tests need a `Protects:` docstring plus an observable assertion; new TS/JS tests need a nearby `// Protects:` comment plus an `expect()` that is not snapshot-only/mock-call-only | `pr-gate new-test-justification` |
| Soft test-count ceiling | 3200 (PR JUnit testcases; warning only, never a KPI) | `pr-gate runtime` warning |

### Invariants register

`tests/suite_health/invariants.json` names one or more cheapest-layer proving
tests per invariant. Current coverage includes: unconfigured startup gate;
owner-scoped reads; signed CSRF double-submit; session revocation preserving
schedules; encrypted tokens at rest; wrapped master key fail-closed; atomic
secret-key rotation; fresh migration schema == ORM; real PostgreSQL
backup/restore round-trip; log/error redaction and retention pruning;
idempotent sync trigger with broker-failure rollback; durable Dispatch outbox
with bounded retry/backoff.

Keep-list coverage (ADR 0023): authentication/authorization/CSRF/OIDC,
migrations, backup/restore, retention/redaction, realtime dashboard,
idempotency/concurrency, public OpenAPI/MCP/client contracts and critical
journey E2E stay in the suite. No existing test was deleted in the AMPY3-3
baseline change; the AMPY3-4 consolidation below records its own evidence.

### AMPY3-4 consolidation evidence (2027-01-02)

Re-measured after the low-severity efficiency pass: **125 backend test
modules; 2770 tests collected**. Thresholds, floors, the 12 invariants and
the 168 contract-surface entries are unchanged; `registers` still passes.

Retired after two-part evidence (coverage delta + break probes; raw logs in
the task worktree `evidence/`):

- `tests/test_dispatch_reconcile_characterization.py` (6 whole-run snapshot
  tests): `test_dispatch_reconcile.py` + `test_dispatch_reconcile_collaborators.py`
  cover the identical `app/core/integrations/dispatch` executable-line set
  (1301 statements / 205 missed before and after; 86 -> 80 passed) and fail
  break probes for each snapshot scenario (create, update, resolve,
  external-close, subtask create, cooldown flapping). Behavioral tests remain
  the canonical coverage.
- `tests/test_settings_secret_key.py` (3 trivial pydantic construction
  checks): default/ignored-env coverage already lives in
  `tests/test_settings_runtime_ui.py`, which fails a mutated `secret_key`
  default break probe.
- Duplicate `test_readiness_timeout_default_is_two_seconds` in
  `tests/test_health.py`: `tests/test_readiness.py::test_default_timeout_is_two_seconds`
  remains and fails a mutated `READY_TIMEOUT_SECONDS` break probe.

Consolidated without test loss: the mirrored Plex/Jellyfin playlist-update
fakes in `tests/test_task8_transport.py` now share one mixin (both per-target
test suites stay; multiset-diff break probes fail for both).

Deferred with rationale (see task handoff): `restoreMocks`/`clearMocks` web
config (no Node/pnpm in the task worktree to measure safely), web
`client.test.ts` fetch-stub vs MSW overlap, fragile pinned-hash/source-page
items, and the nightly live MCP/DISPATCH lane. CI now runs PostgreSQL-gated
tests only once, inside the `test` job (the duplicate `migration-tests` job
and its `verify.py` mirror were removed, with a parity guard); the fake-clock
timing tests replace wall-clock sleeps/assertions in the cited suites.
`test_preview_slow_cache_is_bounded_and_fail_open` no longer needs
`@pytest.mark.slow`: the event barrier runs it in 0.58s (was 2.60s at
baseline), so the PR lane now includes it and the nightly slow lane has six
tests.

### Contract surface vs tests

`tests/suite_health/contract_surfaces.json` is compared against the live
public surfaces on every `registers` check:

- OpenAPI: `contracts/openapi-v1.json` operations (`METHOD /path`).
- MCP tools: `ToolSpec` names parsed from
  `mcp/ampy3-mcp/src/ampy3_mcp/operations.py`.
- Client exports: `__all__` parsed from
  `clients/python/src/ampy3_client/__init__.py`.
- Events/WebSockets: `DASHBOARD_*_TYPE` constants in
  `app/services/dashboard_protocol.py` and `@router.websocket` paths in
  `app/api/websocket.py`.

A new route, tool, export, event or WebSocket without a map entry fails
`registers` (and therefore `tests/test_suite_health.py`).

### New-test justification gate

`pr-gate` inspects added test functions/specs against the base ref
(`AMPY3_DIFF_BASE`, falling back to `origin/main`; the all-zero SHA GitHub
sends for tag/new-ref pushes is treated as absent so release gates fall back
to `origin/main`, while a genuinely missing ref still fails closed):

- Python: every newly added `test_*` function needs a docstring containing
  `Protects: <behaviour/failure mode>` and an observable assertion (`assert`,
  `pytest.raises`/`warns`, `unittest` asserts, etc.). A test whose body only
  calls mock assertions (`mock.assert_called...`) fails.
- TypeScript/JS: every newly added `it`/`test` block needs a nearby
  `// Protects: <behaviour/failure mode>` comment and an `expect()`; an
  `expect()` set consisting only of snapshots / mock-call matchers fails.

Reviewers still reject tautologies, framework-behaviour tests and
mock-graph tests per ADR 0023; the gate is the automated floor, not a
replacement for review.

## Running the checks

```bash
# Fast register validation (also runs inside pytest as tests/test_suite_health.py)
uv run --frozen --extra dev python tools/check_suite_health.py registers

# Full backend PR lane as CI/verify runs it
uv run --frozen --extra dev python -m pytest --tb=short -q -m "not slow" \
  --cov=app --cov-fail-under=76 \
  --cov-report=json:.suite-health/coverage.json \
  --junitxml=.suite-health/pytest.xml
uv run --frozen --extra dev python tools/check_suite_health.py pr-gate \
  --junit .suite-health/pytest.xml --coverage-json .suite-health/coverage.json

# Nightly slow lane
uv run --frozen --extra dev python -m pytest --tb=short -q -m slow

# Weekly critical-module mutation floors
uv sync --frozen --extra dev --extra mutation
uv run --frozen --extra dev --extra mutation mutmut run --max-children 4
uv run --frozen --extra dev --extra mutation python tools/check_suite_health.py mutation

# Frontend floors (unchanged)
cd web && pnpm install --frozen-lockfile && pnpm run test:coverage
```

`tools/verify.py` mirrors the CI `test` job steps exactly (including the
`Pytest` and `Suite-health ratchets` steps); `tests/test_ci_parity.py` guards
that parity. `tests/test_suite_health.py` exercises red paths: missing route
map entries, expired/ownerless quarantine, over-budget/slow JUnit, diff
coverage below floor, unjustified/mock-only new tests, and below-floor or
missing mutation results.

## Revisit triggers

Per ADR 0023: an escaped regression traceable to a removed test; runtime or
flake not improving; mutation tooling unavailable (use documented review
evidence and keep the manual floor check); a shared-library major release; or
a new test stack. When the backend PR suite grows, raise the mutation floors
after cleanup and re-baseline the runtime budget from the new measured
baseline — never lower the global coverage floors or remove a keep-list test
without an equivalent replacement green.
