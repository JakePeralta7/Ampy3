# AGENTS.md

Guidance for AI agents working on the Ampy3 SPA (`web/`). The root
`AGENTS.md` governs the repository; this file covers the frontend toolchain.

## Commands

```bash
cd web
pnpm install --frozen-lockfile   # pnpm only (packageManager pinned in package.json; Corepack/CI)
pnpm run dev                     # Vite dev server on :5173 (proxies /api to :8000)
pnpm run typecheck               # tsc -b --pretty false
pnpm run lint                    # Biome check
pnpm run format                  # Biome format --write
pnpm run test                    # Vitest
pnpm run test:coverage           # Vitest + coverage thresholds in vitest.config.ts
pnpm run test:e2e                # Playwright responsive suite (mocked API; CI gate)
pnpm run test:e2e:320            # Playwright 320px-only responsive suite (mocked API)
pnpm run test:e2e:critical       # Playwright critical journey (real backend/PostgreSQL; CI gate)
pnpm run build                   # tsc -b && vite build
pnpm run check:tokens            # shared-token guardrail (src/)
pnpm run check:contrast          # accent contrast gate (src/accent.css)
pnpm run check:icons             # host-local icon guardrail
pnpm run check:icons:canonical   # canonical shared-UI icon check
pnpm run check:bundle            # bundle budget after build (795 KB)
pnpm run gen:api                 # regenerate src/api/schema.d.ts from contracts/openapi-v1.json
pnpm run check:api               # gen:api + git diff --exit-code src/api/schema.d.ts
```

## Layout

- `src/features/<domain>/` — feature components (explore, playlists, rules,
  integrations, settings). `src/features/integrations/` holds the
  metadata-driven connection card plumbing (`GenericConnectionCard`, shared
  draft/fields/actions) and `rendererRegistry.ts`, an immutable id → typed
  `ComponentType` composition root; integration-specific renderers live in
  subfolders (for example `dispatch/`).
- `src/hooks/` — one hook per API domain; `src/api/<resource>/` — API clients
  and the `client.ts` HTTP wrapper; `src/api/schema.d.ts` is generated.
- `src/components/{ui,layout,auth}/` — app primitives, layout wiring and route
  guards; `src/pages/` — top-level routes; `src/lib/` — shared utils/constants.
- `contracts/openapi-v1.json` — canonical committed backend OpenAPI snapshot
  exported from the repo root by `python tools/export_openapi.py` (do not
  hand-edit); `src/api/schema.d.ts` is generated from it.
- `e2e/` — Playwright mocked-API responsive suite; `e2e-critical/` —
  real-backend critical journey started by `tools/e2e_stack.py` (fresh
  PostgreSQL database, real migrations/API serving the production SPA build).
- `icons/` — Git submodule with the SVG icon set (deliberate ADR 0029
  exception); `scripts/check-icons.mjs` checks host-local icon rules.
- `gen-api/` — workspace package pinning `openapi-typescript` 7.13.0 +
  TypeScript 5.9.3 (the app runs TypeScript 7, which that generator version
  does not support).

## Conventions

- **pnpm only:** use `pnpm install --frozen-lockfile`; never add
  `package-lock.json` (git-ignored).
- **Shared UI package:** `@jakeperalta7/ui-components` is exact-pinned
  (`2.6.0`) from npm; import shared primitives/layouts from `@ui`; host-only
  icons/wiring stay under `src/components`. Update the pin deliberately and
  re-run `pnpm install`.
- **Tooling inheritance:** `tsconfig.json` extends
  `@jakeperalta7/ui-components/tooling/tsconfig.base.json` and `biome.json`
  extends `@jakeperalta7/ui-components/tooling/biome.base.json`;
  `vite.config.ts`/`vitest.config.ts` use the shipped config factories. Biome
  config is strict JSON; documented host deviations: `noUnusedVariables` error
  and `quoteStyle: "double"` (base uses single; reformat is a later wave).
- **Integration renderers:** `pages/ConnectionsSettings.tsx` resolves each
  integration card through `features/integrations/rendererRegistry.ts` and
  falls back to `GenericConnectionCard` for unknown ids (never an error). The
  registry is an immutable composition root (frozen lookup; page accepts an
  optional registry injection for tests); wire custom renderers there, not in
  the page, and keep `ConnectionsSettings.tsx` free of direct
  `features/integrations/dispatch/*` imports. The generic card is driven by
  backend `config_fields`, `capabilities` and `secrets_set` (per-declared-secret
  configured flags; test/push/retry are capability-gated, secret configured
  state and operability come from metadata, disconnect follows configured
  state), so new integrations need no frontend branch. Dispatch-specific
  wording, project/resolve-status test details and managed tasks live in the
  registered `dispatch/` renderer.
- **Generated API types:** after changing a backend route/schema, run
  `python tools/export_openapi.py` at the repo root, then `pnpm run gen:api`
  here, and commit both outputs. CI fails if either is stale.
- **Icons:** every `src/lib/icons.ts` URL must exist in `icons/`; no `.svg`
  under `src/` or `public/`; `public/` holds only `.gitkeep`.
- **Build hygiene:** delete `web/coverage/` before `pnpm run build` after a
  coverage run (Tailwind auto-content detection otherwise changes built CSS).
- **Test-suite health (ADR 0023):** coverage floors in `vitest.config.ts`
  (37/30/30/38) stay in place; new Vitest/Playwright tests need a nearby
  `// Protects: <behaviour/failure mode>` comment and a non-snapshot,
  non-mock-call-only `expect()` (`tools/check_suite_health.py` gates new
  tests). See [`docs/development/suite-health.md`](../docs/development/suite-health.md).
- No `.env` files; API auth/config is UI-owned and backend-driven.
