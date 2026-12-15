import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { createQueryClient } from "../api/query-client";
import { QUERY_KEYS } from "../api/query-keys";
import type { ScheduledSync } from "../api/schedules";
import { scheduledSyncsAPI } from "../api/schedules";
import { server } from "../test/server";
import { useScheduledSyncs } from "./useScheduledSyncs";

// MSW-backed QueryClient-level tests for the scheduled-syncs pilot: the
// real QueryClient (retry disabled per test client so error states settle
// immediately) drives useScheduledSyncs against stubbed wire handlers with
// a mutable backing store, mirroring the client.msw.test.ts exemplar.

function createTestClient() {
  const client = createQueryClient();
  // Retry disabled so error states settle fast; the rest mirrors
  // createQueryClient (production defaults are asserted directly in
  // ../api/query-client.test.ts, and setDefaultOptions replaces the
  // queries object rather than merging it).
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

// Module-level wrapper component (biome: no components defined inside
// functions); freshWrapper swaps in a fresh client per test.
const clientHolder: { current: ReturnType<typeof createTestClient> } = {
  current: createTestClient(),
};

function Wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={clientHolder.current}>{children}</QueryClientProvider>;
}

function freshWrapper() {
  clientHolder.current = createTestClient();
  return Wrapper;
}

function sync(id: number, overrides: Partial<ScheduledSync> = {}): ScheduledSync {
  return {
    id,
    source: "youtube_music",
    target_ids: ["Plex"],
    source_url: `https://music.example.com/playlist?list=${id}`,
    target_playlist_name: `Playlist ${id}`,
    schedule_interval: "daily",
    is_active: true,
    last_synced_at: null,
    next_sync_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    error_message: null,
    status: null,
    ...overrides,
  };
}

describe("useScheduledSyncs (TanStack pilot)", () => {
  it("loads the schedules list through the real client", async () => {
    server.use(http.get("/api/v1/schedules/", () => HttpResponse.json([sync(1), sync(2)])));
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.syncs).toHaveLength(2));
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.lastUpdated).toBeInstanceOf(Date);
  });

  it("resolves an empty list as empty data (the empty state source)", async () => {
    server.use(http.get("/api/v1/schedules/", () => HttpResponse.json([])));
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.syncs).toEqual([]);
    expect(result.current.error).toBeNull();
  });

  it("surfaces a load failure as the mapped error string", async () => {
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
    );
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(result.current.loading).toBe(false);
    expect(result.current.syncs).toEqual([]);
  });

  it("clears a load error when a retry refetch succeeds (error-clearing parity)", async () => {
    // Parity equivalent of the old load(): it cleared its error state on
    // every fetch, so a successful retry dropped the banner. TanStack
    // resets the query error on success; this guards that seam.
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
    );
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.error).toBe("boom"));

    server.use(http.get("/api/v1/schedules/", () => HttpResponse.json([sync(1)])));
    await act(async () => {
      await result.current.refetch(true);
    });

    await waitFor(() => expect(result.current.syncs).toHaveLength(1));
    expect(result.current.error).toBeNull();
  });

  it("serves a remount within staleTime from cache without refetching", async () => {
    let getCalls = 0;
    server.use(
      http.get("/api/v1/schedules/", () => {
        getCalls += 1;
        return HttpResponse.json([sync(1)]);
      }),
    );
    const wrapper = freshWrapper();
    const first = renderHook(() => useScheduledSyncs(), { wrapper });
    await waitFor(() => expect(first.result.current.syncs).toHaveLength(1));
    first.unmount();

    const second = renderHook(() => useScheduledSyncs(), { wrapper });
    await waitFor(() => expect(second.result.current.syncs).toHaveLength(1));
    expect(getCalls).toBe(1);
  });

  it("create invalidates and refetches the mounted list", async () => {
    let store = [sync(1)];
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json(store)),
      http.post("/api/v1/schedules/", async ({ request }) => {
        const body = (await request.json()) as {
          source: string;
          target_ids: string[];
          source_url: string;
          target_playlist_name: string;
          schedule_interval: string;
        };
        const created = sync(2, { ...body, last_synced_at: null });
        store = [created, ...store];
        return HttpResponse.json(created);
      }),
    );
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.syncs).toHaveLength(1));

    let created: ScheduledSync | undefined;
    await act(async () => {
      created = await result.current.createSync({
        source: "youtube_music",
        target_ids: ["Plex"],
        source_url: "https://music.example.com/playlist?list=new",
        target_playlist_name: "New Mix",
        schedule_interval: "daily",
      });
    });

    expect(created?.target_playlist_name).toBe("New Mix");
    await waitFor(() => expect(result.current.syncs).toHaveLength(2));
    expect(result.current.syncs.map((s) => s.target_playlist_name)).toContain("New Mix");
  });

  it("delete invalidates and refetches the mounted list", async () => {
    let store = [sync(1), sync(2)];
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json(store)),
      http.delete("/api/v1/schedules/:id", ({ params }) => {
        store = store.filter((s) => s.id !== Number(params.id));
        return HttpResponse.json({ id: Number(params.id), success: true });
      }),
    );
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.syncs).toHaveLength(2));

    await act(async () => {
      await result.current.deleteSync(1);
    });

    await waitFor(() => expect(result.current.syncs).toHaveLength(1));
    expect(result.current.syncs[0]?.id).toBe(2);
  });

  it("a failed mutation throws to the caller and does not set the load error", async () => {
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json([sync(1)])),
      http.post("/api/v1/schedules/", () => HttpResponse.json({ detail: "nope" }, { status: 500 })),
    );
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.syncs).toHaveLength(1));

    let failure: unknown;
    await act(async () => {
      try {
        await result.current.createSync({
          source: "youtube_music",
          target_ids: ["Plex"],
          source_url: "https://music.example.com/playlist?list=new",
          target_playlist_name: "New Mix",
          schedule_interval: "daily",
        });
      } catch (err) {
        failure = err;
      }
    });

    expect(failure).toBeInstanceOf(Error);
    expect((failure as Error).message).toBe("nope");
    expect(result.current.error).toBeNull();
    expect(result.current.syncs).toHaveLength(1);
  });

  it("triggerSyncNow returns the task id, holds refreshing, and stops fast polling once the run lands", async () => {
    server.use(
      http.get("/api/v1/schedules/", () => HttpResponse.json([sync(1)])),
      http.post("/api/v1/schedules/:id/sync-now", () =>
        HttpResponse.json({ task_id: "task-1", message: "queued" }),
      ),
    );
    const { result } = renderHook(() => useScheduledSyncs(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.syncs).toHaveLength(1));

    let taskId: string | undefined;
    await act(async () => {
      taskId = await result.current.triggerSyncNow(1);
    });
    expect(taskId).toBe("task-1");
    await waitFor(() => expect(result.current.refreshing).toBe(true));

    // The landed run arrives via the fast-poll refetch; simulate its cache
    // update (last_synced_at moved) and expect the fast poll to stop.
    act(() => {
      clientHolder.current.setQueryData(QUERY_KEYS.scheduledSyncs, [
        sync(1, { last_synced_at: "2026-12-15T00:00:00Z" }),
      ]);
    });
    await waitFor(() => expect(result.current.refreshing).toBe(false));
  });

  it("threads an aborted signal through the schedules read to fetch", async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(scheduledSyncsAPI.listScheduledSyncs(false, controller.signal)).rejects.toThrow(
      "Request cancelled",
    );
  });
});
