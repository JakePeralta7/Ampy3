/**
 * Targets settings on the shared app-settings query (see useAppSettings) via
 * the shared polled draft primitives. The settings read polls on the 30s
 * cadence with the dirty-guard semantics preserved (a poll result only
 * replaces the form when nothing is edited); the target metadata list
 * (GET /v1/targets/) is its own query, and the last settings snapshot is
 * re-applied when the list arrives second, so the form populates whichever
 * loads last. Load failures surface via the returned error (page banner owns
 * them - no toast), clearing on the next successful poll/refresh. Saves go
 * through the shared update mutation; the post-success local patch is kept.
 * testConnection stays a direct one-shot action.
 */

import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { QUERY_KEYS } from "../api/query-keys";
import {
  type AppSettings,
  type SettingsUpdate,
  settingsAPI,
  type TargetInfo,
} from "../api/settings";
import { usePolledSettingsDraft, useSettingsSave } from "./usePolledSettingsDraft";
import { useSettingsTestActions } from "./useSettingsTestActions";

export interface UseTargetsReturn {
  targets: TargetInfo[];
  values: Record<string, string>;
  original: Record<string, string>;
  loading: boolean;
  saving: boolean;
  configuredById: Record<string, boolean>;
  testingById: Record<string, boolean>;
  testResultById: Record<string, "pass" | "fail" | null>;
  setField: (key: string, val: string) => void;
  /** Drop one target card's draft (including a typed secret) back to the baseline. */
  discard: (targetId: string) => void;
  testConnection: (targetId: string) => Promise<void>;
  save: (targetId: string) => Promise<void>;
  lastUpdated: Date | null;
  error: string | null;
  refresh: () => Promise<unknown>;
}

function isConfigured(target: TargetInfo, data: AppSettings): boolean {
  const record = data as unknown as Record<string, unknown>;
  if (target.sensitive_keys.length > 0) {
    return target.sensitive_keys.every((key) => Boolean(record[`${key}_set`]));
  }
  return target.required_keys.every((key) => Boolean(String(record[key] ?? "")));
}

export function useTargets(): UseTargetsReturn {
  const [configuredById, setConfiguredById] = useState<Record<string, boolean>>({});
  const targetsRef = useRef<TargetInfo[]>([]);

  const targetsQuery = useQuery({
    queryKey: QUERY_KEYS.targets,
    queryFn: ({ signal }) => settingsAPI.listTargets(signal),
  });

  useEffect(() => {
    if (!targetsQuery.data) return;
    targetsRef.current = targetsQuery.data;
  }, [targetsQuery.data]);

  const {
    values,
    original,
    loading,
    error,
    lastUpdated,
    refresh,
    setFieldValue,
    resetFields,
    applyDraft,
    getValues,
    getOriginal,
  } = usePolledSettingsDraft<TargetInfo[]>({
    metadata: targetsQuery.data,
    snapshot: (data, targets) => {
      const flat: Record<string, string> = {};
      const record = data as unknown as Record<string, unknown>;
      for (const target of targets ?? []) {
        for (const field of target.config_fields) {
          flat[field.key] = field.sensitive ? "" : String(record[field.key] ?? "");
        }
      }
      return flat;
    },
    isDirty: (current, previous, targets) =>
      (targets ?? []).some((target) =>
        target.config_fields.some((field) =>
          field.sensitive
            ? Boolean(current[field.key])
            : current[field.key] !== previous[field.key],
        ),
      ),
    onApplied: (data, targets) => {
      const configured: Record<string, boolean> = {};
      for (const target of targets ?? []) {
        configured[target.id] = isConfigured(target, data);
      }
      setConfiguredById(configured);
    },
    loadErrorMessage: "Failed to load settings",
  });

  const { testingById, testResultById, runTest, clearTestResult } = useSettingsTestActions({
    run: (targetId) => {
      const target = targetsRef.current.find((t) => t.id === targetId);
      const config: Record<string, string> = {};
      const current = getValues();
      for (const field of target?.config_fields ?? []) {
        config[field.key] = current[field.key] ?? "";
      }
      return settingsAPI.testTarget(targetId, config);
    },
  });
  const { saving, persist } = useSettingsSave();

  const targetForKey = useCallback((key: string) => {
    return targetsRef.current.find((target) =>
      target.config_fields.some((field) => field.key === key),
    );
  }, []);

  const setField = useCallback(
    (key: string, val: string) => {
      setFieldValue(key, val);
      const owner = targetForKey(key);
      if (owner) {
        clearTestResult(owner.id);
      }
    },
    [clearTestResult, setFieldValue, targetForKey],
  );

  const discard = useCallback(
    (targetId: string) => {
      const target = targetsRef.current.find((t) => t.id === targetId);
      if (!target) return;
      resetFields(target.config_fields.map((field) => field.key));
      clearTestResult(targetId);
    },
    [clearTestResult, resetFields],
  );

  const testConnection = useCallback(
    async (targetId: string) => {
      await runTest(targetId);
    },
    [runTest],
  );

  const save = useCallback(
    async (targetId: string) => {
      const target = targetsRef.current.find((t) => t.id === targetId);
      const payload: SettingsUpdate = {};
      const current = getValues();
      const originalValues = getOriginal();
      for (const field of target?.config_fields ?? []) {
        if (field.sensitive) {
          if (current[field.key]) payload[field.key] = current[field.key];
        } else if (current[field.key] !== originalValues[field.key]) {
          payload[field.key] = current[field.key];
        }
      }
      await persist(
        payload,
        { successMessage: `${targetId} settings saved`, errorMessage: "Failed to save settings" },
        (result) => {
          const nextValues = { ...getValues() };
          const nextOriginal = { ...getOriginal() };
          const record = result as unknown as Record<string, unknown>;
          for (const field of target?.config_fields ?? []) {
            const applied = field.sensitive ? "" : String(record[field.key] ?? "");
            nextValues[field.key] = applied;
            nextOriginal[field.key] = applied;
          }
          applyDraft(nextValues, nextOriginal);
          if (target) {
            setConfiguredById((prev) => ({ ...prev, [target.id]: isConfigured(target, result) }));
          }
          clearTestResult(targetId);
        },
      );
    },
    [applyDraft, clearTestResult, getOriginal, getValues, persist],
  );

  return {
    targets: targetsQuery.data ?? [],
    values,
    original,
    loading,
    saving,
    configuredById,
    testingById,
    testResultById,
    setField,
    discard,
    testConnection,
    save,
    lastUpdated,
    error,
    refresh,
  };
}

export function useConfiguredTargets() {
  const { data, isLoading } = useQuery({
    queryKey: QUERY_KEYS.configuredTargets,
    queryFn: ({ signal }) => settingsAPI.getConfiguredTargets(signal),
  });

  return { targets: data ?? [], loading: isLoading };
}
