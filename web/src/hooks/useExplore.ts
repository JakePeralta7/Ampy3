/**
 * Explore data on TanStack Query (see ../api/query-client conventions).
 *
 * One query per resource, keyed by provider (and by the submitted
 * search/mood selection, which captures the provider at submit/select
 * time exactly as the old generation-guarded fetches did):
 * - providers list (failure renders no provider options, as before)
 * - home/charts/moods bundle for the active provider, with
 *   keepPreviousData so switching providers keeps the current content on
 *   screen while the new bundle loads (the old fetch kept it too), and
 *   the 60s idle poll as refetchInterval (off while a search or mood
 *   selection is active, byte-identical value via POLLING_CONFIG)
 * - mood playlists per selection, search results per submitted query;
 *   key changes supersede in-flight predecessors, replacing the old
 *   generation counters
 *
 * Manual refresh re-runs the bundle reads with refresh=1 through
 * fetchQuery (staleTime 0 for that call only), preserving the old
 * cache-busting read without changing the cached keys.
 *
 * Error composition: the bundle error is the old allSettled first error
 * (moods, then home, then charts) and stays hidden while any bundle read
 * is in flight - the old provider fetch cleared the error at start and
 * only surfaced it once every read settled. A search in flight likewise
 * hides errors (old runSearch cleared at submit). Successful retries
 * clear the corresponding error.
 */

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import {
  type ChartsBundleOut,
  type ExploreHomeOut,
  type ExploreItemOut,
  type ExploreProviderOut,
  exploreAPI,
  type MoodCategoryOut,
} from "../api/explore";
import { QUERY_KEYS } from "../api/query-keys";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

interface UseExploreOptions {
  initialProvider?: string;
}

interface MoodSelection {
  moodId: string;
  provider: string;
}

interface SearchSubmission {
  query: string;
  provider: string;
}

export function useExplore(options: UseExploreOptions = {}) {
  const queryClient = useQueryClient();
  const [activeProvider, setActiveProvider] = useState(() => options.initialProvider ?? "");
  const [selection, setSelection] = useState<MoodSelection | null>(null);
  const [submittedSearch, setSubmittedSearch] = useState<SearchSubmission | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const providersQuery = useQuery({
    queryKey: QUERY_KEYS.exploreProviders,
    queryFn: ({ signal }) => exploreAPI.listProviders(signal),
  });

  useEffect(() => {
    if (activeProvider || !providersQuery.data?.length) return;
    setActiveProvider(providersQuery.data[0].provider_id);
  }, [activeProvider, providersQuery.data]);

  const pollInterval =
    activeProvider && !submittedSearch && !selection ? POLLING_CONFIG.EXPLORE_CACHE_TTL : false;

  const moodsQuery = useQuery({
    queryKey: QUERY_KEYS.exploreMoods(activeProvider),
    queryFn: ({ signal }) => exploreAPI.getMoods(activeProvider, false, signal),
    placeholderData: keepPreviousData,
    refetchInterval: pollInterval,
    enabled: activeProvider !== "",
  });
  const homeQuery = useQuery({
    queryKey: QUERY_KEYS.exploreHome(activeProvider),
    queryFn: ({ signal }) => exploreAPI.getHome(activeProvider, false, signal),
    placeholderData: keepPreviousData,
    refetchInterval: pollInterval,
    enabled: activeProvider !== "",
  });
  const chartsQuery = useQuery({
    queryKey: QUERY_KEYS.exploreCharts(activeProvider),
    queryFn: ({ signal }) => exploreAPI.getCharts(activeProvider, false, signal),
    placeholderData: keepPreviousData,
    refetchInterval: pollInterval,
    enabled: activeProvider !== "",
  });

  const moodPlaylistsQuery = useQuery({
    queryKey: QUERY_KEYS.exploreMoodPlaylists(selection?.provider ?? "", selection?.moodId ?? ""),
    queryFn: ({ signal }) =>
      exploreAPI.getMoodPlaylists(
        selection?.moodId as string,
        selection?.provider as string,
        false,
        signal,
      ),
    enabled: selection !== null,
  });

  const searchQuery = useQuery({
    queryKey: QUERY_KEYS.exploreSearch(
      submittedSearch?.provider ?? "",
      submittedSearch?.query ?? "",
    ),
    queryFn: ({ signal }) =>
      exploreAPI.searchPlaylists(
        submittedSearch?.query as string,
        submittedSearch?.provider as string,
        false,
        signal,
      ),
    enabled: submittedSearch !== null,
  });

  const setProvider = useCallback(
    (provider: string) => {
      if (provider !== activeProvider) {
        setActiveProvider(provider);
      }
    },
    [activeProvider],
  );

  const selectMood = useCallback(
    async (moodId: string | null) => {
      if (!moodId) {
        setSelection(null);
        return;
      }
      // Re-selecting the same mood refetched in the old hook; an unchanged
      // key would not refetch on its own, so force it.
      if (selection?.moodId === moodId && selection.provider === activeProvider) {
        await moodPlaylistsQuery.refetch();
        return;
      }
      setSelection({ moodId, provider: activeProvider });
    },
    [activeProvider, moodPlaylistsQuery.refetch, selection],
  );

  const runSearch = useCallback(
    async (query: string) => {
      const trimmed = query.trim();
      if (!trimmed) {
        setSubmittedSearch(null);
        return;
      }
      // Re-submitting the same query refetched in the old hook; force the
      // refetch an unchanged key would skip (also the error-recovery path).
      if (submittedSearch?.query === trimmed && submittedSearch.provider === activeProvider) {
        await searchQuery.refetch();
        return;
      }
      setSubmittedSearch({ query: trimmed, provider: activeProvider });
    },
    [activeProvider, searchQuery.refetch, submittedSearch],
  );

  const clearSearch = useCallback(() => {
    setSubmittedSearch(null);
  }, []);

  const refresh = useCallback(async () => {
    if (!activeProvider) return;
    setRefreshing(true);
    const provider = activeProvider;
    try {
      await Promise.allSettled([
        queryClient.fetchQuery({
          queryKey: QUERY_KEYS.exploreMoods(provider),
          queryFn: ({ signal }) => exploreAPI.getMoods(provider, true, signal),
          staleTime: 0,
        }),
        queryClient.fetchQuery({
          queryKey: QUERY_KEYS.exploreHome(provider),
          queryFn: ({ signal }) => exploreAPI.getHome(provider, true, signal),
          staleTime: 0,
        }),
        queryClient.fetchQuery({
          queryKey: QUERY_KEYS.exploreCharts(provider),
          queryFn: ({ signal }) => exploreAPI.getCharts(provider, true, signal),
          staleTime: 0,
        }),
      ]);
    } finally {
      setRefreshing(false);
    }
  }, [activeProvider, queryClient]);

  const bundleFetching = moodsQuery.isFetching || homeQuery.isFetching || chartsQuery.isFetching;
  const bundleErrorRaw = moodsQuery.error
    ? getErrorMessage(moodsQuery.error, "Failed to load moods")
    : homeQuery.error
      ? getErrorMessage(homeQuery.error, "Failed to load home")
      : chartsQuery.error
        ? getErrorMessage(chartsQuery.error, "Failed to load charts")
        : null;
  const bundleError = bundleFetching ? null : bundleErrorRaw;

  const searchError =
    submittedSearch && searchQuery.error && !searchQuery.isFetching
      ? getErrorMessage(searchQuery.error, "Failed to search playlists")
      : null;
  const moodError =
    selection && moodPlaylistsQuery.error && !moodPlaylistsQuery.isFetching
      ? getErrorMessage(moodPlaylistsQuery.error, "Failed to load playlists")
      : null;

  const error =
    submittedSearch && searchQuery.isFetching ? null : (searchError ?? moodError ?? bundleError);

  const lastBundleUpdate = Math.max(
    moodsQuery.dataUpdatedAt,
    homeQuery.dataUpdatedAt,
    chartsQuery.dataUpdatedAt,
    moodsQuery.errorUpdatedAt,
    homeQuery.errorUpdatedAt,
    chartsQuery.errorUpdatedAt,
  );

  const searching = submittedSearch !== null && searchQuery.isFetching;

  return {
    providers: (providersQuery.data ?? []) as ExploreProviderOut[],
    activeProvider,
    moods: (moodsQuery.data ?? null) as MoodCategoryOut[] | null,
    moodPlaylists: selection
      ? ((moodPlaylistsQuery.data ?? null) as ExploreItemOut[] | null)
      : null,
    selectedMoodId: selection?.moodId ?? null,
    home: (homeQuery.data ?? null) as ExploreHomeOut | null,
    charts: (chartsQuery.data ?? null) as ChartsBundleOut | null,
    searchResults: !submittedSearch
      ? null
      : searching
        ? null
        : ((searchQuery.data ?? []) as ExploreItemOut[]),
    searchQuery: submittedSearch?.query ?? "",
    searching,
    loading:
      providersQuery.isLoading ||
      moodsQuery.isLoading ||
      homeQuery.isLoading ||
      chartsQuery.isLoading ||
      moodPlaylistsQuery.isLoading ||
      searchQuery.isLoading,
    refreshing,
    error,
    lastUpdated: lastBundleUpdate ? new Date(lastBundleUpdate) : null,
    selectMood,
    setProvider,
    runSearch,
    clearSearch,
    refresh,
  };
}
