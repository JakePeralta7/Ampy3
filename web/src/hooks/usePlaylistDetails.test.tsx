import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../api/query-client";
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

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });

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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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
    getSyncTracks.mockRejectedValue(new Error("boom"));

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    await act(async () => {
      await result.current.fetchPlaylistTracks(1);
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.playlistDetails).toBeNull();
    expect(result.current.error).toBe("boom");
    expect(result.current.loading).toBe(false);
  });

  it("clears a tracks load error when a retry fetch succeeds", async () => {
    getSyncTracks.mockRejectedValue(new Error("boom"));

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    await act(async () => {
      await result.current.fetchPlaylistTracks(1);
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.error).toBe("boom");
    expect(result.current.playlistDetails).toBeNull();

    getSyncTracks.mockResolvedValue(details("1"));
    await act(async () => {
      await result.current.fetchPlaylistTracks(1);
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.playlistDetails?.playlist_id).toBe("1");
    expect(result.current.error).toBeNull();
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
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

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      outcome = await result.current.matchTrack(1, "k", { title: "Song" });
    });

    expect(outcome).toEqual({ matched: false, message: "dispatch failed" });
    expect(result.current.error).toBeNull();
    await flushMicrotasks();
  });

  it("runs matches for different tracks concurrently without either aborting the other", async () => {
    matchTrackApi.mockImplementation(async (_syncId, input) => ({
      matched: false,
      message: "queued",
      task_id: input.title === "Song A" ? "task-a" : "task-b",
    }));
    getTaskStatus.mockImplementation(async (taskId) =>
      taskId === "task-a"
        ? {
            task_id: "task-a",
            status: "SUCCESS",
            ready: true,
            result: { matched: true, message: "A found", score: 0.8 },
          }
        : {
            task_id: "task-b",
            status: "SUCCESS",
            ready: true,
            result: { matched: false, message: "B no match" },
          },
    );
    getSyncTracks.mockResolvedValue(details("1"));

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    let outcomeA: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    let outcomeB: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "key-a", { title: "Song A" }).then((o) => {
        outcomeA = o;
      });
      void result.current.matchTrack(1, "key-b", { title: "Song B" }).then((o) => {
        outcomeB = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });

    expect(outcomeA).toEqual({ matched: true, message: "A found", score: 0.8 });
    expect(outcomeB).toEqual({ matched: false, message: "B no match", score: null });
    // Neither attempt's controller was aborted by the other.
    const signalA = matchTrackApi.mock.calls[0][4] as AbortSignal;
    const signalB = matchTrackApi.mock.calls[1][4] as AbortSignal;
    expect(signalA.aborted).toBe(false);
    expect(signalB.aborted).toBe(false);
    expect(result.current.matchingTracks.size).toBe(0);
  });

  it("same-track re-match supersedes only itself, silently", async () => {
    const firstDispatch = deferred<{ matched: boolean; message: string; task_id: string }>();
    matchTrackApi
      .mockImplementationOnce(() => firstDispatch.promise)
      .mockResolvedValueOnce({ matched: false, message: "queued", task_id: "task-2" });
    getTaskStatus.mockResolvedValue({
      task_id: "task-2",
      status: "SUCCESS",
      ready: true,
      result: { matched: true, message: "second attempt found it" },
    });
    getSyncTracks.mockResolvedValue(details("1"));

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    let first: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    let second: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "key-a", { title: "Song A" }).then((o) => {
        first = o;
      });
      void result.current.matchTrack(1, "key-a", { title: "Song A" }).then((o) => {
        second = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });

    // The second attempt completed normally...
    expect(second).toEqual({ matched: true, message: "second attempt found it", score: null });
    // ...and the first dispatch's signal was the one aborted.
    const signalFirst = matchTrackApi.mock.calls[0][4] as AbortSignal;
    const signalSecond = matchTrackApi.mock.calls[1][4] as AbortSignal;
    expect(signalFirst.aborted).toBe(true);
    expect(signalSecond.aborted).toBe(false);

    await act(async () => {
      firstDispatch.resolve({ matched: false, message: "queued", task_id: "task-1" });
      await firstDispatch.promise;
      await Promise.resolve();
    });
    expect(first).toEqual({ matched: false, message: "Match cancelled", superseded: true });
    expect(result.current.matchingTracks.size).toBe(0);
  });

  it("sync switch mid-match invalidates the match silently with no stale writes", async () => {
    matchTrackApi.mockResolvedValue({ matched: false, message: "queued", task_id: "task-1" });
    getTaskStatus.mockResolvedValue({
      task_id: "task-1",
      status: "STARTED",
      ready: false,
      result: null,
    });
    getSyncTracks.mockImplementation(async (syncId) => details(String(syncId)));

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "key-a", { title: "Song A" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(outcome).toBeUndefined();

    // Switch syncs: the old sync's match is dropped without a cancellation.
    await act(async () => {
      await result.current.fetchPlaylistTracks(2);
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(outcome).toEqual({ matched: false, message: "Match cancelled", superseded: true });
    expect(result.current.playlistDetails?.playlist_id).toBe("2");
    expect(result.current.error).toBeNull();
    expect(result.current.matchingTracks.size).toBe(0);
    const matchSignal = matchTrackApi.mock.calls[0][4] as AbortSignal;
    expect(matchSignal.aborted).toBe(true);
  });

  it("clearing details mid-match invalidates the match silently", async () => {
    matchTrackApi.mockResolvedValue({ matched: false, message: "queued", task_id: "task-1" });
    getTaskStatus.mockResolvedValue({
      task_id: "task-1",
      status: "STARTED",
      ready: false,
      result: null,
    });

    const { result } = renderHook(() => usePlaylistDetails(), { wrapper: freshWrapper() });
    let outcome: Awaited<ReturnType<typeof result.current.matchTrack>> | undefined;
    await act(async () => {
      void result.current.matchTrack(1, "key-a", { title: "Song A" }).then((o) => {
        outcome = o;
      });
      await vi.advanceTimersByTimeAsync(500);
    });

    act(() => result.current.clearPlaylistDetails());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(outcome).toEqual({ matched: false, message: "Match cancelled", superseded: true });
    expect(result.current.playlistDetails).toBeNull();
    expect(result.current.matchingTracks.size).toBe(0);
  });
});
