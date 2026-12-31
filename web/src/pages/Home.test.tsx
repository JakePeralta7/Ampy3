import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { HomePage } from "./Home";

const reconnect = vi.fn();

vi.mock("../hooks/useDashboardRealtime", () => ({
  useDashboardRealtime: () => ({
    schedules: [
      {
        id: 1,
        source: "youtube_music",
        target_ids: ["Plex"],
        source_url: "https://music.youtube.com/playlist?list=a",
        target_playlist_name: "Morning Mix",
        schedule_interval: "daily",
        is_active: true,
        last_synced_at: "2026-01-01T06:00:00+00:00",
        next_sync_at: "2099-01-02T06:00:00+00:00",
        created_at: "2025-12-01T10:00:00+00:00",
        updated_at: "2026-01-01T06:00:00+00:00",
        error_message: null,
        status: "running",
      },
      {
        id: 2,
        source: "deezer",
        target_ids: ["Plex"],
        source_url: "https://deezer.com/playlist/2",
        target_playlist_name: "Broken Sync",
        schedule_interval: "weekly",
        is_active: true,
        last_synced_at: null,
        next_sync_at: "2099-01-03T06:00:00+00:00",
        created_at: "2025-12-01T10:00:00+00:00",
        updated_at: "2026-01-01T06:00:00+00:00",
        error_message: "Target unavailable",
        status: null,
      },
    ],
    sources: [
      { id: "youtube_music", name: "YouTube Music" },
      { id: "deezer", name: "Deezer" },
    ],
    generatedAt: "2026-01-01T00:00:00+00:00",
    status: "connected",
    error: null,
    lastMessageAt: new Date("2026-01-01T00:00:05+00:00"),
    lastHeartbeatAt: new Date("2026-01-01T00:00:05+00:00"),
    reconnect,
  }),
}));

describe("HomePage realtime dashboard", () => {
  it("renders live dashboard data from websocket state without REST polling hooks", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    render(<HomePage />);

    expect(screen.getByText("Dashboard")).toBeInTheDocument();
    expect(screen.getAllByText("Live").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Morning Mix").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Broken Sync").length).toBeGreaterThan(0);
    expect(screen.getAllByText("YouTube Music").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Deezer").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Running").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Target unavailable").length).toBeGreaterThan(0);
    expect(screen.getByText(/no polling/i)).toBeInTheDocument();

    // The dashboard renders from realtime state; it must not issue REST fetches.
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe("dashboard status/time helpers", () => {
  it("classifies schedules into mutually exclusive categories", async () => {
    const { classifySchedule, summarizeScheduleCategories } = await import("./Home");
    const running = { is_active: true, status: "running", error_message: "old error" };
    const errored = { is_active: true, status: null, error_message: "sync failed" };
    const paused = { is_active: false, status: null, error_message: null };
    const active = { is_active: true, status: null, error_message: null };
    const schedules = [running, errored, paused, active];
    expect(classifySchedule(running)).toBe("running");
    expect(classifySchedule(errored)).toBe("errored");
    expect(classifySchedule(paused)).toBe("paused");
    expect(classifySchedule(active)).toBe("active");

    const counts = summarizeScheduleCategories(schedules);
    expect(counts).toEqual({ running: 1, errored: 1, paused: 1, active: 1 });
    expect(Object.values(counts).reduce((a, b) => a + b, 0)).toBe(schedules.length);
  });

  it("parses next-sync timestamps consistently and labels overdue", async () => {
    const { formatScheduleNextSync, parseScheduleTimestamp, selectUpcomingSchedules } =
      await import("./Home");
    const now = Date.parse("2026-01-01T00:00:00+00:00");
    expect(parseScheduleTimestamp("2026-01-01T01:00:00+00:00")).toBe(now + 3_600_000);
    expect(parseScheduleTimestamp("not-a-date")).toBeNull();
    expect(formatScheduleNextSync("2025-12-31T23:00:00+00:00", now)).toBe("Overdue");
    expect(formatScheduleNextSync("2026-01-01T00:30:00+00:00", now)).toContain("in ");

    const upcoming = selectUpcomingSchedules([
      { id: 3, is_active: true, next_sync_at: "2026-01-01T02:00:00+00:00" } as never,
      { id: 2, is_active: true, next_sync_at: "bad" } as never,
      { id: 1, is_active: false, next_sync_at: "2026-01-01T00:10:00+00:00" } as never,
      { id: 4, is_active: true, next_sync_at: "2026-01-01T00:10:00+00:00" } as never,
    ]);
    expect(upcoming.map((entry) => entry.schedule.id)).toEqual([4, 3]);
  });
});
