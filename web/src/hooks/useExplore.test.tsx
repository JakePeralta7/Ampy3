import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  type ChartsBundleOut,
  type ExploreHomeOut,
  type ExploreItemOut,
  exploreAPI,
} from "../api/explore";
import { createQueryClient } from "../api/query-client";
import { useExplore } from "./useExplore";

vi.mock("../api/explore", () => ({
  exploreAPI: {
    listProviders: vi.fn(),
    getHome: vi.fn(),
    getCharts: vi.fn(),
    getMoods: vi.fn(),
    getMoodPlaylists: vi.fn(),
    searchPlaylists: vi.fn(),
  },
}));

// Short poll so the interval-driven refetch is observable with real timers
// (the RuleProgram.test pattern); production reads 60s from POLLING_CONFIG.
vi.mock("../lib/pollingConfig", () => ({
  POLLING_CONFIG: { DEFAULT_INTERVAL: 30_000, EXPLORE_CACHE_TTL: 50 },
}));

const listProviders = vi.mocked(exploreAPI.listProviders);
const getHome = vi.mocked(exploreAPI.getHome);
const getCharts = vi.mocked(exploreAPI.getCharts);
const getMoods = vi.mocked(exploreAPI.getMoods);
const getMoodPlaylists = vi.mocked(exploreAPI.getMoodPlaylists);
const searchPlaylists = vi.mocked(exploreAPI.searchPlaylists);

function item(id: string): ExploreItemOut {
  return {
    id,
    title: `Item ${id}`,
    subtitle: "",
    item_type: "playlist",
    thumbnail_url: null,
    url: null,
    source_id: "youtube_music",
  };
}

function homeFor(provider: string): ExploreHomeOut {
  return {
    sections: [{ title: provider, items: [item(`${provider}-hero`)], see_all_link: null }],
  };
}

function charts(): ChartsBundleOut {
  return { top_songs: [item("s1")], top_artists: [], top_videos: [] };
}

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

describe("useExplore (TanStack)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listProviders.mockResolvedValue([
      {
        provider_id: "youtube_music",
        display_name: "YouTube Music",
        anonymous: true,
        auth_required: false,
      },
      { provider_id: "deezer", display_name: "Deezer", anonymous: true, auth_required: false },
    ]);
    getHome.mockImplementation(async (provider) => homeFor(provider ?? "youtube_music"));
    getCharts.mockResolvedValue(charts());
    getMoods.mockResolvedValue([{ id: "focus", name: "Focus", icon: null, playlist_count: 3 }]);
    getMoodPlaylists.mockResolvedValue([item("mood-1")]);
    searchPlaylists.mockResolvedValue([item("hit-1")]);
  });

  it("loads providers and defaults to the first available provider", async () => {
    listProviders.mockResolvedValueOnce([
      { provider_id: "deezer", display_name: "Deezer", anonymous: true, auth_required: false },
      {
        provider_id: "youtube_music",
        display_name: "YouTube Music",
        anonymous: true,
        auth_required: false,
      },
    ]);
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.home).not.toBeNull());
    expect(result.current.providers).toHaveLength(2);
    expect(result.current.activeProvider).toBe("deezer");
    expect(result.current.moods).toHaveLength(1);
    expect(result.current.charts?.top_songs).toHaveLength(1);
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.lastUpdated).toBeInstanceOf(Date);
    expect(getHome).toHaveBeenCalledWith("deezer", false, expect.any(AbortSignal));
  });

  it("switches bundle queries on provider change", async () => {
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.home).not.toBeNull());

    act(() => result.current.setProvider("deezer"));

    await waitFor(() => expect(result.current.home?.sections[0]?.title).toBe("deezer"));
    expect(getHome).toHaveBeenCalledWith("deezer", false, expect.any(AbortSignal));
  });

  it("runs a search and clears it", async () => {
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.home).not.toBeNull());

    await act(async () => {
      await result.current.runSearch("  lofi  ");
    });
    await waitFor(() => expect(result.current.searchResults).toHaveLength(1));
    expect(result.current.searchQuery).toBe("lofi");
    expect(result.current.searching).toBe(false);
    expect(searchPlaylists).toHaveBeenCalledWith(
      "lofi",
      "youtube_music",
      false,
      expect.any(AbortSignal),
    );

    act(() => result.current.clearSearch());
    expect(result.current.searchResults).toBeNull();
    expect(result.current.searchQuery).toBe("");
  });

  it("search failure shows empty results plus the error, then a successful retry clears it", async () => {
    searchPlaylists.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.home).not.toBeNull());

    await act(async () => {
      await result.current.runSearch("jazz");
    });
    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(result.current.searchResults).toEqual([]);

    await act(async () => {
      await result.current.runSearch("jazz");
    });
    await waitFor(() => expect(result.current.searchResults).toHaveLength(1));
    expect(result.current.error).toBeNull();
  });

  it("selects a mood, loads its playlists, and clears on null", async () => {
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.home).not.toBeNull());

    await act(async () => {
      await result.current.selectMood("focus");
    });
    await waitFor(() => expect(result.current.moodPlaylists).toHaveLength(1));
    expect(result.current.selectedMoodId).toBe("focus");
    expect(getMoodPlaylists).toHaveBeenCalledWith(
      "focus",
      "youtube_music",
      false,
      expect.any(AbortSignal),
    );

    await act(async () => {
      await result.current.selectMood(null);
    });
    expect(result.current.selectedMoodId).toBeNull();
    expect(result.current.moodPlaylists).toBeNull();
  });

  it("manual refresh re-reads the bundle with refresh=1", async () => {
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.home).not.toBeNull());

    await act(async () => {
      await result.current.refresh();
    });

    expect(getHome).toHaveBeenCalledWith("youtube_music", true, expect.any(AbortSignal));
    expect(getMoods).toHaveBeenCalledWith("youtube_music", true, expect.any(AbortSignal));
    expect(result.current.refreshing).toBe(false);
  });

  it("partial bundle failure surfaces the first error (moods) and keeps the other sections", async () => {
    getMoods.mockRejectedValue(new Error("moods down"));
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.error).toBe("moods down"));
    expect(result.current.moods).toBeNull();
    expect(result.current.home).not.toBeNull();
  });

  it("polls the bundle on the idle cadence", async () => {
    const { result } = renderHook(() => useExplore(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.home).not.toBeNull());

    const callsBefore = getHome.mock.calls.length;
    await waitFor(() => expect(getHome.mock.calls.length).toBeGreaterThan(callsBefore));
  });
});
