/**
 * Sync history on TanStack Query (see ../api/query-client conventions).
 *
 * The old single adaptive poller (2s active / 10s idle timeout chain)
 * becomes three queries sharing that cadence via refetchInterval: the
 * live pipeline, the history window, and the selected run pipeline
 * (active = live orchestrator/target running, or the selected run's
 * pipeline running - the old tick's exact active rule, values from
 * POLLING_CONFIG unchanged). The per-selection diff is its own query.
 *
 * The history window is part of the query key: the query fetches the
 * loaded window in sequential chunks of at most HISTORY_MAX_LIMIT
 * (the backend rejects larger single requests), deduped by run id,
 * applied atomically - a mid-chunk failure discards the partial refetch
 * and keeps the runs on screen, exactly as the old tick did.
 * loadOlderRuns grows the window by one page and awaits that fetch; the
 * previous window stays displayed while it loads (placeholderData scoped
 * to the same sync) and after a failure (last-good fallback), with the
 * failure surfaced inline instead of blanking the view.
 *
 * Error semantics preserved: the main error only surfaces before the
 * first successful load for a sync; pipeline errors surface inline while
 * the (retained) pipeline stays available; diff failures are silent.
 * Selection/diff/pipeline reset when the sync changes (the old poller
 * reset its window bookkeeping on sync change; carrying a selection
 * across syncs was stale state).
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { QUERY_KEYS } from "../api/query-keys";
import {
  type PipelineStatusResponse,
  type SyncDiffResponse,
  type SyncRun,
  syncsAPI,
} from "../api/syncs";
import { POLLING_CONFIG } from "../lib/pollingConfig";

function hasRunningTarget(pipeline: PipelineStatusResponse | null): boolean {
  return pipeline?.targets.some((target) => target.status === "running") ?? false;
}

// History page size, mirroring the backend default (GET /history limit=200).
const HISTORY_PAGE_SIZE = 200;

// Backend cap on a single history request (FastAPI limit le=1000).
const HISTORY_MAX_LIMIT = 1000;

function dedupeRuns(runs: SyncRun[]): SyncRun[] {
  const seen = new Set<number>();
  return runs.filter((run) => {
    if (seen.has(run.id)) return false;
    seen.add(run.id);
    return true;
  });
}

interface HistoryWindow {
  runs: SyncRun[];
  hasMore: boolean;
}

async function fetchHistoryWindow(
  syncId: number,
  requested: number,
  signal?: AbortSignal,
): Promise<HistoryWindow> {
  const fetchedRuns: SyncRun[] = [];
  let fetchedCount = 0;
  let sawShortPage = false;
  for (let offset = 0; offset < requested; offset += HISTORY_MAX_LIMIT) {
    const limit = Math.min(HISTORY_MAX_LIMIT, requested - offset);
    const page = await syncsAPI.getSyncHistory(syncId, { limit, offset }, signal);
    fetchedRuns.push(...page);
    fetchedCount += page.length;
    if (page.length < limit) {
      sawShortPage = true;
      break;
    }
  }
  return {
    runs: dedupeRuns(fetchedRuns),
    hasMore: !sawShortPage && fetchedCount >= requested,
  };
}

export function useSyncHistory(syncId: number) {
  const queryClient = useQueryClient();
  const [windowSize, setWindowSize] = useState(HISTORY_PAGE_SIZE);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [loadingOlderRuns, setLoadingOlderRuns] = useState(false);
  const [attemptedWindow, setAttemptedWindow] = useState<number | null>(null);

  const syncIdRef = useRef(syncId);
  syncIdRef.current = syncId;
  const windowRef = useRef(windowSize);
  const loadingOlderRef = useRef(false);
  const lastGoodRef = useRef<{ syncId: number; result: HistoryWindow } | null>(null);

  // Sync switch resets the window/selection bookkeeping (render-phase
  // adjustment, mirroring the old poller effect's reset).
  const [prevSyncId, setPrevSyncId] = useState(syncId);
  if (prevSyncId !== syncId) {
    setPrevSyncId(syncId);
    setWindowSize(HISTORY_PAGE_SIZE);
    windowRef.current = HISTORY_PAGE_SIZE;
    setSelectedRunId(null);
    setLoadingOlderRuns(false);
    setAttemptedWindow(null);
    loadingOlderRef.current = false;
    lastGoodRef.current = null;
  }

  // Adaptive cadence read from the cache (the old tick computed active
  // after each fetch): 2s while the live orchestrator/a target/the
  // selected run is running, 10s otherwise. Each query re-reads this on
  // render, so the interval follows the latest cached pipelines.
  const getPollInterval = (): number => {
    const live = queryClient.getQueryData<PipelineStatusResponse>(
      QUERY_KEYS.syncHistoryPipeline(syncId),
    );
    const liveActive =
      live !== undefined && (live.orchestrator.status === "running" || hasRunningTarget(live));
    const selected =
      selectedRunId !== null
        ? queryClient.getQueryData<PipelineStatusResponse>(
            QUERY_KEYS.syncHistoryRunPipeline(syncId, selectedRunId),
          )
        : undefined;
    return liveActive || hasRunningTarget(selected ?? null)
      ? POLLING_CONFIG.SYNC_HISTORY_ACTIVE_INTERVAL
      : POLLING_CONFIG.SYNC_HISTORY_IDLE_INTERVAL;
  };

  const livePipelineQuery = useQuery({
    queryKey: QUERY_KEYS.syncHistoryPipeline(syncId),
    queryFn: ({ signal }) => syncsAPI.getSyncPipeline(syncId, undefined, signal),
    refetchInterval: getPollInterval(),
  });

  const selectedPipelineQuery = useQuery({
    queryKey: QUERY_KEYS.syncHistoryRunPipeline(syncId, selectedRunId ?? 0),
    queryFn: ({ signal }) => syncsAPI.getSyncPipeline(syncId, selectedRunId as number, signal),
    enabled: selectedRunId !== null,
    refetchInterval: getPollInterval(),
  });

  // The old tick cleared the live pipeline on a failed poll; mirror that
  // on top of the retained cache entry (a failed latest fetch -> null).
  const livePipeline =
    livePipelineQuery.data &&
    livePipelineQuery.error &&
    livePipelineQuery.errorUpdatedAt > livePipelineQuery.dataUpdatedAt
      ? null
      : (livePipelineQuery.data ?? null);

  const pipelineActive =
    livePipeline !== null &&
    (livePipeline.orchestrator.status === "running" || hasRunningTarget(livePipeline));
  const selectedActive = hasRunningTarget(selectedPipelineQuery.data ?? null);
  const active = pipelineActive || selectedActive;
  const pollInterval = active
    ? POLLING_CONFIG.SYNC_HISTORY_ACTIVE_INTERVAL
    : POLLING_CONFIG.SYNC_HISTORY_IDLE_INTERVAL;

  const historyQuery = useQuery({
    queryKey: QUERY_KEYS.syncHistory(syncId, windowSize),
    queryFn: ({ signal }) => fetchHistoryWindow(syncId, windowSize, signal),
    // Keep the previous window on screen while a grown window loads, but
    // never across a sync switch (key index 1 is the sync id).
    placeholderData: (previousData, previousQuery) =>
      previousQuery?.queryKey[1] === syncId ? previousData : undefined,
    // loadOlderRuns drives window growth via fetchQuery; the observer
    // must not mount-refetch a just-settled window fetch when data is
    // already cached.
    refetchOnMount: false,
    refetchInterval: pollInterval,
  });

  useEffect(() => {
    if (historyQuery.data) {
      lastGoodRef.current = { syncId, result: historyQuery.data };
    }
  }, [historyQuery.data, syncId]);

  const displayedHistory: HistoryWindow | undefined =
    historyQuery.data ??
    (lastGoodRef.current?.syncId === syncId ? lastGoodRef.current.result : undefined);
  const runs = displayedHistory?.runs ?? [];
  const neverLoaded = lastGoodRef.current?.syncId !== syncId && historyQuery.data === undefined;

  const selectedRun = runs.find((run) => run.id === selectedRunId) ?? null;
  const prevRun =
    selectedRun !== null
      ? (runs
          .slice(runs.findIndex((run) => run.id === selectedRun.id) + 1)
          .find((run) => run.target_id === selectedRun.target_id) ?? null)
      : null;
  const diffParams =
    selectedRun !== null && selectedRun.status !== "running" && prevRun !== null
      ? { fromRunId: prevRun.id, toRunId: selectedRun.id }
      : null;

  const diffQuery = useQuery({
    queryKey: QUERY_KEYS.syncHistoryDiff(
      syncId,
      diffParams?.fromRunId ?? 0,
      diffParams?.toRunId ?? 0,
    ),
    queryFn: ({ signal }) =>
      syncsAPI.getSyncDiff(
        syncId,
        diffParams?.fromRunId as number,
        diffParams?.toRunId as number,
        signal,
      ),
    enabled: diffParams !== null,
  });

  const selectRun = useCallback(
    async (run: SyncRun) => {
      if (selectedRunId === run.id) {
        setSelectedRunId(null);
        return;
      }
      setSelectedRunId(run.id);
    },
    [selectedRunId],
  );

  const loadOlderRuns = useCallback(async () => {
    if (loadingOlderRef.current) return;
    const nextWindow = windowRef.current + HISTORY_PAGE_SIZE;
    loadingOlderRef.current = true;
    setLoadingOlderRuns(true);
    setAttemptedWindow(nextWindow);
    windowRef.current = nextWindow;
    setWindowSize(nextWindow);
    try {
      await queryClient.fetchQuery({
        queryKey: QUERY_KEYS.syncHistory(syncId, nextWindow),
        queryFn: ({ signal }) => fetchHistoryWindow(syncId, nextWindow, signal),
        staleTime: 0,
      });
    } catch {
      // Surfaced via the history query state (olderRunsError below); the
      // loaded runs stay on screen through the last-good fallback.
    } finally {
      loadingOlderRef.current = false;
      if (syncIdRef.current === syncId) {
        setLoadingOlderRuns(false);
      }
    }
  }, [queryClient, syncId]);
  return {
    runs,
    loading: historyQuery.isLoading && neverLoaded,
    error: historyQuery.error && neverLoaded ? "Failed to load sync history" : null,
    selectedRunId,
    diff: (diffQuery.data ?? null) as SyncDiffResponse | null,
    diffLoading: diffQuery.isLoading,
    pipeline: (selectedPipelineQuery.data ?? null) as PipelineStatusResponse | null,
    pipelineLoading: selectedPipelineQuery.isLoading,
    pipelineError: selectedPipelineQuery.error ? "Failed to load pipeline" : null,
    livePipeline,
    pipelineActive,
    selectRun,
    lastUpdated: historyQuery.dataUpdatedAt ? new Date(historyQuery.dataUpdatedAt) : null,
    hasMoreRuns: displayedHistory?.hasMore ?? false,
    loadingOlderRuns,
    olderRunsError:
      attemptedWindow === windowSize && historyQuery.data === undefined && historyQuery.error
        ? "Failed to load older runs"
        : null,
    loadOlderRuns,
  };
}
