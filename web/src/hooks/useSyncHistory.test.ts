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
});
