import { QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ComponentProps, ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../../api/query-client";
import type { ScheduledSync } from "../../api/schedules";
import { type SyncTracksResponse, syncsAPI } from "../../api/syncs";
import { PlaylistDetails } from "./PlaylistDetails";

vi.mock("../../api/syncs", () => ({
  syncsAPI: {
    getSyncOpenUrl: vi.fn(),
  },
}));

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn() },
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

function wrapUi(ui: ReactElement) {
  return (
    <QueryClientProvider client={clientHolder.current}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>
  );
}

function WrappedPlaylistDetails(props: ComponentProps<typeof PlaylistDetails>) {
  return wrapUi(<PlaylistDetails {...props} />);
}

const getSyncOpenUrl = vi.mocked(syncsAPI.getSyncOpenUrl);
const toastError = vi.mocked(toast.error);
const toastSuccess = vi.mocked(toast.success);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function sync(id: number): ScheduledSync {
  return {
    id,
    source: "youtube_music",
    target_ids: ["Plex", "Jellyfin"],
    source_url: "https://music.example.com/playlist?list=1",
    target_playlist_name: `Playlist ${id}`,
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

const tracks: SyncTracksResponse = {
  playlist_id: "p1",
  source: "youtube_music",
  tracks: [
    { title: "Song A", artist_name: "Artist", album_name: "", duration: 100, status: "unmatched" },
  ],
  matched_tracks: [],
  unmatched_tracks: [],
  track_details: [],
  total_count: 1,
  matched_count: 0,
  failed_count: 0,
  total_source_tracks: 1,
  match_rate: "0%",
  match_percentage: 0,
};

function renderDetails(syncProp: ScheduledSync, activeTab: string) {
  return render(
    <WrappedPlaylistDetails
      sync={syncProp}
      isOpen={true}
      onClose={vi.fn()}
      playlistDetails={tracks}
      loading={false}
      error={null}
      onMatchTrack={vi.fn(async () => ({ matched: false, message: "no" }))}
      selectedTrackIndex={null}
      onTrackSelect={vi.fn()}
      onTrackClose={vi.fn()}
      activeTab={activeTab}
      onTabChange={vi.fn()}
    />,
  );
}

describe("PlaylistDetails open-in-target URL race", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clientHolder.current = createTestClient();
  });

  it("a slow URL response for the previous (sync,target) never overwrites the current one", async () => {
    const slowA = deferred<{ url: string | null }>();
    getSyncOpenUrl.mockImplementation(async (syncId) =>
      syncId === 1 ? slowA.promise : { url: "https://jellyfin.example/b" },
    );

    const { rerender } = renderDetails(sync(1), "Plex");
    // Switch to a different sync + target before A's URL resolves.
    rerender(
      <WrappedPlaylistDetails
        sync={sync(2)}
        isOpen={true}
        onClose={vi.fn()}
        playlistDetails={tracks}
        loading={false}
        error={null}
        onMatchTrack={vi.fn(async () => ({ matched: false, message: "no" }))}
        selectedTrackIndex={null}
        onTrackSelect={vi.fn()}
        onTrackClose={vi.fn()}
        activeTab="Jellyfin"
        onTabChange={vi.fn()}
      />,
    );

    const link = await screen.findByRole("link", { name: /open in jellyfin/i });
    expect(link).toHaveAttribute("href", "https://jellyfin.example/b");

    // The first request was aborted on switch.
    const firstSignal = getSyncOpenUrl.mock.calls[0][2] as AbortSignal;
    expect(firstSignal.aborted).toBe(true);

    await act(async () => {
      slowA.resolve({ url: "https://plex.example/a" });
      await slowA.promise;
    });

    await waitFor(() =>
      expect(screen.getByRole("link", { name: /open in jellyfin/i })).toHaveAttribute(
        "href",
        "https://jellyfin.example/b",
      ),
    );
    expect(screen.queryByRole("link", { name: /open in plex/i })).not.toBeInTheDocument();
  });

  it("shows the load error banner with retry instead of only a toast", async () => {
    getSyncOpenUrl.mockResolvedValue({ url: null });
    const onRetryDetails = vi.fn();
    render(
      <WrappedPlaylistDetails
        sync={sync(1)}
        isOpen={true}
        onClose={vi.fn()}
        playlistDetails={null}
        loading={false}
        error="Failed to load playlist tracks"
        onRetryDetails={onRetryDetails}
        onMatchTrack={vi.fn(async () => ({ matched: false, message: "no" }))}
        selectedTrackIndex={null}
        onTrackSelect={vi.fn()}
        onTrackClose={vi.fn()}
        activeTab="Plex"
        onTabChange={vi.fn()}
      />,
    );

    expect(screen.getByText("Failed to load playlist tracks")).toBeInTheDocument();
    const retry = screen.getByRole("button", { name: /retry/i });
    retry.click();
    expect(onRetryDetails).toHaveBeenCalledTimes(1);
  });

  it("does not toast a superseded match outcome, but still toasts a real failure once", async () => {
    getSyncOpenUrl.mockResolvedValue({ url: null });
    const outcomes = [
      { matched: false, message: "Match cancelled", superseded: true },
      { matched: false, message: "boom" },
    ];
    const onMatchTrack = vi.fn(async () => outcomes.shift() ?? { matched: false, message: "x" });
    render(
      <WrappedPlaylistDetails
        sync={sync(1)}
        isOpen={true}
        onClose={vi.fn()}
        playlistDetails={tracks}
        loading={false}
        error={null}
        onMatchTrack={onMatchTrack}
        selectedTrackIndex={null}
        onTrackSelect={vi.fn()}
        onTrackClose={vi.fn()}
        activeTab="Plex"
        onTabChange={vi.fn()}
      />,
    );

    // Table cell + card Match buttons share the title; either drives the
    // same match flow.
    fireEvent.click(screen.getAllByTitle("Match")[0]);
    await act(async () => {
      await Promise.resolve();
    });
    expect(toastError).not.toHaveBeenCalled();
    expect(toastSuccess).not.toHaveBeenCalled();

    fireEvent.click(screen.getAllByTitle("Match")[0]);
    await act(async () => {
      await Promise.resolve();
    });
    expect(toastError).toHaveBeenCalledTimes(1);
    expect(toastError).toHaveBeenCalledWith("boom");
  });
});
