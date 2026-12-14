import { useCallback, useEffect, useRef, useState } from "react";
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
// The poller refetches the newest ``loadedCount`` runs each tick so pages
// appended via "load older" survive refreshes; offset paging beyond the
// loaded window is append-only (deduped by run id) via loadOlderRuns.
const HISTORY_PAGE_SIZE = 200;

// Backend cap on a single history request (FastAPI ``limit`` le=1000).
// The loaded window can grow past this via loadOlderRuns, so the poller
// refetches it in sequential chunks of at most this many per request —
// never one oversized request (which the API would reject with 422).
const HISTORY_MAX_LIMIT = 1000;

function dedupeRuns(runs: SyncRun[]): SyncRun[] {
  const seen = new Set<number>();
  return runs.filter((run) => {
    if (seen.has(run.id)) return false;
    seen.add(run.id);
    return true;
  });
}

export function useSyncHistory(syncId: number) {
  const [runs, setRuns] = useState<SyncRun[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const selectedRunRef = useRef<number | null>(null);
  const syncIdRef = useRef(syncId);
  const selectionGenerationRef = useRef(0);
  const pipelineGenerationRef = useRef(0);
  const pipelineRef = useRef<PipelineStatusResponse | null>(null);
  const [diff, setDiff] = useState<SyncDiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [pipeline, setPipeline] = useState<PipelineStatusResponse | null>(null);
  const [pipelineLoading, setPipelineLoading] = useState(false);
  const [pipelineError, setPipelineError] = useState<string | null>(null);
  const [livePipeline, setLivePipeline] = useState<PipelineStatusResponse | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [hasMoreRuns, setHasMoreRuns] = useState(false);
  const [loadingOlderRuns, setLoadingOlderRuns] = useState(false);
  const [olderRunsError, setOlderRunsError] = useState<string | null>(null);
  const loadedCountRef = useRef(HISTORY_PAGE_SIZE);
  const loadingOlderRef = useRef(false);
  const loadOlderGenerationRef = useRef(0);
  // True once any history fetch has succeeded for this sync: a later
  // refresh failure then keeps the loaded runs on screen instead of
  // blanking the view behind the error alert.
  const hasLoadedRunsRef = useRef(false);

  const fetchPipeline = useCallback(
    async (runId: number) => {
      const selection = selectionGenerationRef.current;
      const generation = ++pipelineGenerationRef.current;
      const isCurrent = () =>
        syncIdRef.current === syncId &&
        selection === selectionGenerationRef.current &&
        generation === pipelineGenerationRef.current &&
        selectedRunRef.current === runId;

      setPipelineLoading(true);
      setPipelineError(null);
      try {
        const result = await syncsAPI.getSyncPipeline(syncId, runId);
        if (!isCurrent()) return;
        pipelineRef.current = result;
        setPipeline(result);
      } catch {
        if (!isCurrent()) return;
        pipelineRef.current = null;
        setPipeline(null);
        setPipelineError("Failed to load pipeline");
      } finally {
        if (isCurrent()) setPipelineLoading(false);
      }
    },
    [syncId],
  );

  // A single poller owns history and live pipeline refreshes. A generation
  // counter prevents a slow response from overwriting a newer tick.
  useEffect(() => {
    let cancelled = false;
    let timeout: number | undefined;
    let tickGeneration = 0;
    syncIdRef.current = syncId;
    loadedCountRef.current = HISTORY_PAGE_SIZE;
    loadingOlderRef.current = false;
    hasLoadedRunsRef.current = false;
    loadOlderGenerationRef.current += 1;
    setHasMoreRuns(false);
    setLoadingOlderRuns(false);
    setOlderRunsError(null);

    const tick = async () => {
      if (cancelled) return;
      const generation = ++tickGeneration;
      let liveActive = false;

      try {
        const current = await syncsAPI.getSyncPipeline(syncId);
        if (cancelled || generation !== tickGeneration) return;
        setLivePipeline(current);
        liveActive = current.orchestrator.status === "running" || hasRunningTarget(current);
      } catch {
        if (!cancelled && generation === tickGeneration) setLivePipeline(null);
      }

      try {
        // Refetch the loaded window in sequential chunks of at most
        // HISTORY_MAX_LIMIT: loadOlderRuns can grow the window past the
        // backend's single-request cap, and one oversized request would
        // 422 on every tick. Chunks apply atomically (a mid-chunk
        // failure discards the partial refetch, keeping the runs already
        // on screen), deduped by id in case the window shifts between
        // chunk requests.
        // A zero-length window (all runs deleted, or none loaded yet)
        // still fetches one first page rather than an empty loop.
        const requested = Math.max(loadedCountRef.current, HISTORY_PAGE_SIZE);
        const fetchedRuns: SyncRun[] = [];
        let fetchedCount = 0;
        let sawShortPage = false;
        for (let offset = 0; offset < requested; offset += HISTORY_MAX_LIMIT) {
          const limit = Math.min(HISTORY_MAX_LIMIT, requested - offset);
          const page = await syncsAPI.getSyncHistory(syncId, { limit, offset });
          if (cancelled || generation !== tickGeneration) return;
          fetchedRuns.push(...page);
          fetchedCount += page.length;
          if (page.length < limit) {
            sawShortPage = true;
            break;
          }
        }
        const history = dedupeRuns(fetchedRuns);
        setRuns(history);
        hasLoadedRunsRef.current = true;
        loadedCountRef.current = history.length;
        setHasMoreRuns(!sawShortPage && fetchedCount >= requested);
        setLastUpdated(new Date());
        setError(null);
      } catch {
        if (!cancelled && generation === tickGeneration && !hasLoadedRunsRef.current) {
          setError("Failed to load sync history");
        }
      } finally {
        if (!cancelled && generation === tickGeneration) setLoading(false);
      }

      const active = liveActive || hasRunningTarget(pipelineRef.current);
      const runId = selectedRunRef.current;
      if (!cancelled && runId !== null && active) {
        const selection = selectionGenerationRef.current;
        const pipelineGeneration = ++pipelineGenerationRef.current;
        const isCurrent = () =>
          syncIdRef.current === syncId &&
          selection === selectionGenerationRef.current &&
          pipelineGeneration === pipelineGenerationRef.current &&
          selectedRunRef.current === runId;
        try {
          const result = await syncsAPI.getSyncPipeline(syncId, runId);
          if (!cancelled && isCurrent()) {
            pipelineRef.current = result;
            setPipeline(result);
            setPipelineError(null);
            setPipelineLoading(false);
          }
        } catch {
          if (!cancelled && isCurrent()) {
            setPipelineError("Failed to load pipeline");
            setPipelineLoading(false);
          }
        }
      }

      if (!cancelled)
        timeout = window.setTimeout(
          tick,
          active
            ? POLLING_CONFIG.SYNC_HISTORY_ACTIVE_INTERVAL
            : POLLING_CONFIG.SYNC_HISTORY_IDLE_INTERVAL,
        );
    };

    setLoading(true);
    setError(null);
    void tick();
    return () => {
      cancelled = true;
      if (timeout) window.clearTimeout(timeout);
    };
  }, [syncId]);

  const pipelineActive =
    livePipeline !== null &&
    (livePipeline.orchestrator.status === "running" || hasRunningTarget(livePipeline));

  const selectRun = useCallback(
    async (run: SyncRun) => {
      const selection = ++selectionGenerationRef.current;

      if (selectedRunId === run.id) {
        selectedRunRef.current = null;
        setSelectedRunId(null);
        setDiff(null);
        pipelineRef.current = null;
        setPipeline(null);
        setPipelineLoading(false);
        setPipelineError(null);
        return;
      }

      selectedRunRef.current = run.id;
      setSelectedRunId(run.id);
      setDiff(null);
      pipelineRef.current = null;
      setPipeline(null);
      void fetchPipeline(run.id);

      if (run.status === "running") {
        setDiffLoading(false);
        return;
      }

      const currentIndex = runs.findIndex((candidate) => candidate.id === run.id);
      const prevRun =
        runs.slice(currentIndex + 1).find((candidate) => candidate.target_id === run.target_id) ||
        null;

      if (!prevRun) {
        setDiff(null);
        return;
      }

      setDiffLoading(true);
      const isCurrentSelection = () =>
        syncIdRef.current === syncId &&
        selection === selectionGenerationRef.current &&
        selectedRunRef.current === run.id;
      try {
        const result = await syncsAPI.getSyncDiff(syncId, prevRun.id, run.id);
        if (!isCurrentSelection()) return;
        setDiff(result);
      } catch {
        if (!isCurrentSelection()) return;
        setDiff(null);
      } finally {
        if (isCurrentSelection()) setDiffLoading(false);
      }
    },
    [fetchPipeline, runs, selectedRunId, syncId],
  );

  // Append the next older page. Deduped by run id (runs landing between
  // pages shift the offset window) with existing order preserved; the
  // offset advances by the raw page size so shifting cannot re-fetch
  // the same window forever. A failure leaves the loaded runs intact
  // and surfaces inline (olderRunsError) instead of blanking the view.
  const loadOlderRuns = useCallback(async () => {
    if (loadingOlderRef.current) return;
    const offset = loadedCountRef.current;
    const generation = ++loadOlderGenerationRef.current;
    const isCurrent = () =>
      syncIdRef.current === syncId && generation === loadOlderGenerationRef.current;
    loadingOlderRef.current = true;
    setLoadingOlderRuns(true);
    setOlderRunsError(null);
    try {
      const page = await syncsAPI.getSyncHistory(syncId, {
        limit: HISTORY_PAGE_SIZE,
        offset,
      });
      if (!isCurrent()) return;
      loadedCountRef.current = offset + page.length;
      hasLoadedRunsRef.current = true;
      setHasMoreRuns(page.length >= HISTORY_PAGE_SIZE);
      setRuns((previous) => {
        const seen = new Set(previous.map((run) => run.id));
        return [...previous, ...page.filter((run) => !seen.has(run.id))];
      });
    } catch {
      if (isCurrent()) setOlderRunsError("Failed to load older runs");
    } finally {
      if (isCurrent()) {
        loadingOlderRef.current = false;
        setLoadingOlderRuns(false);
      }
    }
  }, [syncId]);

  return {
    runs,
    loading,
    error,
    selectedRunId,
    diff,
    diffLoading,
    pipeline,
    pipelineLoading,
    pipelineError,
    livePipeline,
    pipelineActive,
    selectRun,
    lastUpdated,
    hasMoreRuns,
    loadingOlderRuns,
    olderRunsError,
    loadOlderRuns,
  };
}
