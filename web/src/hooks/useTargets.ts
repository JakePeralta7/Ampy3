/**
 * Targets settings on the shared app-settings query (see useAppSettings).
 *
 * The settings read polls on the 30s cadence with the same dirty guard as
 * before (a poll result only replaces the form when nothing is edited);
 * the target metadata list (GET /v1/targets/) is its own query, and the
 * last settings snapshot is re-applied when the list arrives second, so
 * the form populates whichever loads last. Load failures surface via the
 * returned error (page banner owns them - no toast), clearing on the
 * next successful poll/refresh. Saves go through the shared update
 * mutation; the post-success local patch is kept. testConnection stays a
 * direct one-shot action.
 */

import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { QUERY_KEYS } from "../api/query-keys";
import { type AppSettings, settingsAPI, type TargetInfo } from "../api/settings";
import { getErrorMessage } from "../lib/utils";
import { useSettingsQuery, useUpdateSettings } from "./useAppSettings";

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
  const [values, setValues] = useState<Record<string, string>>({});
  const [original, setOriginal] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [configuredById, setConfiguredById] = useState<Record<string, boolean>>({});
  const [testingById, setTestingById] = useState<Record<string, boolean>>({});
  const [testResultById, setTestResultById] = useState<Record<string, "pass" | "fail" | null>>({});

  const valuesRef = useRef(values);
  const originalRef = useRef(original);
  const targetsRef = useRef<TargetInfo[]>([]);
  const lastSettingsRef = useRef<AppSettings | null>(null);

  const applySettings = useCallback((data: AppSettings) => {
    lastSettingsRef.current = data;
    const flat: Record<string, string> = {};
    const configured: Record<string, boolean> = {};
    for (const target of targetsRef.current) {
      configured[target.id] = isConfigured(target, data);
      for (const field of target.config_fields) {
        flat[field.key] = field.sensitive
          ? ""
          : String((data as unknown as Record<string, unknown>)[field.key] ?? "");
      }
    }
    const current = valuesRef.current;
    const previous = originalRef.current;
    const dirty = targetsRef.current.some((target) =>
      target.config_fields.some((field) =>
        field.sensitive ? Boolean(current[field.key]) : current[field.key] !== previous[field.key],
      ),
    );
    setOriginal(flat);
    originalRef.current = flat;
    setConfiguredById(configured);
    if (!dirty) {
      setValues(flat);
      valuesRef.current = flat;
    }
  }, []);

  const targetsQuery = useQuery({
    queryKey: QUERY_KEYS.targets,
    queryFn: ({ signal }) => settingsAPI.listTargets(signal),
  });

  // Keep the ref current and re-apply the last settings snapshot so the
  // form populates whichever of the two reads lands second. Declared
  // before the settings effect so a same-commit pair applies in order.
  useEffect(() => {
    if (!targetsQuery.data) return;
    targetsRef.current = targetsQuery.data;
    if (lastSettingsRef.current) applySettings(lastSettingsRef.current);
  }, [targetsQuery.data, applySettings]);

  const {
    data,
    error: queryError,
    isLoading,
    dataUpdatedAt,
    refetch,
  } = useSettingsQuery({ poll: true });

  useEffect(() => {
    if (data) applySettings(data);
  }, [data, applySettings]);

  const refresh = useCallback(async (): Promise<unknown> => {
    return refetch();
  }, [refetch]);

  const updateSettings = useUpdateSettings();

  const targetForKey = useCallback((key: string) => {
    return targetsRef.current.find((target) =>
      target.config_fields.some((field) => field.key === key),
    );
  }, []);

  const setField = useCallback(
    (key: string, val: string) => {
      setValues((prev) => {
        const next = { ...prev, [key]: val };
        valuesRef.current = next;
        return next;
      });
      const owner = targetForKey(key);
      if (owner) {
        setTestResultById((prev) => ({ ...prev, [owner.id]: null }));
      }
    },
    [targetForKey],
  );

  const discard = useCallback((targetId: string) => {
    const target = targetsRef.current.find((t) => t.id === targetId);
    if (!target) return;
    const previous = originalRef.current;
    setValues((prev) => {
      const next = { ...prev };
      for (const field of target.config_fields) {
        next[field.key] = previous[field.key] ?? "";
      }
      valuesRef.current = next;
      return next;
    });
    setTestResultById((prev) => ({ ...prev, [targetId]: null }));
  }, []);

  const testConnection = useCallback(async (targetId: string) => {
    setTestingById((prev) => ({ ...prev, [targetId]: true }));
    setTestResultById((prev) => ({ ...prev, [targetId]: null }));
    try {
      const target = targetsRef.current.find((t) => t.id === targetId);
      const config: Record<string, string> = {};
      for (const field of target?.config_fields ?? []) {
        config[field.key] = valuesRef.current[field.key] ?? "";
      }
      const result = await settingsAPI.testTarget(targetId, config);
      setTestResultById((prev) => ({ ...prev, [targetId]: result.ok ? "pass" : "fail" }));
      if (!result.ok) toast.error(result.error ?? "Connection failed");
    } catch (err) {
      setTestResultById((prev) => ({ ...prev, [targetId]: "fail" }));
      toast.error(getErrorMessage(err, "Test failed"));
    } finally {
      setTestingById((prev) => ({ ...prev, [targetId]: false }));
    }
  }, []);

  const save = useCallback(
    async (targetId: string) => {
      setSaving(true);
      try {
        const target = targetsRef.current.find((t) => t.id === targetId);
        const payload: Record<string, unknown> = {};
        const current = valuesRef.current;
        const originalValues = originalRef.current;
        for (const field of target?.config_fields ?? []) {
          if (field.sensitive) {
            if (current[field.key]) payload[field.key] = current[field.key];
          } else if (current[field.key] !== originalValues[field.key]) {
            payload[field.key] = current[field.key];
          }
        }
        const result = await updateSettings.mutateAsync(payload);
        const nextValues = { ...valuesRef.current };
        const nextOriginal = { ...originalRef.current };
        const record = result as unknown as Record<string, unknown>;
        for (const field of target?.config_fields ?? []) {
          const applied = field.sensitive ? "" : String(record[field.key] ?? "");
          nextValues[field.key] = applied;
          nextOriginal[field.key] = applied;
        }
        valuesRef.current = nextValues;
        originalRef.current = nextOriginal;
        setValues(nextValues);
        setOriginal(nextOriginal);
        if (target) {
          setConfiguredById((prev) => ({ ...prev, [target.id]: isConfigured(target, result) }));
        }
        setTestResultById((prev) => ({ ...prev, [targetId]: null }));
        toast.success(`${targetId} settings saved`);
      } catch (err) {
        toast.error(getErrorMessage(err, "Failed to save settings"));
      } finally {
        setSaving(false);
      }
    },
    [updateSettings],
  );

  return {
    targets: targetsQuery.data ?? [],
    values,
    original,
    loading: isLoading,
    saving,
    configuredById,
    testingById,
    testResultById,
    setField,
    discard,
    testConnection,
    save,
    lastUpdated: dataUpdatedAt ? new Date(dataUpdatedAt) : null,
    error: queryError ? getErrorMessage(queryError, "Failed to load settings") : null,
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
