import { useCallback, useEffect, useRef, useState } from "react";
import {
  type PipelineStatusResponse,
  type SyncDiffResponse,
  type SyncRun,
  syncsAPI,
} from "../api/syncs";

function hasRunningTarget(pipeline: PipelineStatusResponse | null): boolean {
  return pipeline?.targets.some((target) => target.status === "running") ?? false;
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
        const history = await syncsAPI.getSyncHistory(syncId);
        if (cancelled || generation !== tickGeneration) return;
        setRuns(history);
        setLastUpdated(new Date());
        setError(null);
      } catch {
        if (!cancelled && generation === tickGeneration) {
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

      if (!cancelled) timeout = window.setTimeout(tick, active ? 2000 : 10000);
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
  };
}
