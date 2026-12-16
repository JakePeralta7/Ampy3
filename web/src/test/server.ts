import { HttpResponse, http } from "msw";
import { setupServer } from "msw/node";

/**
 * Shared MSW server: only the login-page OIDC config probe has a default
 * handler (disabled, preserving the existing Plex-only login experience).
 * Tests register handlers with `server.use(...)` per test, overriding the
 * default; the setup file fails a test that reaches an unhandled request,
 * so no new test can quietly hit the real network. Handlers shared across
 * tests belong in `src/test/<domain>-api.ts` factories (the Dossier
 * `review-api.ts` seam); single-test handlers stay inline in the test.
 */
export const server = setupServer(
  http.get("/api/auth/oidc/config", () => HttpResponse.json({ enabled: false })),
);
