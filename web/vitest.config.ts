import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { createHostVitestConfig } from "./ui-components/tooling/vitest.mjs";

// Shared-UI resolve shape mirrors vite.config.ts via the ui-components
// fragment: regex @ui alias, and peerDedupe: false because this config
// (like the previous hand-rolled one) defines only the @ui alias.
// Fragment defaults that differ from the previous config are pinned back
// explicitly in the test overrides: restoreMocks/clearMocks were unset
// here (Vitest defaults false), so they stay false rather than adopting
// the fragment defaults. react() returns a plugin array, hence the
// spread (see vite.config.ts).
export default defineConfig(
  createHostVitestConfig({
    plugins: [...react()],
    aliasStyle: "regex",
    peerDedupe: false,
    test: {
      globals: true,
      restoreMocks: false,
      clearMocks: false,
      coverage: {
        provider: "v8",
        // App sources only: the shared UI submodule is covered by its own
        // suite (run separately in CI), and test scaffolding is not product code.
        include: ["src/**/*.{ts,tsx}"],
        exclude: ["src/**/*.test.{ts,tsx}", "src/test/**"],
        // Measured baseline (2026-12-13, app sources only): statements 38.45%,
        // branches 31.03%, functions 31.81%, lines 39.68%. Floors sit just
        // below measured so coverage can only ratchet up, mirroring the
        // backend --cov-fail-under gate in CI.
        thresholds: {
          statements: 37,
          branches: 30,
          functions: 30,
          lines: 38,
        },
      },
    },
  }),
);
