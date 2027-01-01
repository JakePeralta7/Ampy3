import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

/**
 * Real-backend critical journey: fresh-install setup wizard, target
 * configuration, realtime dashboard, schedule creation persisted in
 * PostgreSQL, and the audit trail — all through the SPA with user-visible
 * locators. No API routes are mocked and there are no fixed sleeps; the
 * stack is provisioned by tools/e2e_stack.py via playwright.critical.config.ts.
 */

const SETUP_TOKEN_FILE =
  process.env.AMPY3_E2E_SETUP_TOKEN_FILE ??
  fileURLToPath(new URL("../.e2e-state/setup-token", import.meta.url));
const PLAYLIST_NAME = "Critical Journey Playlist";
const PLAYLIST_URL = "https://music.youtube.com/playlist?list=PLcriticaljourney12345";

test("fresh install setup, schedule creation, persistence and audit trail", async ({ page }) => {
  const setupToken = readFileSync(SETUP_TOKEN_FILE, "utf8").trim();
  expect(setupToken).not.toBe("");

  // A fresh database redirects the root route to the first-run wizard.
  await page.goto("/");
  await expect(page).toHaveURL(/\/setup$/);
  await expect(page.getByRole("heading", { level: 1, name: "Welcome to Ampy3" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Configure your system settings" })).toBeVisible();

  await page.getByLabel(/setup token/i).fill(setupToken);
  await page.getByLabel(/^secret key/i).fill("e2e-secret-key-0123456789abcdef0123456789");
  await expect(page.getByLabel(/require authentication/i)).not.toBeChecked();
  await page.getByRole("button", { name: "Save and continue" }).click();

  // No-auth setup continues to manual target configuration.
  await expect(page.getByRole("heading", { name: "Set up your sync target" })).toBeVisible();
  await page.getByRole("button", { name: "Plex", exact: true }).click();
  await page.getByLabel(/host url/i).fill("http://plex.invalid:32400");
  await page.getByLabel(/^token/i).fill("e2e-plex-token");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("heading", { name: "Setup complete!" })).toBeVisible();

  // Completion redirects to the real dashboard and the WebSocket snapshot arrives.
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByText("Live", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Total schedules")).toBeVisible();
  await expect(page.getByText("No active upcoming schedules.")).toBeVisible();

  // Create a schedule through the Syncs UI.
  await page.getByRole("link", { name: "Syncs" }).click();
  await expect(page.getByRole("heading", { name: "Syncs" })).toBeVisible();
  await page.getByRole("button", { name: /add schedule/i }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByLabel(/playlist url/i).fill(PLAYLIST_URL);
  await dialog.getByLabel(/playlist name/i).fill(PLAYLIST_NAME);
  await dialog.getByRole("button", { name: "Add", exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText(PLAYLIST_NAME, { exact: true }).first()).toBeVisible();

  // A full page reload re-reads the schedule from PostgreSQL.
  await page.reload();
  await expect(page.getByRole("heading", { name: "Syncs" })).toBeVisible();
  await expect(page.getByText(PLAYLIST_NAME, { exact: true }).first()).toBeVisible();

  // The write was audited by the real backend.
  await page.getByRole("link", { name: "Audit Log" }).click();
  await expect(page.getByRole("heading", { name: "Audit Log" })).toBeVisible();
  await expect(
    page.getByRole("cell", {
      name: `Schedule created — youtube_music → Plex / ${PLAYLIST_NAME}, every daily`,
    }),
  ).toBeVisible();

  // The dashboard snapshot reflects the persisted schedule over the real WebSocket.
  await page.getByRole("link", { name: "Dashboard" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByText(PLAYLIST_NAME, { exact: true }).first()).toBeVisible();
});
