import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { HttpResponse, http } from "msw";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { IntegrationConnection, IntegrationPreviewResponse } from "../api/integrations";
import { QUERY_KEYS } from "../api/query-keys";
import { routes } from "../router";
import {
  LIDARR_INTEGRATION,
  makeLidarrConnection,
  makePreviewResponse,
} from "../test/integrations-api";
import { server } from "../test/server";
import { MissingArtistsPage } from "./MissingArtists";

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

const CONNECTIONS_PATH = "/api/v1/integrations/lidarr/connections";
const GLOBAL_TARGET = "__global__";
const CARD_PATH = `${CONNECTIONS_PATH}/${GLOBAL_TARGET}`;
const PREVIEW_PATH = `${CARD_PATH}/preview`;
const PUSH_PATH = `${CARD_PATH}/push`;

const MBID_RADIOHEAD = "11111111-1111-4111-8111-111111111111";
const MBID_NIRVANA_UK = "22222222-2222-4222-8222-222222222222";
const MBID_NIRVANA_US = "33333333-3333-4333-8333-333333333333";
const MBID_ARTIST_X = "44444444-4444-4444-8444-444444444444";
const MBID_KNOWN = "55555555-5555-4555-8555-555555555555";

function readyPreview(): IntegrationPreviewResponse {
  return makePreviewResponse({
    items: [
      {
        artist_key: "artist:radiohead",
        artist_display: "Radiohead",
        track_count: 2,
        playlist_count: 3,
        match_state: "ready",
        candidates: [
          {
            foreign_artist_id: MBID_RADIOHEAD,
            artist_name: "Radiohead",
            disambiguation: null,
            in_lidarr: false,
          },
        ],
        message: null,
      },
      {
        artist_key: "artist:nirvana",
        artist_display: "Nirvana",
        track_count: 1,
        playlist_count: 2,
        match_state: "ambiguous",
        candidates: [
          {
            foreign_artist_id: MBID_NIRVANA_UK,
            artist_name: "Nirvana",
            disambiguation: "UK",
            in_lidarr: false,
          },
          {
            foreign_artist_id: MBID_NIRVANA_US,
            artist_name: "Nirvana",
            disambiguation: "US",
            in_lidarr: false,
          },
        ],
        message: "Multiple Lidarr artists share this name; choose one.",
      },
      {
        artist_key: "artist:artist-x",
        artist_display: "Artist X",
        track_count: 1,
        playlist_count: 1,
        match_state: "low_confidence",
        candidates: [
          {
            foreign_artist_id: MBID_ARTIST_X,
            artist_name: "Artist Y",
            disambiguation: null,
            in_lidarr: false,
          },
        ],
        message: "Closest Lidarr match has a different name.",
      },
      {
        artist_key: "artist:nobody",
        artist_display: "Nobody",
        track_count: 1,
        playlist_count: 1,
        match_state: "not_found",
        candidates: [],
        message: "No Lidarr match found.",
      },
      {
        artist_key: "artist:known",
        artist_display: "Known Artist",
        track_count: 3,
        playlist_count: 4,
        match_state: "exists",
        candidates: [
          {
            foreign_artist_id: MBID_KNOWN,
            artist_name: "Known Artist",
            disambiguation: "Known",
            in_lidarr: true,
          },
        ],
        message: "Already in Lidarr.",
      },
    ],
    unmatched_count: 5,
    already_in_lidarr_count: 1,
    truncated: false,
  });
}

function paginatedPreview(total: number, requestedOffset: number): IntegrationPreviewResponse {
  const pageSize = 20;
  const lastPageOffset = total > 0 ? Math.floor((total - 1) / pageSize) * pageSize : 0;
  const offset = Math.min(Math.max(0, requestedOffset), lastPageOffset);
  const start = offset + 1;
  const end = Math.min(offset + pageSize, total);
  const items = Array.from({ length: Math.max(0, end - start + 1) }, (_, index) => {
    const number = start + index;
    const padded = String(number).padStart(2, "0");
    return {
      artist_key: `artist:${number}`,
      artist_display: `Artist ${padded}`,
      track_count: 1,
      playlist_count: 1,
      match_state: "ready",
      candidates: [
        {
          foreign_artist_id: `00000000-0000-4000-8000-${String(number).padStart(12, "0")}`,
          artist_name: `Artist ${padded}`,
          disambiguation: null,
          in_lidarr: false,
        },
      ],
      message: null,
    };
  });
  return makePreviewResponse({
    items,
    unmatched_count: total,
    already_in_lidarr_count: 0,
    truncated: end < total,
    offset,
    page_size: pageSize,
  });
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/missing-artists"]}>
        <ReactRouterUiProvider>
          <MissingArtistsPage />
        </ReactRouterUiProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

function installLidarr(
  connection: IntegrationConnection | null = makeLidarrConnection(),
  integration = LIDARR_INTEGRATION,
) {
  server.use(
    http.get("/api/v1/integrations", () => HttpResponse.json([integration])),
    http.get(CONNECTIONS_PATH, () => HttpResponse.json(connection ? [connection] : [])),
  );
}

beforeEach(() => {
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});

describe("MissingArtistsPage", () => {
  it("registers /missing-artists as a top-level route", () => {
    expect(routes.some((route) => route.path === "/missing-artists")).toBe(true);
  });

  it("shows a visible configuration state when Lidarr is not configured", async () => {
    installLidarr(null);

    const { container } = renderPage();

    expect(await screen.findByText("Lidarr isn't configured yet")).toBeInTheDocument();
    expect(
      screen.getByText(/Missing Artists compares artists from your synced playlists with Lidarr/),
    ).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Configure Lidarr" });
    expect(link).toHaveAttribute("href", "/settings/connections");
    expect(
      screen.getByText(/Ampy3 syncing works without Lidarr\. Adding a connection only enables/),
    ).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });

  it("shows a disabled-connection state with a settings link and does not request a preview", async () => {
    let previewCalls = 0;
    installLidarr(makeLidarrConnection({ enabled: false, state: "disabled" }));
    server.use(
      http.post(PREVIEW_PATH, () => {
        previewCalls += 1;
        return HttpResponse.json(readyPreview());
      }),
    );

    const { container } = renderPage();

    expect(await screen.findByText("Lidarr connection is disabled")).toBeInTheDocument();
    expect(screen.getByText(/Enable it and save to use Missing Artists/i)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Open Lidarr settings" });
    expect(link).toHaveAttribute("href", "/settings/connections");
    expect(previewCalls).toBe(0);
    await expectNoSeriousAxeViolations(container);
  });

  it("shows a disconnected state with the cleared-key guidance and no preview request", async () => {
    let previewCalls = 0;
    installLidarr(
      makeLidarrConnection({
        enabled: false,
        configured: true,
        state: "disconnected",
        secrets_set: { api_key: false },
      }),
    );
    server.use(
      http.post(PREVIEW_PATH, () => {
        previewCalls += 1;
        return HttpResponse.json(readyPreview());
      }),
    );

    const { container } = renderPage();

    expect(await screen.findByText("Lidarr is disconnected")).toBeInTheDocument();
    expect(
      screen.getByText(/disconnected and its stored API key was cleared/i),
    ).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Open Lidarr settings" });
    expect(link).toHaveAttribute("href", "/settings/connections");
    expect(previewCalls).toBe(0);
    await expectNoSeriousAxeViolations(container);
  });

  it("shows setup guidance for an incomplete connection without pointing back to Missing Artists", async () => {
    installLidarr(
      makeLidarrConnection({
        configured: true,
        state: "ok",
        config: { root_folder_path: "" },
      }),
    );

    const { container } = renderPage();

    expect(await screen.findByText("Finish Lidarr setup")).toBeInTheDocument();
    expect(
      screen.getByText(
        /Review the Lidarr connection in Settings → Connections and save the required fields/i,
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/Open Missing Artists to add missing artists/i),
    ).not.toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });

  it("surfaces a connection load error and retries both metadata queries", async () => {
    let connectionAttempts = 0;
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([LIDARR_INTEGRATION])),
      http.get(CONNECTIONS_PATH, () => {
        connectionAttempts += 1;
        if (connectionAttempts === 1) {
          return HttpResponse.json({ detail: "Lidarr connection unavailable" }, { status: 503 });
        }
        return HttpResponse.json([makeLidarrConnection()]);
      }),
      http.post(PREVIEW_PATH, () => HttpResponse.json(readyPreview())),
    );

    const { container } = renderPage();

    expect(await screen.findByText("Lidarr connection unavailable")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
  });

  it("auto-loads unmatched artists, shows summary tiles and adds a confirmed selection", async () => {
    const pushes: unknown[] = [];
    const preview = readyPreview();
    let previewCalls = 0;
    let releasePreview: (() => void) | undefined;
    const previewGate = new Promise<void>((resolve) => {
      releasePreview = resolve;
    });
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, async () => {
        previewCalls += 1;
        await previewGate;
        return HttpResponse.json(preview);
      }),
      http.post(PUSH_PATH, async ({ request }) => {
        pushes.push(await request.json());
        return HttpResponse.json(
          { delivery_id: 42, correlation_id: "corr-lidarr" },
          { status: 202 },
        );
      }),
    );
    const { container } = renderPage();

    expect(
      await screen.findByRole("status", { name: "Finding unmatched artists in Lidarr" }),
    ).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
    expect(previewCalls).toBe(1);
    releasePreview?.();
    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    expect(previewCalls).toBe(1);

    expect(screen.getByText("https://lidarr.example.test:8686")).toBeInTheDocument();
    expect(screen.getByText("Connected")).toBeInTheDocument();
    expect(screen.getByText("Total unmatched")).toBeInTheDocument();
    expect(screen.getByText("Matching search")).toBeInTheDocument();
    expect(screen.getByText("Ready to add")).toBeInTheDocument();
    expect(screen.getAllByText("Already in Lidarr").length).toBeGreaterThan(0);
    const list = screen.getByRole("list", { name: "Artists missing from Lidarr" });
    expect(within(list).getByText("Exact match")).toBeInTheDocument();
    expect(within(list).getAllByText("Choose match").length).toBeGreaterThan(0);
    expect(within(list).getByText("No exact match")).toBeInTheDocument();
    expect(within(list).getByText("No match")).toBeInTheDocument();
    expect(
      within(list).getByText(/Closest Lidarr match has a different name\./),
    ).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);

    const radioheadCheckbox = screen.getByLabelText("Select Radiohead");
    const nirvanaCheckbox = screen.getByLabelText("Select Nirvana");
    const artistXCheckbox = screen.getByLabelText("Select Artist X");
    const nobodyCheckbox = screen.getByLabelText("Select Nobody");
    const knownCheckbox = screen.getByLabelText("Select Known Artist");
    expect(radioheadCheckbox).toBeEnabled();
    expect(nirvanaCheckbox).toBeDisabled();
    expect(artistXCheckbox).toBeDisabled();
    expect(nobodyCheckbox).toBeDisabled();
    expect(knownCheckbox).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add 0 selected artists to Lidarr" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Lidarr match for Nirvana"), {
      target: { value: MBID_NIRVANA_US },
    });
    expect(nirvanaCheckbox).toBeEnabled();
    fireEvent.click(radioheadCheckbox);
    fireEvent.click(nirvanaCheckbox);
    // Changing the ambiguous choice updates the already-selected MBID.
    fireEvent.change(screen.getByLabelText("Lidarr match for Nirvana"), {
      target: { value: MBID_NIRVANA_UK },
    });
    const addButton = screen.getByRole("button", { name: "Add 2 selected artists to Lidarr" });
    expect(addButton).toBeEnabled();
    fireEvent.click(addButton);

    expect(await screen.findByText("Add 2 artists to Lidarr?")).toBeInTheDocument();
    expect(
      screen.getByText(/Root folder: \/music; quality profile: #2; metadata profile: #3/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/This adds artists only\. Files are downloaded only if you enabled/i),
    ).toBeInTheDocument();
    await expectNoSeriousAxeViolations(document.body);
    expect(pushes).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Add artists" }));
    await waitFor(() => expect(pushes).toHaveLength(1));
    expect(pushes[0]).toEqual({
      selection: [
        { artist_key: "artist:radiohead", foreign_artist_id: MBID_RADIOHEAD },
        { artist_key: "artist:nirvana", foreign_artist_id: MBID_NIRVANA_UK },
      ],
    });
    expect(toast.success).toHaveBeenCalledWith("Queued 2 artists to add to Lidarr");
    expect(
      await screen.findByText(
        /Queued 2 artists to add to Lidarr\. Lidarr will process the request in the background/,
      ),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh" })).toHaveFocus());
    expect(
      screen.queryByRole("button", { name: /selected artists to lidarr/i }),
    ).not.toBeInTheDocument();
    await expectNoSeriousAxeViolations(document.body);

    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(
      screen.queryByText(
        /Queued 2 artists to add to Lidarr\. Lidarr will process the request in the background/,
      ),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh" })).toHaveFocus();
  });

  it("filters artists by search and match status, selects exact matches and clears filters", async () => {
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        const url = new URL(request.url);
        const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
        const preview = readyPreview();
        const allItems = preview.items ?? [];
        const items = q
          ? allItems.filter((item) => item.artist_display.toLowerCase().includes(q))
          : allItems;
        return HttpResponse.json({
          ...preview,
          items,
          filtered_unmatched_count: items.length,
          q: q || null,
        });
      }),
    );
    const { container } = renderPage();

    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search artist name"), { target: { value: "zzz" } });
    expect(await screen.findByText("No artists match this search")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(await screen.findByLabelText("Select Radiohead")).toBeInTheDocument();
    expect(screen.getByLabelText("Search artist name")).toHaveFocus();

    fireEvent.change(screen.getByLabelText("Match status (this page)"), {
      target: { value: "ready" },
    });
    expect(screen.getByLabelText("Select Radiohead")).toBeInTheDocument();
    expect(screen.queryByLabelText("Select Nirvana")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Select exact matches" }));
    expect(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" })).toBeEnabled();
    expect(screen.getByText("1 artist selected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.getByRole("button", { name: "Add 0 selected artists to Lidarr" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Refresh" })).toHaveFocus();
  });

  it("renders paginated cutoff and empty states", async () => {
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, () =>
        HttpResponse.json(
          makePreviewResponse({
            items: [
              {
                artist_key: "artist:radiohead",
                artist_display: "Radiohead",
                track_count: 2,
                playlist_count: 3,
                match_state: "ready",
                candidates: [
                  {
                    foreign_artist_id: MBID_RADIOHEAD,
                    artist_name: "Radiohead",
                    disambiguation: null,
                    in_lidarr: false,
                  },
                ],
                message: null,
              },
            ],
            unmatched_count: 25,
            already_in_lidarr_count: 0,
            truncated: true,
          }),
        ),
      ),
    );
    const first = renderPage();
    expect(await screen.findByText("Showing 1–1 of 25 unmatched artists.")).toBeInTheDocument();
    expect(screen.getByText("25 total unmatched artists · 1 on this page")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(first.container);
    first.unmount();

    server.use(
      http.post(PREVIEW_PATH, () =>
        HttpResponse.json(makePreviewResponse({ items: [], unmatched_count: 0 })),
      ),
    );
    const empty = renderPage();
    expect(await screen.findByText("No unmatched artists found")).toBeInTheDocument();
    expect(screen.getByText("Run a sync or review unmatched tracks first.")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(empty.container);
  });

  it("pages through unmatched artists without horizontal overflow", async () => {
    const requestedOffsets: number[] = [];
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        requestedOffsets.push(offset);
        return HttpResponse.json(paginatedPreview(25, offset));
      }),
    );
    const { container } = renderPage();

    expect(await screen.findByText("Showing 1–20 of 25 unmatched artists.")).toBeInTheDocument();
    expect(requestedOffsets).toEqual([0]);
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    await expectNoSeriousAxeViolations(container);

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    const secondPageRange = await screen.findByText("Showing 21–25 of 25 unmatched artists.");
    expect(secondPageRange).toBeInTheDocument();
    expect(secondPageRange).toHaveFocus();
    const secondPageStatus = secondPageRange.closest('[role="status"]');
    expect(
      within(secondPageStatus as HTMLElement).queryByRole("button", { name: "Next" }),
    ).not.toBeInTheDocument();
    expect(requestedOffsets).toEqual([0, 20]);
    expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await expectNoSeriousAxeViolations(container);

    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    const firstPageRange = await screen.findByText("Showing 1–20 of 25 unmatched artists.");
    expect(firstPageRange).toHaveFocus();
    expect(requestedOffsets).toEqual([0, 20, 0]);
  });

  it("refreshes the current page and falls back to the first page when the total shrinks", async () => {
    let total = 25;
    const requestedOffsets: number[] = [];
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        requestedOffsets.push(offset);
        return HttpResponse.json(paginatedPreview(total, offset));
      }),
    );
    renderPage();

    expect(await screen.findByText("Showing 1–20 of 25 unmatched artists.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Showing 21–25 of 25 unmatched artists.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(requestedOffsets).toEqual([0, 20, 20]));
    expect(await screen.findByText("Showing 21–25 of 25 unmatched artists.")).toBeInTheDocument();

    total = 5;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(requestedOffsets).toEqual([0, 20, 20, 20]));
    expect(await screen.findByLabelText("Select Artist 01")).toBeInTheDocument();
    expect(screen.getByText("5 total unmatched artists · 5 on this page")).toBeInTheDocument();
    expect(screen.queryByText(/Showing 0–20 of 5/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Previous" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next" })).not.toBeInTheDocument();
  });

  it("shows an out-of-range state when a response has no artists for a stale offset", async () => {
    let total = 25;
    const requestedOffsets: number[] = [];
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        requestedOffsets.push(offset);
        if (offset >= 20) {
          return HttpResponse.json(
            makePreviewResponse({
              items: [],
              unmatched_count: 5,
              offset: 20,
              page_size: 20,
            }),
          );
        }
        return HttpResponse.json(paginatedPreview(total, offset));
      }),
    );
    renderPage();

    expect(await screen.findByText("Showing 1–20 of 25 unmatched artists.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    const staleMessage = await screen.findByText(/No unmatched artists are on this page/);
    expect(staleMessage).toHaveFocus();
    expect(screen.queryByText("No unmatched artists found")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to first page" })).toBeEnabled();

    total = 5;
    fireEvent.click(screen.getByRole("button", { name: "Go to first page" }));
    expect(await screen.findByLabelText("Select Artist 01")).toBeInTheDocument();
    expect(requestedOffsets).toEqual([0, 20, 0]);
  });

  it("keeps the requested page offset when Next fails and Retry succeeds", async () => {
    const requestedOffsets: number[] = [];
    let failNext = true;
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        requestedOffsets.push(offset);
        if (offset === 20 && failNext) {
          failNext = false;
          return HttpResponse.json(
            { detail: "Lidarr is temporarily unavailable." },
            { status: 503 },
          );
        }
        return HttpResponse.json(paginatedPreview(25, offset));
      }),
    );
    renderPage();

    expect(await screen.findByText("Showing 1–20 of 25 unmatched artists.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Lidarr is temporarily unavailable.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toHaveFocus();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Showing 21–25 of 25 unmatched artists.")).toBeInTheDocument();
    expect(requestedOffsets).toEqual([0, 20, 20]);
  });

  it("resets to the first page after queuing an add from a later page", async () => {
    const requestedOffsets: number[] = [];
    const pushes: unknown[] = [];
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        requestedOffsets.push(offset);
        return HttpResponse.json(paginatedPreview(25, offset));
      }),
      http.post(PUSH_PATH, async ({ request }) => {
        pushes.push(await request.json());
        return HttpResponse.json(
          { delivery_id: 42, correlation_id: "corr-lidarr" },
          { status: 202 },
        );
      }),
    );
    renderPage();

    expect(await screen.findByText("Showing 1–20 of 25 unmatched artists.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Showing 21–25 of 25 unmatched artists.")).toBeInTheDocument();
    fireEvent.click(await screen.findByLabelText("Select Artist 21"));
    fireEvent.click(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" }));
    fireEvent.click(await screen.findByRole("button", { name: "Add artists" }));

    await waitFor(() => expect(pushes).toHaveLength(1));
    expect(pushes[0]).toEqual({
      selection: [
        {
          artist_key: "artist:21",
          foreign_artist_id: "00000000-0000-4000-8000-000000000021",
        },
      ],
    });
    expect(
      await screen.findByText(/Queued 1 artist to add to Lidarr\. Lidarr will process/),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("Showing 1–20 of 25 unmatched artists.")).toBeInTheDocument();
    expect(requestedOffsets).toEqual([0, 20, 0]);
  });

  it("renders track and playlist columns and requests server-side sorting", async () => {
    const requests: string[] = [];
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, ({ request }) => {
        requests.push(request.url);
        return HttpResponse.json(readyPreview());
      }),
    );
    const { container } = renderPage();

    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    const radioheadRow = screen.getByLabelText("Select Radiohead").closest("li");
    expect(radioheadRow).not.toBeNull();
    expect(within(radioheadRow as HTMLElement).getByText("2")).toBeInTheDocument();
    expect(within(radioheadRow as HTMLElement).getByText("3")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /sort by artist, currently ascending/i }),
    ).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);

    fireEvent.click(screen.getByRole("button", { name: /sort by tracks/i }));
    await waitFor(() => expect(requests).toHaveLength(2));
    const tracksAsc = new URL(requests[1], "http://test.local");
    expect(tracksAsc.searchParams.get("offset")).toBeNull();
    expect(tracksAsc.searchParams.get("sort_by")).toBe("tracks");
    expect(tracksAsc.searchParams.get("sort_order")).toBeNull();
    expect(
      await screen.findByRole("button", { name: /sort by tracks, currently ascending/i }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /sort by tracks/i }));
    await waitFor(() => expect(requests).toHaveLength(3));
    expect(new URL(requests[2], "http://test.local").searchParams.get("sort_order")).toBe("desc");
    expect(
      await screen.findByRole("button", { name: /sort by tracks, currently descending/i }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /sort by playlists/i }));
    await waitFor(() => expect(requests).toHaveLength(4));
    const playlistsAsc = new URL(requests[3], "http://test.local");
    expect(playlistsAsc.searchParams.get("sort_by")).toBe("playlists");
    expect(playlistsAsc.searchParams.get("sort_order")).toBeNull();
  });

  it("shows a loading failure with a retry that reloads the listing", async () => {
    installLidarr();
    let attempts = 0;
    server.use(
      http.post(PREVIEW_PATH, () => {
        attempts += 1;
        if (attempts === 1) {
          return HttpResponse.json(
            { detail: "Lidarr is temporarily unavailable." },
            { status: 503 },
          );
        }
        return HttpResponse.json(readyPreview());
      }),
    );
    const { container } = renderPage();

    expect(await screen.findByText("Lidarr is temporarily unavailable.")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    expect(attempts).toBe(2);
  });

  it("shows a stale-selection push error without claiming success", async () => {
    installLidarr();
    server.use(
      http.post(PREVIEW_PATH, () => HttpResponse.json(readyPreview())),
      http.post(PUSH_PATH, () =>
        HttpResponse.json(
          {
            detail:
              "A selected artist is no longer an unmatched local artist. Refresh Missing Artists.",
          },
          { status: 422 },
        ),
      ),
    );
    const { container } = renderPage();

    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Select Radiohead"));
    fireEvent.click(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" }));
    expect(await screen.findByText("Add 1 artist to Lidarr?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add artists" }));
    expect(
      await screen.findByText(
        "A selected artist is no longer an unmatched local artist. Refresh Missing Artists.",
      ),
    ).toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Select Radiohead")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });

  it("clears selection and reloads on connection change, then returns to the disabled state", async () => {
    let current = makeLidarrConnection({ revision: 2 });
    let previewCalls = 0;
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([LIDARR_INTEGRATION])),
      http.get(CONNECTIONS_PATH, () => HttpResponse.json([current])),
      http.post(PREVIEW_PATH, () => {
        previewCalls += 1;
        return HttpResponse.json(readyPreview());
      }),
    );
    const { client } = renderPage();

    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    expect(previewCalls).toBe(1);
    fireEvent.click(screen.getByLabelText("Select Radiohead"));
    expect(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" })).toBeEnabled();

    current = makeLidarrConnection({
      revision: 3,
      config: { base_url: "https://lidarr-2.example.test:8686" },
    });
    await client.invalidateQueries({ queryKey: QUERY_KEYS.integrationConnections("lidarr") });
    await waitFor(() => expect(previewCalls).toBe(2));
    expect(await screen.findByText("https://lidarr-2.example.test:8686")).toBeInTheDocument();
    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add 0 selected artists to Lidarr" })).toBeDisabled();
    expect(screen.getByLabelText("Select Radiohead")).not.toBeChecked();

    current = makeLidarrConnection({ revision: 4, enabled: false, state: "disabled" });
    await client.invalidateQueries({ queryKey: QUERY_KEYS.integrationConnections("lidarr") });
    expect(await screen.findByText("Lidarr connection is disabled")).toBeInTheDocument();
    expect(
      screen.queryByText("5 total unmatched artists · 5 on this page"),
    ).not.toBeInTheDocument();
    expect(previewCalls).toBe(2);
  });

  it("surfaces a circuit-open state without auto-previewing Lidarr", async () => {
    let previewCalls = 0;
    installLidarr(
      makeLidarrConnection({
        state: "circuit_open",
        last_error_code: "credential_rejected",
      }),
    );
    server.use(
      http.post(PREVIEW_PATH, () => {
        previewCalls += 1;
        return HttpResponse.json(readyPreview());
      }),
    );
    const { container } = renderPage();

    expect(await screen.findByText("Lidarr operations are paused")).toBeInTheDocument();
    expect(screen.getByText(/Lidarr rejected the API key/i)).toBeInTheDocument();
    expect(previewCalls).toBe(0);
    await expectNoSeriousAxeViolations(container);
  });

  it("refreshes connection metadata and the last add run when Refresh is clicked", async () => {
    let current = makeLidarrConnection();
    let previewCalls = 0;
    const previewUrls: string[] = [];
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([LIDARR_INTEGRATION])),
      http.get(CONNECTIONS_PATH, () => HttpResponse.json([current])),
      http.post(PREVIEW_PATH, ({ request }) => {
        previewCalls += 1;
        previewUrls.push(request.url);
        return HttpResponse.json(readyPreview());
      }),
    );
    renderPage();

    expect(
      await screen.findByText("5 total unmatched artists · 5 on this page"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Last add run:/)).not.toBeInTheDocument();

    current = makeLidarrConnection({
      last_add_run: {
        run_id: 9,
        state: "running",
        counts: { added: 1, failed: 0 },
        skipped: {},
        error_code: null,
        error_message: null,
        created_at: null,
        updated_at: null,
      },
    });
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(
      await screen.findByText("Last add run: #9 · running · added: 1, failed: 0"),
    ).toBeInTheDocument();
    await waitFor(() => expect(previewCalls).toBe(2));
    expect(new URL(previewUrls[0], "http://test.local").searchParams.get("refresh")).toBeNull();
    expect(new URL(previewUrls[1], "http://test.local").searchParams.get("refresh")).toBe("true");
  });
});
