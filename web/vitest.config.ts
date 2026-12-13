import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const uiSource = fileURLToPath(new URL("./ui-components/src", import.meta.url));

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: [
      { find: /^@ui$/, replacement: `${uiSource}/index.ts` },
      { find: /^@ui\//, replacement: `${uiSource}/` },
    ],
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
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
});
