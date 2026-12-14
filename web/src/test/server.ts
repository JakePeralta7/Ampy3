import { setupServer } from "msw/node";

/**
 * Shared MSW server (empty handler set). Tests register handlers with
 * `server.use(...)` per test; the setup file fails a test that reaches an
 * unhandled request, so no new test can quietly hit the real network.
 * Handlers shared across tests belong in `src/test/<domain>-api.ts`
 * factories (the Dossier `review-api.ts` seam); single-test handlers stay
 * inline in the test.
 */
export const server = setupServer();
