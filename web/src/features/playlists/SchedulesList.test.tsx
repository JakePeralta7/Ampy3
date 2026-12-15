import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ScheduledSync } from "../../api/schedules";
import { SchedulesList } from "./SchedulesList";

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
  const utils = render(
    <SchedulesList
      syncs={mixedSyncs}
      loading={false}
      onEdit={vi.fn()}
      onDelete={vi.fn()}
      onToggleActive={vi.fn()}
      onSyncNow={vi.fn()}
      onViewDetails={vi.fn()}
      onBulkSyncNow={vi.fn(async () => {})}
      onBulkToggleActive={onBulkToggleActive}
      onBulkDelete={vi.fn(async () => {})}
      {...overrides}
    />,
  );
  return { ...utils, onBulkToggleActive };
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
