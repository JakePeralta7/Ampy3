/**
 * Hook for managing playlist tracks and details
 *
 * Race safety: a monotonic generation counter plus AbortControllers (the
 * pattern from useSyncHistory) guarantee a slow response for a previously
 * selected sync can never overwrite the current one. Manual-match polling
 * runs to a terminal state with a long deadline, retries transient polling
 * errors, and reports FAILURE / REVOKED / RULE_CONFIG_ERROR / timeout as
 * distinct outcomes — never as a generic "Match completed".
 */

import { useCallback, useRef, useState } from "react";
import {
  type MatchTrackInput,
  type MatchTrackResponse,
  type SyncTracksResponse,
  syncsAPI,
  type TaskStatusResponse,
} from "../api/syncs";
import { getErrorMessage } from "../lib/utils";

export const MATCH_POLL_INTERVAL_MS = 500;
export const MATCH_POLL_DEADLINE_MS = 120_000;
export const MATCH_POLL_MAX_TRANSIENT_ERRORS = 5;

const CANCELLED_MESSAGE = "Match cancelled";

type MatchOutcome = Pick<MatchTrackResponse, "matched" | "message"> & {
  score?: number | null;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function failureDetail(result: unknown): string | null {
  if (typeof result === "string" && result.trim()) return result;
  if (isRecord(result)) {
    for (const key of ["message", "error", "detail"]) {
      const value = result[key];
      if (typeof value === "string" && value.trim()) return value;
    }
  }
  return null;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function usePlaylistDetails() {
  const [playlistDetails, setPlaylistDetails] = useState<SyncTracksResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [matchingTracks, setMatchingTracks] = useState<Set<string>>(new Set());

  const generationRef = useRef(0);
  const tracksAbortRef = useRef<AbortController | null>(null);
  const matchAbortRef = useRef<AbortController | null>(null);

  const fetchPlaylistTracks = useCallback(async (syncId: number) => {
    const generation = ++generationRef.current;
    tracksAbortRef.current?.abort();
    const controller = new AbortController();
    tracksAbortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const details = await syncsAPI.getSyncTracks(syncId, controller.signal);
      if (generation !== generationRef.current) return;
      setPlaylistDetails(details);
    } catch (err) {
      if (generation !== generationRef.current || controller.signal.aborted) return;
      setError(getErrorMessage(err, "Failed to load playlist tracks"));
    } finally {
      if (generation === generationRef.current) setLoading(false);
    }
  }, []);

  const pollTask = useCallback(
    async (
      taskId: string,
      syncId: number,
      generation: number,
      controller: AbortController,
    ): Promise<MatchOutcome> => {
      const isCurrent = () => generation === generationRef.current && !controller.signal.aborted;
      const cancelled: MatchOutcome = { matched: false, message: CANCELLED_MESSAGE };
      const refreshIfCurrent = async () => {
        if (isCurrent()) await fetchPlaylistTracks(syncId);
      };

      const handleReadyResult = async (status: TaskStatusResponse): Promise<MatchOutcome> => {
        await refreshIfCurrent();
        const result = status.result;
        if (isRecord(result) && result.status === "RULE_CONFIG_ERROR") {
          return {
            matched: false,
            message:
              failureDetail(result) ??
              "Match rule configuration error — fix the match rule, then try again.",
          };
        }
        if (isRecord(result) && typeof result.matched === "boolean") {
          const matched = result.matched;
          return {
            matched,
            message:
              typeof result.message === "string" && result.message
                ? result.message
                : matched
                  ? "Track matched"
                  : "No match found",
            score: typeof result.score === "number" ? result.score : null,
          };
        }
        if (isRecord(result) && result.status === "DISPATCHED" && Array.isArray(result.targets)) {
          // Aggregated parent result (Task 7): ready only once every child
          // run is terminal. Derive the outcome from the per-target states.
          const targets = result.targets.filter(isRecord);
          const failed = targets.filter((t) => t.status === "failed");
          const matchedAny = targets.some(
            (t) => t.status === "completed" && Number(t.matched_count ?? 0) > 0,
          );
          if (failed.length > 0 && !matchedAny) {
            const detail = failed
              .map((t) => (typeof t.error === "string" && t.error ? t.error : null))
              .filter(Boolean)
              .join("; ");
            return {
              matched: false,
              message: detail ? `Match failed: ${detail}` : "Match failed",
            };
          }
          return matchedAny
            ? { matched: true, message: "Track matched" }
            : { matched: false, message: "No match found" };
        }
        return { matched: false, message: "Match completed" };
      };

      const deadline = Date.now() + MATCH_POLL_DEADLINE_MS;
      let transientErrors = 0;

      while (Date.now() < deadline) {
        if (!isCurrent()) return cancelled;
        await sleep(MATCH_POLL_INTERVAL_MS);
        if (!isCurrent()) return cancelled;

        let status: TaskStatusResponse;
        try {
          status = await syncsAPI.getTaskStatus(taskId, controller.signal);
          transientErrors = 0;
        } catch (err) {
          if (!isCurrent()) return cancelled;
          transientErrors += 1;
          if (transientErrors >= MATCH_POLL_MAX_TRANSIENT_ERRORS) {
            await refreshIfCurrent();
            return {
              matched: false,
              message: getErrorMessage(err, "Failed to check match status"),
            };
          }
          continue;
        }
        if (!isCurrent()) return cancelled;

        const state = String(status.status ?? "").toUpperCase();
        const result = status.result;

        if (state === "FAILURE" || state === "REVOKED") {
          await refreshIfCurrent();
          if (state === "REVOKED") {
            return { matched: false, message: "Match was cancelled before it completed" };
          }
          const detail = failureDetail(result);
          return {
            matched: false,
            message: detail ? `Match failed: ${detail}` : "Match failed",
          };
        }

        if (isRecord(result) && result.status === "RULE_CONFIG_ERROR") {
          return handleReadyResult(status);
        }

        if (status.ready) {
          return handleReadyResult(status);
        }

        // Not ready: PENDING / STARTED / RETRY / RUNNING / DISPATCHED
        // (including Task 7's aggregated `{ready:false, status:"RUNNING"}`
        // while child runs are still in flight) — keep polling.
      }

      await refreshIfCurrent();
      return {
        matched: false,
        message: "Match timed out — it may still finish in the background. Refresh to check.",
      };
    },
    [fetchPlaylistTracks],
  );

  const matchTrack = useCallback(
    async (
      syncId: number,
      trackKey: string,
      input: MatchTrackInput,
      targetId?: string,
      sourceItemId?: string,
    ): Promise<MatchOutcome> => {
      const generation = ++generationRef.current;
      matchAbortRef.current?.abort();
      const controller = new AbortController();
      matchAbortRef.current = controller;
      const isCurrent = () => generation === generationRef.current && !controller.signal.aborted;

      // The in-flight tracks fetch this generation superseded will not clear
      // `loading` itself (its finally-check sees a stale generation).
      setLoading(false);
      setMatchingTracks((prev) => new Set(prev).add(trackKey));
      setError(null);
      try {
        const result = await syncsAPI.matchTrack(
          syncId,
          input,
          targetId,
          sourceItemId,
          controller.signal,
        );
        if (!isCurrent()) return { matched: false, message: CANCELLED_MESSAGE };
        if (result.task_id) {
          return await pollTask(result.task_id, syncId, generation, controller);
        }
        return result;
      } catch (err) {
        if (!isCurrent()) return { matched: false, message: CANCELLED_MESSAGE };
        // Returned as the outcome message (the caller toasts it once)
        // instead of also setting hook `error`, which would double-toast.
        return { matched: false, message: getErrorMessage(err, "Failed to match track") };
      } finally {
        setMatchingTracks((prev) => {
          const next = new Set(prev);
          next.delete(trackKey);
          return next;
        });
      }
    },
    [pollTask],
  );

  const clearPlaylistDetails = useCallback(() => {
    generationRef.current += 1;
    tracksAbortRef.current?.abort();
    matchAbortRef.current?.abort();
    setPlaylistDetails(null);
    setError(null);
    setLoading(false);
  }, []);

  return {
    playlistDetails,
    loading,
    error,
    matchingTracks,
    fetchPlaylistTracks,
    matchTrack,
    clearPlaylistDetails,
  };
}
