import { fileURLToPath } from "node:url";
import { createHostPlaywrightConfig } from "@jakeperalta7/ui-components/tooling/playwright.mjs";
import { defineConfig } from "@playwright/test";

/**
 * Playwright critical-journey verification against the real Ampy3 backend.
 *
 * tools/e2e_stack.py (the webServer command) builds the production SPA,
 * creates a fresh scratch PostgreSQL database, starts a throwaway Valkey when
 * needed, boots the FastAPI app with real migrations (serving the built SPA
 * and API on one origin), and writes the per-boot setup token into the
 * gitignored web/.e2e-state directory. The spec in ./e2e-critical drives the
 * real setup wizard, schedule creation, persistence and audit log through
 * user-visible locators with no API mocks.
 */
const webDir = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig(
  createHostPlaywrightConfig({
    port: 44175,
    projects: ["desktop"],
    testDir: "./e2e-critical",
    outputDir: "test-results/critical",
    timeout: 120_000,
    expectTimeout: 30_000,
    overrides: { workers: 1 },
    webServer: {
      command: "python ../tools/e2e_stack.py",
      cwd: webDir,
      timeout: 120_000,
      gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
    },
  }),
);
