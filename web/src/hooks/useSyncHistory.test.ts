import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type SyncRun, syncsAPI } from "../api/syncs";
import { useSyncHistory } from "./useSyncHistory";

vi.mock("../api/syncs", () => ({
  syncsAPI: {
    getSyncHistory: vi.fn(),
    getSyncPipeline: vi.fn(),
    getSyncDiff: vi.fn(),
  },
}));

const getSyncHistory = vi.mocked(syncsAPI.getSyncHistory);
const getSyncPipeline = vi.mocked(syncsAPI.getSyncPipeline);

function makeRun(id: number): SyncRun {
  return {
    id,
    sync_id: 1,
    target_id: "Plex",
    status: "completed",
    matched_count: 1,
    failed_count: 0,
    error: null,
    created_at: "2026-01-01T00:00:00Z",
  };
}

// Newest-first dataset ending at id 1 (highest id is the newest run).
function makeDataset(count: number): SyncRun[] {
  return Array.from({ length: count }, (_, i) => makeRun(count - i));
}

async function flushMicrotasks() {
  await act(async () => {
    for (let i = 0; i < 10; i++) {
      await Promise.resolve();
    }
  });
}

describe("useSyncHistory pagination", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    getSyncPipeline.mockResolvedValue({
      sync_id: 1,
      source: "deezer",
      playlist_title: "Mix",
      track_count: 0,
      orchestrator: {
        task_id: null,
        status: "completed",
        label: "Fetch Deezer",
        detail: null,
        started_at: null,
        completed_at: null,
      },
      targets: [],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("reports hasMoreRuns only when a full first page was returned", async () => {
    getSyncHistory.mockResolvedValue(makeDataset(250).slice(0, 200));

    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();

    expect(result.current.runs).toHaveLength(200);
    expect(result.current.hasMoreRuns).toBe(true);
    expect(getSyncHistory).toHaveBeenCalledWith(1, { limit: 200, offset: 0 });
  });

  it("hides older-run paging for a short first page (<= 200 runs unchanged)", async () => {
    getSyncHistory.mockResolvedValue(makeDataset(3));

    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();

    expect(result.current.runs).toHaveLength(3);
    expect(result.current.hasMoreRuns).toBe(false);
  });

  it("loadOlderRuns appends the next offset page and clears hasMoreRuns", async () => {
    const dataset = makeDataset(250);
    getSyncHistory.mockImplementation(async (_syncId, options) => {
      const offset = options?.offset ?? 0;
      const limit = options?.limit ?? 200;
      return dataset.slice(offset, offset + limit);
    });

    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();
    expect(result.current.hasMoreRuns).toBe(true);

    await act(async () => {
      await result.current.loadOlderRuns();
    });

    expect(getSyncHistory).toHaveBeenLastCalledWith(1, { limit: 200, offset: 200 });
    expect(result.current.runs).toHaveLength(250);
    expect(result.current.hasMoreRuns).toBe(false);
    expect(result.current.loadingOlderRuns).toBe(false);
    // Order preserved: newest first, oldest last, ids unique.
    expect(result.current.runs[0]?.id).toBe(250);
    expect(result.current.runs[result.current.runs.length - 1]?.id).toBe(1);
    expect(new Set(result.current.runs.map((run) => run.id)).size).toBe(250);
  });

  it("loadOlderRuns dedupes runs that shifted into the next page", async () => {
    const initial = makeDataset(200);
    getSyncHistory
      .mockResolvedValueOnce(initial)
      // A new run landed meanwhile, shifting the offset window by one:
      // the page starts with the last already-loaded run again.
      .mockResolvedValueOnce(makeDataset(51));

    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();
    expect(result.current.runs).toHaveLength(200);

    await act(async () => {
      await result.current.loadOlderRuns();
    });

    const ids = result.current.runs.map((run) => run.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids).toContain(1);
    expect(result.current.hasMoreRuns).toBe(false);
  });

  it("loadOlderRuns failure keeps loaded runs and surfaces an inline error", async () => {
    getSyncHistory.mockResolvedValue(makeDataset(200));
    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();
    expect(result.current.hasMoreRuns).toBe(true);

    getSyncHistory.mockRejectedValueOnce(new Error("boom"));
    await act(async () => {
      await result.current.loadOlderRuns();
    });

    expect(result.current.runs).toHaveLength(200);
    expect(result.current.hasMoreRuns).toBe(true);
    expect(result.current.loadingOlderRuns).toBe(false);
    expect(result.current.olderRunsError).toBe("Failed to load older runs");
    // The main history error stays unset so the view is not blanked.
    expect(result.current.error).toBeNull();
  });

  // The real backend rejects limit > 1000 (FastAPI le=1000); this mock
  // enforces the same cap by throwing like apiRequest does on non-OK.
  function mockCappedHistory(dataset: SyncRun[], shouldFail?: (offset: number) => boolean) {
    const calls: { limit?: number; offset?: number }[] = [];
    getSyncHistory.mockImplementation(async (_syncId, options) => {
      const limit = options?.limit ?? 200;
      const offset = options?.offset ?? 0;
      calls.push({ limit, offset });
      if (limit > 1000) throw new Error("422: limit too large");
      if (shouldFail?.(offset)) throw new Error("chunk boom");
      return dataset.slice(offset, offset + limit);
    });
    return calls;
  }

  it("polls a >1000 loaded window in capped chunks and retains all runs", async () => {
    const calls = mockCappedHistory(makeDataset(1250));

    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await result.current.loadOlderRuns();
      });
    }
    expect(result.current.runs).toHaveLength(1200);
    expect(calls.every((call) => (call.limit ?? 0) <= 1000)).toBe(true);

    calls.length = 0;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    await flushMicrotasks();

    // No request exceeded the backend cap; the 1200-run window was
    // refetched as 1000 + 200 chunks and every run was retained.
    expect(calls).toEqual([
      { limit: 1000, offset: 0 },
      { limit: 200, offset: 1000 },
    ]);
    expect(result.current.error).toBeNull();
    expect(result.current.runs).toHaveLength(1200);
    expect(result.current.runs[0]?.id).toBe(1250);
    expect(result.current.runs[result.current.runs.length - 1]?.id).toBe(51);
    expect(new Set(result.current.runs.map((run) => run.id)).size).toBe(1200);
    expect(result.current.hasMoreRuns).toBe(true);
  });

  it("mid-chunk poller failure keeps the loaded view intact and recovers", async () => {
    let failLateChunks = false;
    const calls = mockCappedHistory(makeDataset(1200), (offset) =>
      failLateChunks ? offset >= 1000 : false,
    );

    const { result } = renderHook(() => useSyncHistory(1));
    await flushMicrotasks();
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await result.current.loadOlderRuns();
      });
    }
    expect(result.current.runs).toHaveLength(1200);

    // The second chunk of the next poll fails: the partial refetch is
    // discarded, loaded runs stay on screen, no error blanks the view.
    failLateChunks = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    await flushMicrotasks();
    expect(result.current.runs).toHaveLength(1200);
    expect(result.current.error).toBeNull();
    expect(result.current.olderRunsError).toBeNull();
    expect(result.current.hasMoreRuns).toBe(true);

    // Once the failure clears the next tick succeeds (not wedged).
    failLateChunks = false;
    calls.length = 0;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    await flushMicrotasks();
    expect(result.current.error).toBeNull();
    expect(result.current.runs).toHaveLength(1200);
    expect(calls).toEqual([
      { limit: 1000, offset: 0 },
      { limit: 200, offset: 1000 },
    ]);
  });
});
