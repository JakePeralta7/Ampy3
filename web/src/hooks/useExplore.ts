import { useCallback, useEffect, useRef, useState } from "react";
import {
  type ChartsBundleOut,
  type ExploreHomeOut,
  type ExploreItemOut,
  type ExploreProviderOut,
  exploreAPI,
  type MoodCategoryOut,
} from "../api/explore";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

interface ExploreState {
  providers: ExploreProviderOut[];
  activeProvider: string;
  moods: MoodCategoryOut[] | null;
  moodPlaylists: ExploreItemOut[] | null;
  selectedMoodId: string | null;
  home: ExploreHomeOut | null;
  charts: ChartsBundleOut | null;
  searchResults: ExploreItemOut[] | null;
  searchQuery: string;
  searching: boolean;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  lastUpdated: Date | null;
}

interface UseExploreOptions {
  initialProvider?: string;
}

const initialState: ExploreState = {
  providers: [],
  activeProvider: "youtube_music",
  moods: null,
  moodPlaylists: null,
  selectedMoodId: null,
  home: null,
  charts: null,
  searchResults: null,
  searchQuery: "",
  searching: false,
  loading: true,
  refreshing: false,
  error: null,
  lastUpdated: null,
};

export function useExplore(options: UseExploreOptions = {}) {
  const [state, setState] = useState<ExploreState>(() => {
    const provider = options.initialProvider || "youtube_music";
    return { ...initialState, activeProvider: provider };
  });

  const activeProviderRef = useRef(state.activeProvider);
  // Monotonic counters so a slow response can never overwrite a newer one:
  // search and mood selection can both be retriggered while in flight.
  const searchGenerationRef = useRef(0);
  const moodGenerationRef = useRef(0);
  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const isMountedRef = useRef(true);

  const fetchProviderContent = useCallback(async (provider: string, refresh = false) => {
    if (!isMountedRef.current) return;
    activeProviderRef.current = provider;
    setState((s) => ({
      ...initialState,
      activeProvider: provider,
      providers: s.providers,
      // Keep the current content on screen while refreshing or polling.
      moods: s.moods,
      home: s.home,
      charts: s.charts,
      // A refresh must not discard an active search or mood filter.
      searchQuery: s.searchQuery,
      searchResults: s.searchResults,
      searching: s.searching,
      selectedMoodId: s.selectedMoodId,
      moodPlaylists: s.moodPlaylists,
      refreshing: refresh,
      loading: true,
      lastUpdated: s.lastUpdated,
    }));

    const [moodsRes, homeRes, chartsRes] = await Promise.allSettled([
      exploreAPI.getMoods(provider, refresh),
      exploreAPI.getHome(provider, refresh),
      exploreAPI.getCharts(provider, refresh),
    ]);

    if (activeProviderRef.current !== provider || !isMountedRef.current) return;

    setState((s) => {
      const errors: string[] = [];
      const moods = moodsRes.status === "fulfilled" ? moodsRes.value : null;
      const home = homeRes.status === "fulfilled" ? homeRes.value : null;
      const charts = chartsRes.status === "fulfilled" ? chartsRes.value : null;
      if (moodsRes.status === "rejected")
        errors.push(getErrorMessage(moodsRes.reason, "Failed to load moods"));
      if (homeRes.status === "rejected")
        errors.push(getErrorMessage(homeRes.reason, "Failed to load home"));
      if (chartsRes.status === "rejected")
        errors.push(getErrorMessage(chartsRes.reason, "Failed to load charts"));
      return {
        ...s,
        moods,
        home,
        charts,
        loading: false,
        refreshing: false,
        error: errors.length ? errors[0] : null,
        lastUpdated: new Date(),
      };
    });
  }, []);

  const selectMood = useCallback(async (moodId: string | null) => {
    const currentProvider = activeProviderRef.current;
    const generation = ++moodGenerationRef.current;
    if (!moodId) {
      setState((s) => ({ ...s, selectedMoodId: null, moodPlaylists: null, loading: false }));
      return;
    }
    setState((s) => ({ ...s, selectedMoodId: moodId, moodPlaylists: null, loading: true }));
    try {
      const playlists = await exploreAPI.getMoodPlaylists(moodId, currentProvider);
      if (
        generation !== moodGenerationRef.current ||
        activeProviderRef.current !== currentProvider ||
        !isMountedRef.current
      )
        return;
      setState((s) => ({
        ...s,
        moodPlaylists: playlists,
        loading: false,
      }));
    } catch (e) {
      if (
        generation !== moodGenerationRef.current ||
        activeProviderRef.current !== currentProvider ||
        !isMountedRef.current
      )
        return;
      setState((s) => ({
        ...s,
        loading: false,
        error: getErrorMessage(e, "Failed to load playlists"),
      }));
    }
  }, []);

  const runSearch = useCallback(async (query: string) => {
    const currentProvider = activeProviderRef.current;
    const generation = ++searchGenerationRef.current;
    const trimmed = query.trim();
    if (!trimmed) {
      setState((s) => ({ ...s, searchResults: null, searchQuery: "", searching: false }));
      return;
    }
    setState((s) => ({
      ...s,
      loading: true,
      searching: true,
      searchQuery: trimmed,
      searchResults: null,
      error: null,
    }));
    try {
      const results = await exploreAPI.searchPlaylists(trimmed, currentProvider);
      if (
        generation !== searchGenerationRef.current ||
        activeProviderRef.current !== currentProvider ||
        !isMountedRef.current
      )
        return;
      setState((s) => ({
        ...s,
        searchResults: results,
        loading: false,
        searching: false,
        error: null,
      }));
    } catch (e) {
      if (
        generation !== searchGenerationRef.current ||
        activeProviderRef.current !== currentProvider ||
        !isMountedRef.current
      )
        return;
      setState((s) => ({
        ...s,
        searchResults: [],
        loading: false,
        searching: false,
        error: getErrorMessage(e, "Failed to search playlists"),
      }));
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    let cancelled = false;
    exploreAPI
      .listProviders()
      .then((providers) => {
        if (cancelled || !isMountedRef.current) return;
        setState((s) => ({ ...s, providers }));
      })
      .catch(() => {
        if (cancelled || !isMountedRef.current) return;
        setState((s) => ({ ...s, providers: [] }));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    fetchProviderContent(state.activeProvider);
  }, [fetchProviderContent, state.activeProvider]);

  // Set up auto-refresh polling
  useEffect(() => {
    isMountedRef.current = true;

    // Auto-refresh every 60 seconds (when not searching or selecting moods)
    const shouldPoll = !state.searchQuery && !state.selectedMoodId;
    if (shouldPoll) {
      pollIntervalRef.current = setInterval(() => {
        if (isMountedRef.current) {
          fetchProviderContent(activeProviderRef.current, false);
        }
      }, POLLING_CONFIG.EXPLORE_CACHE_TTL);
    }

    return () => {
      if (pollIntervalRef.current) {
        clearInterval(pollIntervalRef.current);
      }
    };
  }, [fetchProviderContent, state.searchQuery, state.selectedMoodId]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      isMountedRef.current = false;
      if (pollIntervalRef.current) {
        clearInterval(pollIntervalRef.current);
      }
    };
  }, []);

  const setProvider = useCallback(
    (provider: string) => {
      if (provider !== state.activeProvider) {
        fetchProviderContent(provider);
      }
    },
    [fetchProviderContent, state.activeProvider],
  );

  const clearSearch = useCallback(() => {
    // Invalidate a search that is still in flight so its result cannot land.
    searchGenerationRef.current += 1;
    setState((s) => ({
      ...s,
      searchResults: null,
      searchQuery: "",
      searching: false,
      loading: s.searching ? false : s.loading,
    }));
  }, []);

  return {
    ...state,
    selectMood,
    setProvider,
    runSearch,
    clearSearch,
    refresh: () => fetchProviderContent(state.activeProvider, true),
  };
}
