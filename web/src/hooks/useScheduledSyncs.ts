/**
 * Hook for managing scheduled playlist syncs.
 *
 * Piloted on TanStack Query (see ../api/query-client.ts conventions): the
 * list is one query keyed QUERY_KEYS.scheduledSyncs, and every mutation
 * invalidates it on success. The hand-rolled predecessor kept local
 * post-success patches (await the call, then splice the result into local
 * state); invalidation replaces those patches - no optimistic updates are
 * added. TanStack also replaces the manual in-flight dedup, generation
 * counters, and hasSyncsChanged re-render guard (structural sharing keeps
 * the previous data reference when a poll returns unchanged rows).
 *
 * Refresh cadence is preserved via refetchInterval: the shared 30s poll,
 * plus the fast poll after sync-now (3s for up to 60s, stopping when the
 * sync's last_synced_at changes, on a poll failure, or on timeout) - the
 * same behaviour the old setInterval fast poll implemented, now driven by
 * the query interval instead of a second manual fetch loop.
 *
 * The page-facing interface is unchanged: mutations throw and the calling
 * page owns the single error toast (or the form's inline error); the
 * error state stays reserved for load failures, surfaced as a banner.
 * A load error clears on the next successful fetch, as the old load()
 * cleared it on success.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { QUERY_KEYS } from "../api/query-keys";
import {
  type CreateScheduledSyncInput,
  type ScheduledSync,
  scheduledSyncsAPI,
  type UpdateScheduledSyncInput,
} from "../api/schedules";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

interface UseScheduledSyncsReturn {
  syncs: ScheduledSync[];
  loading: boolean;
  error: string | null;
  refreshing: boolean;
  refetch: (isBackground?: boolean) => Promise<void>;
  createSync: (input: CreateScheduledSyncInput) => Promise<ScheduledSync>;
  updateSync: (syncId: number, input: UpdateScheduledSyncInput) => Promise<ScheduledSync>;
  deleteSync: (syncId: number) => Promise<void>;
  triggerSyncNow: (syncId: number) => Promise<string>;
  bulkSyncNow: (ids: number[]) => Promise<void>;
  bulkToggleActive: (ids: number[], isActive: boolean) => Promise<void>;
  bulkDelete: (ids: number[]) => Promise<void>;
  lastUpdated: Date | null;
}

interface FastPoll {
  syncId: number;
  lastSyncedBefore: string | null;
  startedAt: number;
}

export function useScheduledSyncs(): UseScheduledSyncsReturn {
  const queryClient = useQueryClient();
  const [fastPoll, setFastPoll] = useState<FastPoll | null>(null);

  const query = useQuery({
    queryKey: QUERY_KEYS.scheduledSyncs,
    queryFn: ({ signal }) => scheduledSyncsAPI.listScheduledSyncs(false, signal),
    refetchInterval: fastPoll
      ? POLLING_CONFIG.SCHEDULED_FAST_POLL_INTERVAL
      : POLLING_CONFIG.DEFAULT_INTERVAL,
  });

  // Fast poll stop conditions (parity with the old interval loop): the
  // triggered sync landed (last_synced_at moved), a poll fetch failed, or
  // the window elapsed (timeout effect below). Re-triggering replaces the
  // fast poll wholesale, as stopFastPoll() plus restart did before.
  useEffect(() => {
    if (!fastPoll) return;
    const updated = query.data?.find((sync) => sync.id === fastPoll.syncId);
    if (updated && updated.last_synced_at !== fastPoll.lastSyncedBefore) {
      setFastPoll(null);
      return;
    }
    if (query.error !== null && query.errorUpdatedAt > fastPoll.startedAt) {
      setFastPoll(null);
    }
  }, [fastPoll, query.data, query.error, query.errorUpdatedAt]);

  useEffect(() => {
    if (!fastPoll) return;
    const timeout = setTimeout(() => setFastPoll(null), POLLING_CONFIG.SCHEDULED_FAST_POLL_WINDOW);
    return () => clearTimeout(timeout);
  }, [fastPoll]);

  const invalidate = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.scheduledSyncs });
  }, [queryClient]);

  const { mutateAsync: createAsync } = useMutation({
    mutationFn: (input: CreateScheduledSyncInput) => scheduledSyncsAPI.createScheduledSync(input),
    onSuccess: invalidate,
  });

  const { mutateAsync: updateAsync } = useMutation({
    mutationFn: ({ syncId, input }: { syncId: number; input: UpdateScheduledSyncInput }) =>
      scheduledSyncsAPI.updateScheduledSync(syncId, input),
    onSuccess: invalidate,
  });

  const { mutateAsync: deleteAsync } = useMutation({
    mutationFn: (syncId: number) => scheduledSyncsAPI.deleteScheduledSync(syncId),
    onSuccess: invalidate,
  });

  // Triggering a sync does not invalidate: the fast poll interval drives
  // the refresh until the run lands, exactly as the old loop did not
  // refetch immediately on trigger.
  const { mutateAsync: triggerAsync } = useMutation({
    mutationFn: (syncId: number) => scheduledSyncsAPI.triggerSyncNow(syncId),
  });

  const { mutateAsync: bulkSyncNowAsync } = useMutation({
    mutationFn: (ids: number[]) => scheduledSyncsAPI.bulkSyncNow(ids),
    onSuccess: invalidate,
  });

  const { mutateAsync: bulkToggleActiveAsync } = useMutation({
    mutationFn: ({ ids, isActive }: { ids: number[]; isActive: boolean }) =>
      scheduledSyncsAPI.bulkToggleActive(ids, isActive),
    onSuccess: invalidate,
  });

  const { mutateAsync: bulkDeleteAsync } = useMutation({
    mutationFn: (ids: number[]) => scheduledSyncsAPI.bulkDelete(ids),
    onSuccess: invalidate,
  });

  // Manual/background refetch collapses into the query refetch; TanStack
  // dedups concurrent fetches. The isBackground flag only steered the old
  // loading-vs-refreshing split, which is now derived from query state.
  const refetch = useCallback(async () => {
    await query.refetch();
  }, [query]);

  const createSync = useCallback(
    async (input: CreateScheduledSyncInput): Promise<ScheduledSync> => {
      return createAsync(input);
    },
    [createAsync],
  );

  const updateSync = useCallback(
    async (syncId: number, input: UpdateScheduledSyncInput): Promise<ScheduledSync> => {
      return updateAsync({ syncId, input });
    },
    [updateAsync],
  );

  const deleteSync = useCallback(
    async (syncId: number): Promise<void> => {
      await deleteAsync(syncId);
    },
    [deleteAsync],
  );

  const triggerSyncNow = useCallback(
    async (syncId: number): Promise<string> => {
      const result = await triggerAsync(syncId);
      const syncBefore = queryClient
        .getQueryData<ScheduledSync[]>(QUERY_KEYS.scheduledSyncs)
        ?.find((sync) => sync.id === syncId);
      setFastPoll({
        syncId,
        lastSyncedBefore: syncBefore?.last_synced_at ?? null,
        startedAt: Date.now(),
      });
      return result.task_id;
    },
    [triggerAsync, queryClient],
  );

  const bulkSyncNow = useCallback(
    async (ids: number[]): Promise<void> => {
      await bulkSyncNowAsync(ids);
    },
    [bulkSyncNowAsync],
  );

  const bulkToggleActive = useCallback(
    async (ids: number[], isActive: boolean): Promise<void> => {
      await bulkToggleActiveAsync({ ids, isActive });
    },
    [bulkToggleActiveAsync],
  );

  const bulkDelete = useCallback(
    async (ids: number[]): Promise<void> => {
      await bulkDeleteAsync(ids);
    },
    [bulkDeleteAsync],
  );

  const syncs = query.data ?? [];

  return {
    syncs,
    loading: query.isLoading,
    error: query.error ? getErrorMessage(query.error, "Failed to load syncs") : null,
    // The old hook held refreshing for the whole fast-poll window, not
    // just while a tick was in flight; keep that here too.
    refreshing: fastPoll !== null || (query.isFetching && query.data !== undefined),
    refetch,
    createSync,
    updateSync,
    deleteSync,
    triggerSyncNow,
    bulkSyncNow,
    bulkToggleActive,
    bulkDelete,
    lastUpdated: query.dataUpdatedAt ? new Date(query.dataUpdatedAt) : null,
  };
}
