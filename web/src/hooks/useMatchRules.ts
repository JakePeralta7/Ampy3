import { useCallback, useState } from "react";
import { toast } from "sonner";
import { type MatchRule, matchRulesAPI } from "../api/rules";
import { getErrorMessage } from "../lib/utils";
import { usePolledResource } from "./usePolledResource";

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
  /** Load failure for the rules poll; the page surfaces it inline. */
  error: string | null;
}

export function useMatchRules(): UseMatchRulesReturn {
  // Overrides keep optimistic updates (create/clone/delete) on screen until
  // the next poll returns the authoritative list.
  const [overrides, setOverrides] = useState<MatchRule[] | null>(null);

  const {
    data,
    lastUpdated,
    error,
    refresh: fetchRules,
  } = usePolledResource<MatchRule[]>(() => matchRulesAPI.list(), {
    errorMessage: "Failed to load rules",
    onLoad: () => setOverrides(null),
    // The Match Rules page renders an inline banner + retry for this error.
    notifyOnError: false,
  });

  const rules = overrides ?? data ?? [];
  const loading = data === null;
  const setRules = useCallback(
    (next: MatchRule[] | ((prev: MatchRule[]) => MatchRule[])) => {
      setOverrides((prev) => {
        const base = prev ?? data ?? [];
        return typeof next === "function" ? next(base) : next;
      });
    },
    [data],
  );

  const createRule = useCallback(
    async (name: string, yaml_content: string) => {
      try {
        const rule = await matchRulesAPI.create({ name, yaml_content });
        setRules((prev) => [...prev, rule]);
        toast.success(`Rule "${name}" created`);
        return rule;
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to create rule");
        toast.error(msg);
        return null;
      }
    },
    [setRules],
  );

  const cloneRule = useCallback(
    async (id: number, name?: string) => {
      try {
        const rule = await matchRulesAPI.clone(id, name ? { name } : undefined);
        setRules((prev) => [...prev, rule]);
        toast.success(`Rule cloned as "${rule.name}"`);
        return rule;
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to clone rule");
        toast.error(msg);
        return null;
      }
    },
    [setRules],
  );

  const updateRule = useCallback(
    async (id: number, data: { name?: string; is_active?: boolean; yaml_content?: string }) => {
      try {
        const rule = await matchRulesAPI.update(id, data);
        setRules((prev) => prev.map((r) => (r.id === id ? rule : r)));
        return rule;
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to update rule");
        toast.error(msg);
        return null;
      }
    },
    [setRules],
  );

  const deleteRule = useCallback(
    async (id: number) => {
      try {
        await matchRulesAPI.delete(id);
        setRules((prev) => prev.filter((r) => r.id !== id));
        toast.success("Rule deleted");
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to delete rule");
        toast.error(msg);
      }
    },
    [setRules],
  );

  const reorderRules = useCallback(
    async (order: { id: number }[]) => {
      try {
        const updated = await matchRulesAPI.reorder(order);
        setRules(updated);
        toast.success("Rules reordered");
      } catch (e: unknown) {
        const msg = getErrorMessage(e, "Failed to reorder rules");
        toast.error(msg);
        await fetchRules();
      }
    },
    [fetchRules, setRules],
  );

  return {
    rules,
    loading,
    fetchRules,
    createRule,
    cloneRule,
    updateRule,
    deleteRule,
    reorderRules,
    lastUpdated,
    error,
  };
}
