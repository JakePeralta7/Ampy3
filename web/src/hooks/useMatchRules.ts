/**
 * Match-rules list + mutations on TanStack Query (see ../api/query-client).
 *
 * The list query polls on the shared 30s cadence and the post-success
 * local overrides are gone: every mutation invalidates the match-rules
 * prefix on success and the refetch becomes the display - the same
 * end state the old overrides converged to on the next poll, without the
 * second source of truth. The detail query (useMatchRule) keys under the
 * same prefix so list mutations refresh an open editor and editor saves
 * refresh the list.
 *
 * The page-facing interface and toast ownership are unchanged: wrappers
 * below own the toasts and return null on failure where the old hook did,
 * fetched values still come from the query on retry, and a load error
 * clears on the next successful fetch (it persists during a refetch,
 * exactly as the old usePolledResource loader behaved).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { toast } from "sonner";
import { QUERY_KEYS } from "../api/query-keys";
import { type MatchRule, matchRulesAPI } from "../api/rules";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

export interface UseMatchRulesReturn {
  rules: MatchRule[];
  loading: boolean;
  fetchRules: () => Promise<MatchRule[] | null>;
  createRule: (name: string, yaml_content: string) => Promise<MatchRule | null>;
  cloneRule: (id: number, name?: string) => Promise<MatchRule | null>;
  updateRule: (
    id: number,
    data: { name?: string; is_active?: boolean; yaml_content?: string },
  ) => Promise<MatchRule | null>;
  deleteRule: (id: number) => Promise<void>;
  reorderRules: (order: { id: number }[]) => Promise<void>;
  lastUpdated: Date | null;
  error: string | null;
}

function useInvalidateMatchRules() {
  const queryClient = useQueryClient();
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.matchRules });
  }, [queryClient]);
}

export function useMatchRule(id: number | null) {
  return useQuery({
    queryKey: QUERY_KEYS.matchRule(id ?? 0),
    queryFn: ({ signal }) => matchRulesAPI.get(id as number, signal),
    enabled: id !== null && id > 0,
    refetchInterval: POLLING_CONFIG.DEFAULT_INTERVAL,
  });
}

export function useCreateMatchRule() {
  const invalidate = useInvalidateMatchRules();
  return useMutation({
    mutationFn: (input: { name: string; yaml_content: string }) => matchRulesAPI.create(input),
    onSuccess: invalidate,
  });
}

export function useCloneMatchRule() {
  const invalidate = useInvalidateMatchRules();
  return useMutation({
    mutationFn: ({ id, name }: { id: number; name?: string }) =>
      matchRulesAPI.clone(id, name ? { name } : undefined),
    onSuccess: invalidate,
  });
}

export function useUpdateMatchRule() {
  const invalidate = useInvalidateMatchRules();
  return useMutation({
    mutationFn: ({
      id,
      data,
    }: {
      id: number;
      data: { name?: string; is_active?: boolean; yaml_content?: string };
    }) => matchRulesAPI.update(id, data),
    onSuccess: invalidate,
  });
}

export function useDeleteMatchRule() {
  const invalidate = useInvalidateMatchRules();
  return useMutation({
    mutationFn: (id: number) => matchRulesAPI.delete(id),
    onSuccess: invalidate,
  });
}

export function useReorderMatchRules() {
  const invalidate = useInvalidateMatchRules();
  return useMutation({
    mutationFn: (order: { id: number }[]) => matchRulesAPI.reorder(order),
    onSuccess: invalidate,
  });
}

export function useMatchRules(): UseMatchRulesReturn {
  const { data, error, dataUpdatedAt, refetch } = useQuery({
    queryKey: QUERY_KEYS.matchRules,
    queryFn: ({ signal }) => matchRulesAPI.list(signal),
    refetchInterval: POLLING_CONFIG.DEFAULT_INTERVAL,
  });

  const createMutation = useCreateMatchRule();
  const cloneMutation = useCloneMatchRule();
  const updateMutation = useUpdateMatchRule();
  const deleteMutation = useDeleteMatchRule();
  const reorderMutation = useReorderMatchRules();

  const fetchRules = useCallback(async (): Promise<MatchRule[] | null> => {
    const result = await refetch();
    return result.error ? null : (result.data ?? null);
  }, [refetch]);

  const createRule = useCallback(
    async (name: string, yaml_content: string) => {
      try {
        const rule = await createMutation.mutateAsync({ name, yaml_content });
        toast.success(`Rule "${name}" created`);
        return rule;
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to create rule");
        toast.error(msg);
        return null;
      }
    },
    [createMutation],
  );

  const cloneRule = useCallback(
    async (id: number, name?: string) => {
      try {
        const rule = await cloneMutation.mutateAsync({ id, name });
        toast.success(`Rule cloned as "${rule.name}"`);
        return rule;
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to clone rule");
        toast.error(msg);
        return null;
      }
    },
    [cloneMutation],
  );

  const updateRule = useCallback(
    async (id: number, data: { name?: string; is_active?: boolean; yaml_content?: string }) => {
      try {
        const rule = await updateMutation.mutateAsync({ id, data });
        return rule;
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to update rule");
        toast.error(msg);
        return null;
      }
    },
    [updateMutation],
  );

  const deleteRule = useCallback(
    async (id: number) => {
      try {
        await deleteMutation.mutateAsync(id);
        toast.success("Rule deleted");
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to delete rule");
        toast.error(msg);
      }
    },
    [deleteMutation],
  );

  const reorderRules = useCallback(
    async (order: { id: number }[]) => {
      try {
        await reorderMutation.mutateAsync(order);
        toast.success("Rules reordered");
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to reorder rules");
        toast.error(msg);
        await fetchRules();
      }
    },
    [fetchRules, reorderMutation],
  );

  return {
    rules: data ?? [],
    // Old usePolledResource semantics: loading until the first load
    // settles either way - a failure surfaces the banner with an empty
    // (not skeleton) list behind it.
    loading: data === undefined && !error,
    fetchRules,
    createRule,
    cloneRule,
    updateRule,
    deleteRule,
    reorderRules,
    lastUpdated: dataUpdatedAt ? new Date(dataUpdatedAt) : null,
    error: error ? getErrorMessage(error, "Failed to load rules") : null,
  };
}
