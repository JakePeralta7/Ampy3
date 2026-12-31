import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetUnauthorized } from "../lib/authEvents";
import {
  applyDelta,
  applySnapshot,
  getDashboardWebSocketUrl,
  parseDashboardMessage,
  useDashboardRealtime,
} from "./useDashboardRealtime";

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;

  readonly url: string;
  readyState = MockWebSocket.CONNECTING;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  close = vi.fn((code = 1000, reason = "") => {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.({ code, reason } as CloseEvent);
  });
  send = vi.fn();

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  serverOpen() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  serverMessage(data: unknown) {
    this.onmessage?.({ data: JSON.stringify(data) } as MessageEvent<string>);
  }

  serverClose(code = 1006, reason = "") {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.({ code, reason } as CloseEvent);
  }
}

const baseSchedule = {
  source: "youtube_music",
  target_ids: ["Plex"],
  source_url: "https://music.youtube.com/playlist?list=a",
  target_playlist_name: "Morning Mix",
  schedule_interval: "daily",
  is_active: true,
  last_synced_at: "2026-01-01T06:00:00+00:00",
  next_sync_at: "2026-01-02T06:00:00+00:00",
  created_at: "2025-12-01T10:00:00+00:00",
  updated_at: "2026-01-01T06:00:00+00:00",
  error_message: null,
  status: null as "running" | null,
};

describe("dashboard realtime protocol helpers", () => {
  it("builds a same-origin dashboard websocket URL", () => {
    expect(getDashboardWebSocketUrl({ protocol: "https:", host: "ampy.example" })).toBe(
      "wss://ampy.example/api/v1/ws/dashboard",
    );
    expect(getDashboardWebSocketUrl({ protocol: "http:", host: "localhost:5173" })).toBe(
      "ws://localhost:5173/api/v1/ws/dashboard",
    );
  });

  it("parses valid v1 dashboard messages and ignores invalid ones", () => {
    const snapshot = parseDashboardMessage(
      JSON.stringify({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: { schedules: [], sources: [], generated_at: "2026-01-01T00:00:00+00:00" },
      }),
    );
    expect(snapshot?.type).toBe("dashboard.snapshot");
    expect(parseDashboardMessage("not json")).toBeNull();
    expect(
      parseDashboardMessage(
        JSON.stringify({ v: 2, type: "dashboard.snapshot", topic: "dashboard", ts: "x", data: {} }),
      ),
    ).toBeNull();
    expect(
      parseDashboardMessage(
        JSON.stringify({ v: 1, type: "dashboard.snapshot", topic: "other", ts: "x", data: {} }),
      ),
    ).toBeNull();
  });

  it("applies snapshots as authoritative state", () => {
    const state = applySnapshot({
      schedules: [{ ...baseSchedule, id: 1 }],
      sources: [{ id: "youtube_music", name: "YouTube Music" }],
      generated_at: "2026-01-01T00:00:00+00:00",
    });
    expect(state.schedules).toHaveLength(1);
    expect(state.sources[0]?.name).toBe("YouTube Music");
    expect(state.generatedAt).toBe("2026-01-01T00:00:00+00:00");
  });

  it("applies deltas as atomic upserts/deletes", () => {
    const next = applyDelta(
      [
        { ...baseSchedule, id: 1, target_playlist_name: "Old" },
        { ...baseSchedule, id: 2, target_playlist_name: "Delete me" },
      ],
      {
        upserts: [
          { ...baseSchedule, id: 1, target_playlist_name: "New" },
          { ...baseSchedule, id: 3, target_playlist_name: "Added" },
        ],
        deleted_ids: [2],
        generated_at: "2026-01-01T00:01:00+00:00",
      },
    );
    expect(next.map((s) => s.id).sort()).toEqual([1, 3]);
    expect(next.find((s) => s.id === 1)?.target_playlist_name).toBe("New");
    expect(next.find((s) => s.id === 2)).toBeUndefined();
  });
});

describe("useDashboardRealtime", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    resetUnauthorized();
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("connects, receives snapshot, then applies delta updates", async () => {
    const { result } = renderHook(() => useDashboardRealtime());
    expect(result.current.status).toBe("connecting");

    const ws = MockWebSocket.instances[0];
    expect(ws?.url).toContain("/api/v1/ws/dashboard");

    act(() => {
      ws.serverOpen();
      ws.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 1, status: null }],
          sources: [{ id: "youtube_music", name: "YouTube Music" }],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      });
    });

    await waitFor(() => expect(result.current.status).toBe("connected"));
    expect(result.current.schedules).toHaveLength(1);
    expect(result.current.sources[0]?.name).toBe("YouTube Music");

    act(() => {
      ws.serverMessage({
        v: 1,
        type: "dashboard.delta",
        topic: "dashboard",
        ts: "2026-01-01T00:00:05+00:00",
        data: {
          upserts: [{ ...baseSchedule, id: 1, status: "running" }],
          deleted_ids: [],
          generated_at: "2026-01-01T00:00:05+00:00",
        },
      });
    });

    await waitFor(() => expect(result.current.schedules[0]?.status).toBe("running"));
    expect(result.current.generatedAt).toBe("2026-01-01T00:00:05+00:00");
  });

  it("ignores unknown message types and malformed payloads", async () => {
    const { result } = renderHook(() => useDashboardRealtime());
    const ws = MockWebSocket.instances[0];
    act(() => {
      ws.serverOpen();
      ws.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 1 }],
          sources: [],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      });
    });
    await waitFor(() => expect(result.current.schedules).toHaveLength(1));

    act(() => {
      ws.onmessage?.({ data: "{not json" } as MessageEvent<string>);
      ws.serverMessage({
        v: 1,
        type: "dashboard.future",
        topic: "dashboard",
        ts: "2026-01-01T00:00:06+00:00",
        data: { foo: "bar" },
      });
    });

    expect(result.current.schedules).toHaveLength(1);
    expect(result.current.generatedAt).toBe("2026-01-01T00:00:00+00:00");
  });

  it("records heartbeat as liveness without changing snapshot data", async () => {
    const { result } = renderHook(() => useDashboardRealtime());
    const ws = MockWebSocket.instances[0];
    act(() => {
      ws.serverOpen();
      ws.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 1 }],
          sources: [],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      });
    });
    await waitFor(() => expect(result.current.status).toBe("connected"));

    act(() => {
      ws.serverMessage({
        v: 1,
        type: "dashboard.heartbeat",
        topic: "dashboard",
        ts: "2026-01-01T00:00:30+00:00",
        data: { server_time: "2026-01-01T00:00:30+00:00" },
      });
    });

    await waitFor(() => expect(result.current.lastHeartbeatAt).not.toBeNull());
    expect(result.current.schedules).toHaveLength(1);
  });

  it("reconnects after overflow close and resyncs from a fresh snapshot", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useDashboardRealtime());
    const ws1 = MockWebSocket.instances[0];

    await act(async () => {
      ws1.serverOpen();
      ws1.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 1 }],
          sources: [],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      });
    });
    expect(result.current.schedules).toHaveLength(1);

    await act(async () => {
      ws1.serverClose(1011, "Outbound buffer overflow");
    });
    expect(result.current.status).toBe("reconnecting");
    expect(result.current.schedules).toHaveLength(0);
    expect(result.current.error).toMatch(/fell behind/i);

    await act(async () => {
      vi.advanceTimersByTime(1_000);
    });

    const ws2 = MockWebSocket.instances[1];
    expect(ws2).toBeDefined();
    await act(async () => {
      ws2.serverOpen();
      ws2.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:01:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 2 }],
          sources: [],
          generated_at: "2026-01-01T00:01:00+00:00",
        },
      });
    });

    expect(result.current.status).toBe("connected");
    expect(result.current.schedules[0]?.id).toBe(2);
  });

  it("surfaces auth failure and does not reconnect loop", async () => {
    const dispatchSpy = vi.spyOn(window, "dispatchEvent");
    const { result } = renderHook(() => useDashboardRealtime());
    const ws = MockWebSocket.instances[0];

    act(() => {
      ws.serverOpen();
      ws.serverClose(4001, "Unauthorized");
    });

    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(result.current.error).toMatch(/session/i);
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(dispatchSpy).toHaveBeenCalled();
  });

  it("surfaces origin rejection without reconnect loop", async () => {
    const { result } = renderHook(() => useDashboardRealtime());
    const ws = MockWebSocket.instances[0];
    act(() => {
      ws.serverOpen();
      ws.serverClose(4004, "Bad Origin");
    });
    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(result.current.error).toMatch(/origin/i);
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  it("clears stale snapshot on session-expired terminal close and emits unauthorized", async () => {
    const unauthorizedEvents: Event[] = [];
    const onUnauthorized = (event: Event) => unauthorizedEvents.push(event);
    window.addEventListener("ampy3:unauthorized", onUnauthorized);
    const { result } = renderHook(() => useDashboardRealtime());
    const ws = MockWebSocket.instances[0];

    await act(async () => {
      ws.serverOpen();
      ws.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 1 }],
          sources: [{ id: "youtube_music", name: "YouTube Music" }],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      });
    });
    expect(result.current.schedules).toHaveLength(1);

    act(() => {
      ws.serverClose(4005, "Session expired");
    });

    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(result.current.error).toMatch(/session expired/i);
    expect(result.current.schedules).toEqual([]);
    expect(result.current.sources).toEqual([]);
    expect(result.current.generatedAt).toBeNull();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(unauthorizedEvents.length).toBeGreaterThan(0);
    window.removeEventListener("ampy3:unauthorized", onUnauthorized);
  });

  it("marks an open socket without messages as stale and reconnects with a fresh snapshot", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useDashboardRealtime());
    const ws1 = MockWebSocket.instances[0];

    await act(async () => {
      ws1.serverOpen();
    });
    expect(result.current.status).toBe("connected");
    expect(MockWebSocket.instances).toHaveLength(1);

    // No snapshot/heartbeat arrives; stale monitor should force reconnect.
    await act(async () => {
      vi.advanceTimersByTime(80_000);
    });

    const ws2 = MockWebSocket.instances.at(-1);
    if (!ws2) throw new Error("expected reconnect websocket");
    expect(["connecting", "reconnecting"]).toContain(result.current.status);

    await act(async () => {
      ws2.serverOpen();
      ws2.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:02:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 9 }],
          sources: [],
          generated_at: "2026-01-01T00:02:00+00:00",
        },
      });
    });

    expect(result.current.status).toBe("connected");
    expect(result.current.schedules[0]?.id).toBe(9);
  });

  it("uses backoff for unstable opens and resets after a stable snapshot", async () => {
    vi.useFakeTimers();
    renderHook(() => useDashboardRealtime());
    const ws1 = MockWebSocket.instances[0];

    await act(async () => {
      ws1.serverOpen();
      ws1.serverClose(1006, "drop");
    });
    expect(MockWebSocket.instances).toHaveLength(1);

    await act(async () => {
      vi.advanceTimersByTime(999);
    });
    expect(MockWebSocket.instances).toHaveLength(1);
    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    expect(MockWebSocket.instances).toHaveLength(2);

    const ws2 = MockWebSocket.instances[1];
    await act(async () => {
      ws2.serverOpen();
      ws2.serverClose(1006, "drop again");
    });

    await act(async () => {
      vi.advanceTimersByTime(1999);
    });
    expect(MockWebSocket.instances).toHaveLength(2);
    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    expect(MockWebSocket.instances).toHaveLength(3);

    // A successful snapshot proves health and resets backoff.
    const ws3 = MockWebSocket.instances[2];
    await act(async () => {
      ws3.serverOpen();
      ws3.serverMessage({
        v: 1,
        type: "dashboard.snapshot",
        topic: "dashboard",
        ts: "2026-01-01T00:00:00+00:00",
        data: {
          schedules: [{ ...baseSchedule, id: 1 }],
          sources: [],
          generated_at: "2026-01-01T00:00:00+00:00",
        },
      });
    });
    await act(async () => {
      ws3.serverClose(1006, "drop after snapshot");
    });
    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(MockWebSocket.instances).toHaveLength(4);
  });
});
