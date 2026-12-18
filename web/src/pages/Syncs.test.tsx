import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { createQueryClient } from "../api/query-client";
import type { ScheduledSync } from "../api/schedules";
import { server } from "../test/server";
import { SyncsPage } from "./Syncs";

// Page-level pilot tests: the real QueryClient (retry disabled so error
// states settle fast) drives SyncsPage against stubbed wire handlers.
// The ScheduleForm's configured-targets read is stubbed defensively in
// case the closed modal mounts its form.

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={createTestClient()}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function sync(id: number, name: string): ScheduledSync {
  return {
    id,
    source: "youtube_music",
    target_ids: ["Plex"],
    source_url: `https://music.example.com/playlist?list=${id}`,
    target_playlist_name: name,
    schedule_interval: "daily",
    is_active: true,
    last_synced_at: null,
    next_sync_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    error_message: null,
    status: null,
  };
}

function stubConfiguredTargets() {
  server.use(http.get("/api/v1/targets/configured", () => HttpResponse.json(["Plex"])));
}

describe("SyncsPage (TanStack pilot)", () => {
  it("renders the schedules list from the query", async () => {
    stubConfiguredTargets();
    server.use(http.get("/api/v1/schedules/", () => HttpResponse.json([sync(1, "Favourites")])));

    render(<SyncsPage />, { wrapper: Wrapper });

    // Table cell + narrow card (pin renderCard) both render in jsdom.
    const matches = await screen.findAllByText("Favourites");
    expect(matches.length).toBeGreaterThan(0);
  });

  it("clears a load-error banner when Retry refetches successfully", async () => {
    stubConfiguredTargets();
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
    );

    render(<SyncsPage />, { wrapper: Wrapper });

    expect(await screen.findByText("boom")).toBeInTheDocument();

    server.use(http.get("/api/v1/schedules/", () => HttpResponse.json([sync(1, "Favourites")])));
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    expect((await screen.findAllByText("Favourites")).length).toBeGreaterThan(0);
    await waitFor(() => expect(screen.queryByText("boom")).not.toBeInTheDocument());
  });

  it("spins the sync-now icon while a schedule is in flight and clears it after a refetch", async () => {
    stubConfiguredTargets();
    let store: ScheduledSync[] = [{ ...sync(1, "Favourites"), status: "running" }];
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json(store)),
      http.put("/api/v1/schedules/:id", async ({ params, request }) => {
        const body = (await request.json()) as { is_active?: boolean };
        const current = store.find((s) => s.id === Number(params.id)) ?? sync(1, "Favourites");
        const updated: ScheduledSync = {
          ...current,
          ...body,
          // The in-flight run finished before the invalidated list refetch.
          status: null,
        };
        store = store.map((s) => (s.id === updated.id ? updated : s));
        return HttpResponse.json(updated);
      }),
    );

    render(<SyncsPage />, { wrapper: Wrapper });

    // Table row + narrow card each render a sync-now button; both spin.
    await waitFor(() => {
      const buttons = screen.getAllByRole("button", { name: "Sync now: Favourites" });
      expect(buttons.length).toBeGreaterThan(0);
      expect(
        buttons.every((button) =>
          button.querySelector("svg")?.classList.contains("motion-safe:animate-spin"),
        ),
      ).toBe(true);
    });

    // Pausing mutates and invalidates the list; the refetched payload has no
    // in-flight run, so the icons stop spinning.
    fireEvent.click(screen.getAllByRole("button", { name: "Pause: Favourites" })[0]);

    await waitFor(() => {
      const buttons = screen.getAllByRole("button", { name: "Sync now: Favourites" });
      expect(
        buttons.every(
          (button) => !button.querySelector("svg")?.classList.contains("motion-safe:animate-spin"),
        ),
      ).toBe(true);
    });
  });

  it("delete flow invalidates the list and the row disappears", async () => {
    stubConfiguredTargets();
    let store = [sync(1, "Favourites"), sync(2, "Chill Mix")];
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json(store)),
      http.delete("/api/v1/schedules/:id", ({ params }) => {
        store = store.filter((s) => s.id !== Number(params.id));
        return HttpResponse.json({ id: Number(params.id), success: true });
      }),
    );

    render(<SyncsPage />, { wrapper: Wrapper });

    expect((await screen.findAllByText("Favourites")).length).toBeGreaterThan(0);
    // Table row action + card action share the aria-label; either drives
    // the same delete flow, so click the first match.
    fireEvent.click(screen.getAllByRole("button", { name: "Delete: Favourites" })[0]);

    expect(await screen.findByText('Delete "Favourites"')).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(screen.queryByText("Favourites")).not.toBeInTheDocument());
    expect(screen.getAllByText("Chill Mix").length).toBeGreaterThan(0);
  });
});
