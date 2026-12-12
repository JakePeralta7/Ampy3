import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type SyncTracksResponse, syncsAPI } from "../api/syncs";
import { usePlaylistDetails } from "./usePlaylistDetails";

vi.mock("../api/syncs", () => ({
  syncsAPI: {
    getSyncTracks: vi.fn(),
    matchTrack: vi.fn(),
    getTaskStatus: vi.fn(),
    getSyncOpenUrl: vi.fn(),
  },
}));

const getSyncTracks = vi.mocked(syncsAPI.getSyncTracks);
const matchTrackApi = vi.mocked(syncsAPI.matchTrack);
const getTaskStatus = vi.mocked(syncsAPI.getTaskStatus);

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function details(playlistId: string): SyncTracksResponse {
  return { playlist_id: playlistId } as SyncTracksResponse;
}

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("usePlaylistDetails", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("ignores a slow response for a previously selected sync (sync-switch race)", async () => {
    const slow = deferred<SyncTracksResponse>();
    getSyncTracks.mockImplementationOnce(() => slow.promise);
    getSyncTracks.mockResolvedValueOnce(details("2"));

    const { result } = renderHook(() => usePlaylistDetails());

    await act(async () => {
      void result.current.fetchPlaylistTracks(1);
    });
    await act(async () => {
      await result.current.fetchPlaylistTracks(2);
    });
    expect(result.current.playlistDetails?.playlist_id).toBe("2");

    // The superseded request was aborted, and its late resolution is dropped.
    const firstSignal = getSyncTracks.mock.calls[0][1] as AbortSignal;
    expect(firstSignal.aborted).toBe(true);

    await act(async () => {
      slow.resolve(details("1"));
      await slow.promise;
    });
    expect(result.current.playlistDetails?.playlist_id).toBe("2");
  });

  it("drops an in-flight fetch when details are cleared", async () => {
    const slow = deferred<SyncTracksResponse>();
    getSyncTracks.mockImplementationOnce(() => slow.promise);

    const { result } = renderHook(() => usePlaylistDetails());
    await act(async () => {
      void result.current.fetchPlaylistTracks(1);
    });
    act(() => result.current.clearPlaylistDetails());

    await act(async () => {
      slow.resolve(details("1"));
      await slow.promise;
    });
    expect(result.current.playlistDetails).toBeNull();
  });

  it("surfaces a fetch failure as hook error only", async () => {
    getSyncTracks.mockRejectedValueOnce(new Error("boom"));

    const { result } = renderHook(() => usePlaylistDetails());
    await act(async () => {
      await result.current.fetchPlaylistTracks(1);
    });

    expect(result.current.playlistDetails).toBeNull();
    expect(result.current.error).toBe("boom");
    expect(result.current.loading).toBe(false);
  });

  function mockDispatch() {
    matchTrackApi.mockResolvedValue({ matched: false, message: "queued", task_id: "task-1" });
    getSyncTracks.mockResolvedValue(details("1"));
  }

  it("reports FAILURE distinctly instead of a generic completion", async () => {
    mockDispatch();
    getTaskStatus.mockResolvedValue({
      task_id: "task-1",
      status: "FAILURE",
      ready: true,
      result: "matcher exploded",
    });

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });

    expect(outcome).toEqual({ matched: false, message: "Match failed: matcher exploded" });
    // Single owner: the failure is returned as the outcome message, not set
    // as hook error (which PlaylistDetails used to toast a second time).
    expect(result.current.error).toBeNull();
  });

  it("reports REVOKED distinctly", async () => {
    mockDispatch();
    getTaskStatus.mockResolvedValue({
      task_id: "task-1",
      status: "REVOKED",
      ready: true,
      result: null,
    });

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });

    expect(outcome?.matched).toBe(false);
    expect(outcome?.message).toContain("cancelled");
  });

  it("reports RULE_CONFIG_ERROR as a configuration problem, not a no-match", async () => {
    mockDispatch();
    getTaskStatus.mockResolvedValue({
      task_id: "task-1",
      status: "SUCCESS",
      ready: true,
      result: { status: "RULE_CONFIG_ERROR", sync_id: 1 },
    });

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });

    expect(outcome?.matched).toBe(false);
    expect(outcome?.message).toContain("configuration");
  });

  it("keeps polling while ready is false (aggregated DISPATCHED) until terminal", async () => {
    mockDispatch();
    getTaskStatus
      .mockResolvedValueOnce({
        task_id: "task-1",
        status: "RUNNING",
        ready: false,
        result: { status: "DISPATCHED", targets: [{ target_id: "Plex", status: "running" }] },
      })
      .mockResolvedValueOnce({
        task_id: "task-1",
        status: "RUNNING",
        ready: false,
        result: { status: "DISPATCHED", targets: [{ target_id: "Plex", status: "running" }] },
      })
      .mockResolvedValueOnce({
        task_id: "task-1",
        status: "SUCCESS",
        ready: true,
        result: {
          status: "DISPATCHED",
          targets: [{ target_id: "Plex", status: "completed", matched_count: 1, failed_count: 0 }],
        },
      });

    const { result } = renderHook(() => usePlaylistDetails());
    let settled = false;
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        settled = true;
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(1000);
    });

    // Two non-terminal polls: no premature "Match completed".
    expect(settled).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(settled).toBe(true);
    expect(outcome).toEqual({ matched: true, message: "Track matched" });
  });

  it("retries transient polling errors and still reaches the result", async () => {
    mockDispatch();
    getTaskStatus
      .mockRejectedValueOnce(new Error("network blip"))
      .mockRejectedValueOnce(new Error("network blip"))
      .mockResolvedValueOnce({
        task_id: "task-1",
        status: "SUCCESS",
        ready: true,
        result: { matched: true, message: "found it", score: 0.9 },
      });

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(1500);
    });

    expect(outcome).toEqual({ matched: true, message: "found it", score: 0.9 });
  });

  it("gives up distinctly after repeated polling errors, not as a no-match", async () => {
    mockDispatch();
    getTaskStatus.mockRejectedValue(new Error("status endpoint down"));

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(3000);
    });

    expect(outcome?.matched).toBe(false);
    expect(outcome?.message).toBe("status endpoint down");
  });

  it("times out with a distinct message after the long deadline", async () => {
    mockDispatch();
    getTaskStatus.mockResolvedValue({
      task_id: "task-1",
      status: "STARTED",
      ready: false,
      result: null,
    });

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "k", { title: "Song" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(121_000);
    });

    expect(outcome?.matched).toBe(false);
    expect(outcome?.message).toContain("timed out");
  });

  it("does not set hook error for a match API failure (single toast owner upstream)", async () => {
    matchTrackApi.mockRejectedValue(new Error("dispatch failed"));

    const { result } = renderHook(() => usePlaylistDetails());
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      outcome = await result.current.matchTrack(1, "k", { title: "Song" });
    });

    expect(outcome).toEqual({ matched: false, message: "dispatch failed" });
    expect(result.current.error).toBeNull();
    await flushMicrotasks();
  });
});
