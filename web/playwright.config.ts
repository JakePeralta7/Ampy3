import { createHostPlaywrightConfig } from "@jakeperalta7/ui-components/tooling/playwright.mjs";
import { defineConfig } from "@playwright/test";

/**
 * Playwright responsive verification (T74-A) for the Ampy3 web app.
 *
 * The shared factory (ui-components tooling/playwright.mjs) provides the
 * config shell Ampy3 previously copied: ./e2e test dir, list reporter,
 * test-results output, the locale/UTC/reduced-motion/trace/screenshot use
 * block, the 1280px desktop and 320px mobile projects (the Wave 4
 * narrow-width gate) and the webServer defaults. Ampy3 keeps only its own
 * port and server command. The spec mocks every /api response via
 * page.route, so the run needs no backend; the server serves the production
 * build via vite preview (far faster and more stable than on-demand dev
 * transforms under CI). Screenshots land in test-results/320/ (gitignored
 * evidence, listed in the task report).
 */
export default defineConfig(
  createHostPlaywrightConfig({
    port: 44174,
    projects: ["desktop", "mobile"],
    timeout: 60_000,
    expectTimeout: 20_000,
    webServer: {
      command:
        "pnpm run build && pnpm exec vite preview --port 44174 --strictPort --host 127.0.0.1",
    },
  }),
);
