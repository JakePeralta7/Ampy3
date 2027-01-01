import {
  expectNoHorizontalScroll as expectNoHorizontalScrollShared,
  expectNoSeriousAxe,
  expectMinTouchTarget as expectTouchTarget,
  screenshot,
} from "@jakeperalta7/ui-components/tooling/playwright.mjs";
import { expect, type Page, test } from "@playwright/test";

/**
 * 320px responsive verification (T74-A): primary pages must not scroll
 * horizontally at 320px, DataTable-backed views must reflow to cards
 * (pin renderCard, hidden below md), and primary actions must meet the
 * ui-components touch target (--size-control-touch, 2.75rem = 44px) on
 * coarse pointers. API responses are mocked via page.route; axe runs
 * page-level on touched views (320 project only). Desktop project keeps
 * the table-visible half of the contract honest.
 */

const LONG_NAME = "Morning Focus Mix With A Very Long Playlist Name";
const TRACK_LONG = "A Quite Long Track Title That Must Wrap Nicely At Narrow Widths";
const TRACK_SHORT = "Second Track Without A Match";
const AUDIT_SUMMARY =
  "Owner signed in from a new device with a fairly long summary to stress wrapping";

const syncs = [
  {
    id: 1,
    source: "youtube_music",
    target_ids: ["Plex"],
    source_url: "https://example.test/playlist/1",
    target_playlist_name: LONG_NAME,
    schedule_interval: "daily",
    is_active: true,
    last_synced_at: "2026-01-01T00:00:00Z",
    next_sync_at: "2026-01-02T00:00:00Z",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    error_message: null,
    status: null,
  },
  {
    id: 2,
    source: "deezer",
    target_ids: ["Jellyfin", "Plex"],
    source_url: "https://example.test/playlist/2",
    target_playlist_name: "Second Playlist",
    schedule_interval: "weekly",
    is_active: false,
    last_synced_at: null,
    next_sync_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    error_message: "Last run failed upstream",
    status: null,
  },
];

const auditLogs = [
  {
    id: 1,
    event_type: "login",
    resource_type: null,
    resource_id: null,
    summary: AUDIT_SUMMARY,
    details: null,
    created_at: "2026-01-01T00:00:00Z",
  },
  {
    id: 2,
    event_type: "sync.completed",
    resource_type: "sync",
    resource_id: "1",
    summary: "Sync completed for Morning Focus Mix",
    details: null,
    created_at: "2026-01-01T01:00:00Z",
  },
];

const settingsResponse = {
  plex_host: "",
  plex_token_set: false,
  jellyfin_server_url: "",
  jellyfin_api_key_set: false,
  jellyfin_user_id: "",
  ytmusic_auth_set: false,
  yt_dlp_timeout: 300,
  ytmusic_explore_timeout_seconds: 30,
  celery_log_level: "info",
  log_format: "json",
  source_playlist_cache_ttl_seconds: 300,
  explore_cache_ttl_seconds: 900,
  session_ttl_hours: 168,
  history_retention_enabled: true,
  sync_run_retention_days: 365,
  audit_log_retention_days: 365,
  retention_batch_size: 500,
  behind_proxy: false,
  trusted_proxies: [],
  require_auth: true,
  app_url: "https://ampy3.example.test",
  plex_client_id: "ampy3-client",
  secret_key_set: true,
  oidc_enabled: false,
  oidc_issuer_url: "",
  oidc_client_id: "",
  oidc_client_secret_set: true,
  oidc_redirect_uri: "",
  oidc_allowed_groups: "",
  restart_required: [],
};

const trustedCasResponse = [
  {
    id: 1,
    name: "Internal Lidarr CA",
    fingerprint: "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    created_at: "2026-01-01T00:00:00Z",
  },
];

const lidarrIntegrationResponse = {
  id: "lidarr",
  display_name: "Lidarr",
  scope: "global",
  capabilities: ["manual_push", "preview_push", "test_connection"],
  config_fields: [
    {
      key: "base_url",
      label: "Lidarr URL",
      type: "url",
      secret: false,
      required: true,
      confirm_on_change: true,
    },
    {
      key: "api_key",
      label: "API key",
      type: "password",
      secret: true,
      required: false,
      confirm_on_change: false,
    },
    {
      key: "root_folder_path",
      label: "Root folder",
      type: "select",
      secret: false,
      required: true,
      confirm_on_change: false,
    },
    {
      key: "quality_profile_id",
      label: "Quality profile",
      type: "select",
      secret: false,
      required: true,
      confirm_on_change: false,
    },
    {
      key: "metadata_profile_id",
      label: "Metadata profile",
      type: "select",
      secret: false,
      required: true,
      confirm_on_change: false,
    },
  ],
};

const lidarrConnectionResponse = {
  integration_id: "lidarr",
  target_id: "__global__",
  target_name: "All sync targets",
  configured: true,
  enabled: true,
  auto_push: false,
  state: "ok",
  revision: 2,
  config: {
    base_url: "https://lidarr.internal.example.test:8686",
    root_folder_path: "/music",
    quality_profile_id: 2,
    metadata_profile_id: 3,
    monitor_option: "future",
    search_for_missing_albums: false,
    allow_private_network: false,
    allow_insecure_http: false,
  },
  secrets_set: { api_key: true },
  token_set: false,
  created_by: "owner",
  last_used_at: null,
  last_success_at: "2026-01-01T00:00:00Z",
  last_error_code: null,
  last_error_summary: null,
  managed_task_counts: {},
  last_reconcile: null,
  last_add_run: null,
};

const lidarrPreviewResponse = {
  items: [
    {
      artist_key: "artist:very-long-example-artist",
      artist_display: "The Very Long Example Artist Name That Should Wrap Cleanly At Narrow Widths",
      track_count: 3,
      playlist_count: 4,
      match_state: "ready",
      candidates: [
        {
          foreign_artist_id: "11111111-1111-4111-8111-111111111111",
          artist_name:
            "The Very Long Example Artist Name That Should Wrap Cleanly At Narrow Widths",
          disambiguation: null,
          in_lidarr: false,
        },
      ],
      message: null,
    },
    {
      artist_key: "artist:ambiguous-example",
      artist_display: "Another Example Artist",
      track_count: 1,
      playlist_count: 2,
      match_state: "ambiguous",
      candidates: [
        {
          foreign_artist_id: "22222222-2222-4222-8222-222222222222",
          artist_name: "Another Example Artist",
          disambiguation: "UK",
          in_lidarr: false,
        },
        {
          foreign_artist_id: "33333333-3333-4333-8333-333333333333",
          artist_name: "Another Example Artist",
          disambiguation: "US",
          in_lidarr: false,
        },
      ],
      message: "Multiple Lidarr artists share this name; choose one.",
    },
  ],
  unmatched_count: 2,
  already_in_lidarr_count: 0,
  truncated: false,
  offset: 0,
  page_size: 20,
};

function lidarrPagedPreview(offset: number) {
  const pageSize = 20;
  const total = 25;
  const start = offset + 1;
  const end = Math.min(offset + pageSize, total);
  const items = Array.from({ length: Math.max(0, end - start + 1) }, (_, index) => {
    const number = start + index;
    const padded = String(number).padStart(2, "0");
    return {
      artist_key: `artist:${number}`,
      artist_display: `Paged Artist ${padded}`,
      track_count: 1,
      playlist_count: 2,
      match_state: "ready",
      candidates: [
        {
          foreign_artist_id: `00000000-0000-4000-8000-${String(number).padStart(12, "0")}`,
          artist_name: `Paged Artist ${padded}`,
          disambiguation: null,
          in_lidarr: false,
        },
      ],
      message: null,
    };
  });
  return {
    items,
    unmatched_count: total,
    already_in_lidarr_count: 0,
    truncated: end < total,
    offset,
    page_size: pageSize,
  };
}

const tracksResponse = {
  playlist_id: "playlist-1",
  source: "youtube_music",
  tracks: [
    {
      item_id: "plex-item-1",
      title: TRACK_LONG,
      artist_name: "The Example Band",
      album_name: "Example Album",
      duration: 214,
      status: "matched",
    },
    {
      title: TRACK_SHORT,
      artist_name: "Another Artist",
      album_name: "Unmatched Album",
      duration: 187,
      status: "unmatched",
    },
  ],
  matched_tracks: [],
  unmatched_tracks: [],
  track_details: [
    {
      source: {
        source_id: "youtube_music",
        item_id: "src-1",
        title: TRACK_LONG,
        artist_name: "The Example Band",
        album_name: "Example Album",
        duration_ms: 214_000,
      },
      targets: [
        {
          target_id: "Plex",
          item_id: "plex-item-1",
          title: TRACK_LONG,
          artist_name: "The Example Band",
          album_name: "Example Album",
          duration: 214,
          score: 0.99,
        },
      ],
    },
    {
      source: {
        source_id: "youtube_music",
        item_id: "src-2",
        title: TRACK_SHORT,
        artist_name: "Another Artist",
        album_name: "Unmatched Album",
        duration_ms: 187_000,
      },
      targets: [],
    },
  ],
  total_count: 2,
  matched_count: 1,
  failed_count: 1,
  total_source_tracks: 2,
  match_rate: "50%",
  match_percentage: 50,
};

async function mockApi(page: Page) {
  await page.route(/\/api\/(v1|auth)\//, async (route) => {
    const path = new URL(route.request().url()).pathname;
    const json = (body: unknown) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(body),
      });
    if (path.endsWith("/v1/settings/setup-status")) return json({ secret_key_set: true });
    if (path === "/api/v1/settings/" && route.request().method() === "GET") {
      return json(settingsResponse);
    }
    if (path === "/api/v1/settings/trusted-cas" && route.request().method() === "GET") {
      return json(trustedCasResponse);
    }
    if (path === "/api/v1/integrations" && route.request().method() === "GET") {
      return json([lidarrIntegrationResponse]);
    }
    if (path === "/api/v1/integrations/lidarr/connections" && route.request().method() === "GET") {
      return json([lidarrConnectionResponse]);
    }
    if (
      path === "/api/v1/integrations/lidarr/connections/__global__/preview" &&
      route.request().method() === "POST"
    ) {
      return json(lidarrPreviewResponse);
    }
    if (
      path === "/api/v1/integrations/lidarr/connections/__global__/push" &&
      route.request().method() === "POST"
    ) {
      return json({ delivery_id: 42, correlation_id: "corr-lidarr" });
    }
    if (path === "/api/v1/explore/providers") return json([]);
    if (path === "/api/v1/sources/") return json([]);
    if (path === "/api/v1/targets/configured") return json(["Plex"]);
    if (path === "/api/auth/oidc/config") return json({ enabled: false });
    if (path === "/api/auth/me") {
      return json({
        plex_user_id: "owner-1",
        username: "owner",
        email: null,
        thumb: null,
        require_auth: true,
      });
    }
    if (path.endsWith("/v1/system/version")) {
      return json({ version: "0.0.0-test", repository_url: "https://example.test/ampy3" });
    }
    if (path.endsWith("/v1/schedules/") && route.request().method() === "GET") return json(syncs);
    if (path.endsWith("/sync-now")) return json({ task_id: "task-1", message: "queued" });
    if (path.endsWith("/v1/audit/logs")) {
      return json({ logs: auditLogs, total: auditLogs.length, limit: 100, offset: 0 });
    }
    if (path.endsWith("/tracks")) return json(tracksResponse);
    if (path.endsWith("/open-url")) return json({ url: "https://example.test/plex/morning" });
    if (path.endsWith("/match-track")) return json({ matched: true, message: "Track matched" });
    if (path.endsWith("/history")) return json([]);
    return json({});
  });
}

// Thin host wrappers keep the call sites and the historical behaviour:
// the shared expectNoHorizontalScroll defaults to zero tolerance while
// Ampy3 allowed 1px, and Playwright's page.screenshot defaults to
// fullPage false (the shared screenshot helper defaults to true).
const expectNoHorizontalScroll = (page: Page) =>
  expectNoHorizontalScrollShared(page, { tolerance: 1, label: "page" });
const shot = (page: Page, name: string) =>
  screenshot(page, name, { dir: "test-results/320", fullPage: false });

test.beforeEach(async ({ page }) => {
  await mockApi(page);
});

test("syncs list reflows to cards at 320px and keeps the table on desktop", async ({
  page,
}, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  await page.goto("/syncs");
  await expect(page.getByRole("heading", { name: "Syncs" })).toBeVisible();
  await expect(page.getByRole("button", { name: /add schedule/i })).toBeVisible();
  const cardTitle = page.getByRole("button", { name: LONG_NAME, exact: true });
  const table = page.getByRole("table").first();
  if (is320) {
    await expect(cardTitle).toBeVisible();
    await expect(table).toBeHidden();
    await expectTouchTarget(page.getByRole("button", { name: `Sync now: ${LONG_NAME}` }));
    await shot(page, "syncs");
    await expectNoSeriousAxe(page);
    await cardTitle.click();
    await expect(page).toHaveURL(/[?&]sync=1(&|$)/);
    await expect(page.getByRole("button", { name: TRACK_LONG, exact: true })).toBeVisible();
  } else {
    await expect(table).toBeVisible();
    await expect(cardTitle).toBeHidden();
  }
  await expectNoHorizontalScroll(page);
});

test("playlist details tracks reflow to cards in the slideover at 320px", async ({
  page,
}, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  await page.goto("/syncs?sync=1&tab=Plex");
  const dialog = page.getByRole("dialog", { name: LONG_NAME });
  if (is320) {
    await expect(dialog.getByRole("button", { name: TRACK_LONG, exact: true })).toBeVisible();
    await expect(dialog.getByRole("table")).toBeHidden();
    const matchButton = dialog.getByRole("button", { name: `Match ${TRACK_SHORT}` });
    await expect(matchButton).toBeVisible();
    await expectTouchTarget(matchButton);
    await shot(page, "playlist-details");
    await expectNoSeriousAxe(page);
    await matchButton.click();
    await expect(page.getByText("Track matched")).toBeVisible();
    await dialog.getByRole("button", { name: TRACK_LONG, exact: true }).click();
  } else {
    await expect(dialog.getByRole("table")).toBeVisible();
    await dialog.locator("tbody tr").filter({ hasText: TRACK_LONG }).first().click();
  }
  await expect(page).toHaveURL(/track=0/);
  await expectNoHorizontalScroll(page);
});

test("audit log reflows to cards at 320px and keeps the table on desktop", async ({
  page,
}, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  await page.goto("/audit");
  await expect(page.getByRole("heading", { name: "Audit Log" })).toBeVisible();
  if (is320) {
    await expect(page.locator("li").filter({ hasText: AUDIT_SUMMARY })).toBeVisible();
    await expect(page.getByRole("table")).toBeHidden();
    await expectTouchTarget(page.getByLabel("Show last"));
    await shot(page, "audit");
    await expectNoSeriousAxe(page);
  } else {
    await expect(page.getByRole("table")).toBeVisible();
    await expect(page.getByRole("cell", { name: AUDIT_SUMMARY })).toBeVisible();
  }
  await expectNoHorizontalScroll(page);
});

test("missing artists page fits before Lidarr is configured", async ({ page }, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  await page.route("**/api/v1/integrations/lidarr/connections", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    }),
  );
  await page.goto("/missing-artists");
  await expect(page.getByRole("heading", { name: "Missing Artists", level: 1 })).toBeVisible();
  await expect(page.getByText("Lidarr isn't configured yet")).toBeVisible();
  const configureLink = page.getByRole("link", { name: "Configure Lidarr" });
  await expect(configureLink).toBeVisible();
  await expectNoHorizontalScroll(page);
  if (is320) {
    await expectTouchTarget(configureLink);
    await shot(page, "missing-artists-not-configured");
    await expectNoSeriousAxe(page);
  }
});

test("missing artists page fits when Lidarr results are ready", async ({ page }, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  await page.goto("/missing-artists");
  await expect(page.getByRole("heading", { name: "Missing Artists", level: 1 })).toBeVisible();
  await expect(page.getByText("2 total unmatched artists · 2 on this page")).toBeVisible();
  await expect(page.getByRole("list", { name: "Artists missing from Lidarr" })).toBeVisible();
  await expectNoHorizontalScroll(page);
  if (is320) {
    await expectTouchTarget(page.getByRole("button", { name: "Refresh" }));
    await expectTouchTarget(page.getByRole("button", { name: "Add 0 selected artists to Lidarr" }));
    await shot(page, "missing-artists");
    await expectNoSeriousAxe(page);
  }
});

test("missing artists page paginates at 320px without horizontal scroll", async ({
  page,
}, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  const requestedOffsets: number[] = [];
  await page.route("**/api/v1/integrations/lidarr/connections/__global__/preview*", (route) => {
    const offset = Number(new URL(route.request().url()).searchParams.get("offset") ?? "0");
    requestedOffsets.push(offset);
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(lidarrPagedPreview(offset)),
    });
  });
  await page.goto("/missing-artists");
  await expect(page.getByText("Showing 1–20 of 25 unmatched artists.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Artists missing from Lidarr" })).toBeVisible();
  await expectNoHorizontalScroll(page);
  if (is320) {
    await expectTouchTarget(page.getByRole("button", { name: /sort by tracks/i }));
    await expectTouchTarget(page.getByRole("button", { name: "Next" }));
    await shot(page, "missing-artists-paged");
    await expectNoSeriousAxe(page);
  }

  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByText("Showing 21–25 of 25 unmatched artists.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Next" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Previous" })).toBeEnabled();
  await expectNoHorizontalScroll(page);
  if (is320) {
    await expectTouchTarget(page.getByRole("button", { name: "Previous" }));
    await expectNoSeriousAxe(page);
  }
  expect(requestedOffsets).toEqual([0, 20]);
});

test("dashboard and login have no horizontal scroll at 320px", async ({ page }, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";

  await page.routeWebSocket(/\/api\/v1\/ws\/dashboard$/, (ws) => {
    ws.onMessage(() => {
      // Dashboard display is server-push only; ignore any client frames.
    });
    ws.send(
      JSON.stringify({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: syncs,
          sources: [
            { id: "youtube_music", name: "YouTube Music" },
            { id: "deezer", name: "Deezer" },
          ],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      }),
    );
  });

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByText("Total schedules")).toBeVisible();
  await expect(page.getByText("Live", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(LONG_NAME).first()).toBeVisible();
  await expectNoHorizontalScroll(page);
  if (is320) await shot(page, "dashboard");

  await page.goto("/login");
  await expect(page.getByRole("button", { name: /sign in with plex/i })).toBeVisible();
  await expectNoHorizontalScroll(page);
  if (is320) await shot(page, "login");
});

test("settings pages fit at 320px without horizontal scroll", async ({ page }, testInfo) => {
  const is320 = testInfo.project.name === "chromium-mobile-320";
  const pages: Array<[string, string]> = [
    ["/settings/infrastructure", "Infrastructure"],
    ["/settings/security", "Security"],
    ["/settings/server", "Server Settings"],
    ["/settings/network", "Network"],
    ["/settings/trusted-cas", "Trusted CAs"],
  ];
  for (const [path, heading] of pages) {
    await page.goto(path);
    await expect(page.getByRole("heading", { name: heading, level: 1 })).toBeVisible();
    await expectNoHorizontalScroll(page);
    if (is320) {
      // One Settings navigation level: the section selector is the narrow
      // viewport affordance; the desktop sidebar is not shown.
      await expect(page.getByLabel("Settings section")).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toBeVisible();
      if (path === "/settings/network") {
        await page.getByLabel(/behind a reverse proxy/i).check();
        await expect(page.getByLabel(/trusted proxy ip ranges/i)).toBeVisible();
        await expectNoHorizontalScroll(page);
      }
      // The OIDC secret input is write-only: configured state shows a badge,
      // never a rendered secret value or mask placeholder.
      if (path === "/settings/security") {
        const secretInput = page.getByLabel("Client Secret", { exact: true });
        await expect(secretInput).toHaveValue("");
        await expect(secretInput).toHaveAttribute("type", "password");
      }
      if (path === "/settings/trusted-cas") {
        await expect(page.getByText("Internal Lidarr CA").filter({ visible: true })).toBeVisible();
        await expect(page.getByRole("table")).toBeHidden();
        await expectTouchTarget(
          page.getByRole("button", { name: "View Internal Lidarr CA certificate" }),
        );
      }
      await expectNoSeriousAxe(page);
      await shot(page, path.replaceAll("/", "-").replace(/^-/, ""));
    }
  }
});

test("login SSO action fits at 320px without horizontal scroll", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "chromium-mobile-320", "320px gate only");
  await page.route("**/api/auth/oidc/config", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ enabled: true }),
    }),
  );
  await page.goto("/login");
  await expect(page.getByRole("button", { name: /sign in with plex/i })).toBeVisible();
  const sso = page.getByRole("link", { name: "Sign in with single sign-on" });
  await expect(sso).toBeVisible();
  await expect(sso).toHaveAttribute("href", "/api/auth/oidc/login?next=%2F");
  await expectNoHorizontalScroll(page);
  await shot(page, "login-sso");
});
