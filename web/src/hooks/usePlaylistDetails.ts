/**
 * Hook for managing playlist tracks and details
 *
 * Race safety: tracks are a query keyed by sync id (see below), so a slow
 * response for a previously selected sync can never overwrite the current
 * one. Manual
 * matches are tracked **per trackKey** (a Map of generation+controller), so
 * matches for different tracks proceed independently — only a re-match of
 * the same track supersedes itself. Switching syncs or clearing details
 * invalidates all in-flight matches *silently* (`superseded: true`, no
 * user-facing cancellation). Match polling runs to a terminal state with a
 * long deadline, retries transient polling errors, and reports FAILURE /
 * REVOKED / RULE_CONFIG_ERROR / timeout as distinct outcomes — never as a
 * generic "Match completed".
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef, useState } from "react";
import { QUERY_KEYS } from "../api/query-keys";
import {
  type MatchTrackInput,
  type MatchTrackResponse,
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
  /**
   * True when this attempt was superseded (same-track re-match, sync switch,
   * or clear) rather than reaching a terminal state. Callers must not surface
   * it as a cancellation toast — the newer attempt/context owns reporting.
   */
  superseded?: boolean;
};

interface MatchRecord {
  syncId: number;
  controller: AbortController;
  contextGeneration: number;
}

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
  const queryClient = useQueryClient();
  // Tracks are a TanStack query keyed by the requested sync: switching
  // syncs changes the key (superseding the previous fetch, whose signal
  // cancelQueries aborts), and fetchPlaylistTracks drives the load
  // through fetchQuery so callers that awaited the old imperative fetch
  // still settle after the tracks land. Same-sync refetches force a
  // fetch (staleTime 0 for that call) without touching in-flight matches.
  const [requestedSyncId, setRequestedSyncId] = useState<number | null>(null);
  const [matchingTracks, setMatchingTracks] = useState<Set<string>>(new Set());

  const requestedSyncIdRef = useRef<number | null>(null);
  // Tracks errors clear at fetch/match start (the old setError(null));
  // remember the error timestamp at clear time so a prior error stays
  // hidden while a later failure (new timestamp) surfaces again.
  const tracksErrorUpdatedAtRef = useRef(0);
  const clearedTracksErrorAtRef = useRef(0);
  const clearTracksError = useCallback(() => {
    clearedTracksErrorAtRef.current = tracksErrorUpdatedAtRef.current;
  }, []);

  const tracksQuery = useQuery({
    queryKey: QUERY_KEYS.syncTracks(requestedSyncId ?? 0),
    queryFn: ({ signal }) => syncsAPI.getSyncTracks(requestedSyncId as number, signal),
    enabled: requestedSyncId !== null,
    // fetchPlaylistTracks drives fetches imperatively (fetchQuery); the
    // observer must not mount-refetch a just-settled fetchQuery result
    // when data is already cached.
    refetchOnMount: false,
  });
  tracksErrorUpdatedAtRef.current = tracksQuery.errorUpdatedAt;

  // Per-trackKey match records; a match is current only while its own record
  // is still registered for its key, its context generation is unchanged,
  // and its controller has not been aborted.
  const matchRecordsRef = useRef(new Map<string, MatchRecord>());
  const matchContextGenerationRef = useRef(0);

  // Silently invalidate matches (optionally sparing one sync's). Invalidated
  // attempts resolve with `superseded: true` and never toast a cancellation.
  const invalidateMatches = useCallback((exceptSyncId: number | null) => {
    let invalidatedAny = false;
    for (const [trackKey, record] of matchRecordsRef.current) {
      if (exceptSyncId !== null && record.syncId === exceptSyncId) continue;
      record.controller.abort();
      matchRecordsRef.current.delete(trackKey);
      invalidatedAny = true;
    }
    if (invalidatedAny) {
      setMatchingTracks(
        (prev) => new Set([...prev].filter((key) => matchRecordsRef.current.has(key))),
      );
    }
  }, []);

  const fetchPlaylistTracks = useCallback(
    async (syncId: number) => {
      clearTracksError();
      // Sync switch: matches belonging to another sync are stale — drop them
      // silently. Same-sync refetches (e.g. a poll refresh) leave matches be.
      invalidateMatches(syncId);
      const previousSyncId = requestedSyncIdRef.current;
      if (previousSyncId !== null && previousSyncId !== syncId) {
        void queryClient.cancelQueries({ queryKey: QUERY_KEYS.syncTracks(previousSyncId) });
      }
      requestedSyncIdRef.current = syncId;
      setRequestedSyncId(syncId);
      try {
        await queryClient.fetchQuery({
          queryKey: QUERY_KEYS.syncTracks(syncId),
          queryFn: ({ signal }) => syncsAPI.getSyncTracks(syncId, signal),
          staleTime: 0,
        });
      } catch {
        // Surfaced through the tracks query error (see the return below).
      }
    },
    [clearTracksError, invalidateMatches, queryClient],
  );

  const pollTask = useCallback(
    async (
      taskId: string,
      syncId: number,
      isCurrent: () => boolean,
      controller: AbortController,
    ): Promise<MatchOutcome> => {
      const cancelled: MatchOutcome = {
        matched: false,
        message: CANCELLED_MESSAGE,
        superseded: true,
      };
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
      // Per-trackKey record: re-matching the SAME track supersedes only this
      // key's previous attempt; other tracks' matches are untouched.
      const previous = matchRecordsRef.current.get(trackKey);
      previous?.controller.abort();
      const record: MatchRecord = {
        syncId,
        controller: new AbortController(),
        contextGeneration: matchContextGenerationRef.current,
      };
      matchRecordsRef.current.set(trackKey, record);
      const { controller } = record;
      const isCurrent = () =>
        matchRecordsRef.current.get(trackKey) === record &&
        record.contextGeneration === matchContextGenerationRef.current &&
        !controller.signal.aborted;
      const superseded: MatchOutcome = {
        matched: false,
        message: CANCELLED_MESSAGE,
        superseded: true,
      };

      setMatchingTracks((prev) => new Set(prev).add(trackKey));
      clearTracksError();
      try {
        const result = await syncsAPI.matchTrack(
          syncId,
          input,
          targetId,
          sourceItemId,
          controller.signal,
        );
        if (!isCurrent()) return superseded;
        if (result.task_id) {
          return await pollTask(result.task_id, syncId, isCurrent, controller);
        }
        return result;
      } catch (err) {
        if (!isCurrent()) return superseded;
        // Returned as the outcome message (the caller toasts it once)
        // instead of also setting hook `error`, which would double-toast.
        return { matched: false, message: getErrorMessage(err, "Failed to match track") };
      } finally {
        // Clean up only if no newer attempt for this key has taken over;
        // after context invalidation the key is already gone (no-op delete).
        const current = matchRecordsRef.current.get(trackKey);
        if (!current || current === record) {
          if (current === record) matchRecordsRef.current.delete(trackKey);
          setMatchingTracks((prev) => {
            const next = new Set(prev);
            next.delete(trackKey);
            return next;
          });
        }
      }
    },
    [clearTracksError, pollTask],
  );

  const clearPlaylistDetails = useCallback(() => {
    clearTracksError();
    const currentSyncId = requestedSyncIdRef.current;
    if (currentSyncId !== null) {
      void queryClient.cancelQueries({ queryKey: QUERY_KEYS.syncTracks(currentSyncId) });
    }
    requestedSyncIdRef.current = null;
    // Drop every in-flight match silently: their attempts resolve as
    // superseded and must not toast into the (now closed) context.
    matchContextGenerationRef.current += 1;
    invalidateMatches(null);
    setRequestedSyncId(null);
  }, [clearTracksError, invalidateMatches, queryClient]);

  const playlistDetails = requestedSyncId !== null ? (tracksQuery.data ?? null) : null;
  const tracksError =
    tracksQuery.error &&
    !tracksQuery.isFetching &&
    tracksQuery.errorUpdatedAt !== clearedTracksErrorAtRef.current
      ? getErrorMessage(tracksQuery.error, "Failed to load playlist tracks")
      : null;

  return {
    playlistDetails,
    loading: requestedSyncId !== null && tracksQuery.isFetching,
    error: tracksError,
    matchingTracks,
    fetchPlaylistTracks,
    matchTrack,
    clearPlaylistDetails,
  };
}
