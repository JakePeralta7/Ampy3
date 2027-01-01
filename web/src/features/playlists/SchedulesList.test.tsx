import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { ScheduledSync } from "../../api/schedules";
import { SchedulesList } from "./SchedulesList";

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function sync(id: number, isActive: boolean): ScheduledSync {
  return {
    id,
    source: "youtube_music",
    target_ids: ["Plex"],
    source_url: `https://music.example.com/playlist?list=${id}`,
    target_playlist_name: `Playlist ${id}`,
    schedule_interval: "daily",
    is_active: isActive,
    last_synced_at: null,
    next_sync_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    error_message: null,
    status: null,
  };
}

const mixedSyncs = [sync(1, true), sync(2, false)];

function renderList(overrides: Partial<Parameters<typeof SchedulesList>[0]> = {}) {
  const onBulkToggleActive = vi.fn(async () => {});
  const props: Parameters<typeof SchedulesList>[0] = {
    syncs: mixedSyncs,
    loading: false,
    onEdit: vi.fn(),
    onDelete: vi.fn(),
    onToggleActive: vi.fn(),
    onSyncNow: vi.fn(),
    onViewDetails: vi.fn(),
    onBulkSyncNow: vi.fn(async () => {}),
    onBulkToggleActive,
    onBulkDelete: vi.fn(async () => {}),
    ...overrides,
  };
  const utils = render(<SchedulesList {...props} />, { wrapper: Wrapper });
  const rerenderList = (next: Partial<Parameters<typeof SchedulesList>[0]>) => {
    utils.rerender(<SchedulesList {...props} {...next} />);
  };
  return { ...utils, onBulkToggleActive, rerenderList };
}

function selectBoth() {
  // Each schedule renders a table checkbox and a card checkbox sharing
  // the accessible name; clicking both presentations would toggle twice,
  // so select via the first match per schedule.
  for (const id of [1, 2]) {
    const boxes = screen.getAllByRole("checkbox", { name: `Select Playlist ${id}` });
    expect(boxes.length).toBeGreaterThan(0);
    fireEvent.click(boxes[0]);
  }
}

describe("SchedulesList bulk toggle intent", () => {
  it("Resume on a mixed selection explicitly activates (never derives !anyActive)", async () => {
    const { onBulkToggleActive } = renderList();
    selectBoth();

    fireEvent.click(screen.getByRole("button", { name: "Resume" }));

    expect(onBulkToggleActive).toHaveBeenCalledWith([1, 2], true);
  });

  it("Pause on a mixed selection explicitly deactivates", async () => {
    const { onBulkToggleActive } = renderList();
    selectBoth();

    fireEvent.click(screen.getByRole("button", { name: "Pause" }));

    expect(onBulkToggleActive).toHaveBeenCalledWith([1, 2], false);
  });

  it("shift-clicks a table range through shared DataTable selection and passes numeric ids", () => {
    const syncs = [sync(1, true), sync(2, false), sync(3, true)];
    const onBulkSyncNow = vi.fn(async () => {});
    renderList({ syncs, onBulkSyncNow });

    const tableCheckbox = (id: number) =>
      screen.getAllByRole("checkbox", { name: `Select Playlist ${id}` })[0];
    fireEvent.click(tableCheckbox(1));
    fireEvent.click(tableCheckbox(3), { shiftKey: true });

    expect(screen.getByText("3 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sync Now" }));

    expect(onBulkSyncNow).toHaveBeenCalledWith([1, 2, 3]);
  });

  it("shares the shift-range anchor between mobile card selection and bulk actions", () => {
    const syncs = [sync(1, true), sync(2, false), sync(3, true)];
    const onBulkSyncNow = vi.fn(async () => {});
    renderList({ syncs, onBulkSyncNow });

    const cardCheckbox = (id: number) =>
      screen.getAllByRole("checkbox", { name: `Select Playlist ${id}` })[1];
    fireEvent.click(cardCheckbox(1));
    fireEvent.click(cardCheckbox(3), { shiftKey: true });

    expect(screen.getByText("3 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sync Now" }));

    expect(onBulkSyncNow).toHaveBeenCalledWith([1, 2, 3]);
  });

  it("clears the shared selection from the bulk bar", () => {
    const syncs = [sync(1, true), sync(2, false)];
    renderList({ syncs });

    selectBoth();
    expect(screen.getByText("2 selected")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));

    expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
    const boxes = screen.getAllByRole("checkbox", { name: "Select Playlist 1" });
    for (const box of boxes) expect(box).not.toBeChecked();
  });

  it("renders a hostile schedule_interval verbatim instead of a prototype member", () => {
    renderList({
      syncs: [{ ...sync(3, true), schedule_interval: "toString" }],
    });
    // Table cell + card both render the raw interval in jsdom.
    expect(screen.getAllByText("toString").length).toBeGreaterThan(0);
  });

  it("shows the load error banner with retry when the list is empty", () => {
    const onRetry = vi.fn();
    renderList({ syncs: [], error: "Failed to load syncs", onRetry });

    expect(screen.getByText("Failed to load syncs")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});

describe("SchedulesList running sync-now icon", () => {
  it("spins the sync-now button icon only for running schedules", () => {
    const running = { ...sync(1, true), target_playlist_name: "Running Mix", status: "running" };
    const idle = { ...sync(2, true), target_playlist_name: "Idle Mix" };
    const other = { ...sync(3, true), target_playlist_name: "Queued Mix", status: "queued" };
    renderList({ syncs: [running, idle, other] });

    // Desktop row and narrow card render the same action button; both spin.
    for (const name of ["Sync now: Running Mix", "Sync now: Idle Mix", "Sync now: Queued Mix"]) {
      const buttons = screen.getAllByRole("button", { name });
      expect(buttons.length).toBeGreaterThan(0);
      for (const button of buttons) {
        const icon = button.querySelector("svg");
        expect(icon).not.toBeNull();
        expect(icon?.classList.contains("motion-safe:animate-spin")).toBe(
          name === "Sync now: Running Mix",
        );
      }
    }
  });

  it("stops spinning once the list reports a non-running status", () => {
    const running = { ...sync(1, true), target_playlist_name: "Favourites", status: "running" };
    const { rerenderList } = renderList({ syncs: [running] });
    for (const button of screen.getAllByRole("button", { name: "Sync now: Favourites" })) {
      expect(button.querySelector("svg")?.classList.contains("motion-safe:animate-spin")).toBe(
        true,
      );
    }

    rerenderList({ syncs: [{ ...running, status: null }] });
    for (const button of screen.getAllByRole("button", { name: "Sync now: Favourites" })) {
      expect(button.querySelector("svg")?.classList.contains("motion-safe:animate-spin")).toBe(
        false,
      );
    }
  });
});
