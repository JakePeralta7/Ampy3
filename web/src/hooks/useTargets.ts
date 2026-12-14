import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { type AppSettings, settingsAPI, type TargetInfo } from "../api/settings";
import { getErrorMessage } from "../lib/utils";
import { usePolledResource } from "./usePolledResource";

export interface UseTargetsReturn {
  /** Target metadata projected from the factories (see GET /v1/targets/). */
  targets: TargetInfo[];
  values: Record<string, string>;
  original: Record<string, string>;
  loading: boolean;
  saving: boolean;
  configuredById: Record<string, boolean>;
  testingById: Record<string, boolean>;
  testResultById: Record<string, "pass" | "fail" | null>;
  setField: (key: string, val: string) => void;
  testConnection: (targetId: string) => Promise<void>;
  save: (targetId: string) => Promise<void>;
  lastUpdated: Date | null;
  /** Load failure for the settings poll; the page surfaces it inline. */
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
  const [targets, setTargets] = useState<TargetInfo[]>([]);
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
    // Only replace the form when it has no unsaved edits.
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

  // Load the target metadata projection once; re-apply the last settings
  // snapshot when it arrives so the form populates whichever loads second.
  useEffect(() => {
    let cancelled = false;
    settingsAPI
      .listTargets()
      .then((list) => {
        if (cancelled) return;
        targetsRef.current = list;
        setTargets(list);
        if (lastSettingsRef.current) applySettings(lastSettingsRef.current);
      })
      .catch(() => {
        // Sections simply do not render; the settings poll error (if any)
        // is surfaced by the page banner.
      });
    return () => {
      cancelled = true;
    };
  }, [applySettings]);

  const { loading, lastUpdated, error, refresh } = usePolledResource(
    () => settingsAPI.getSettings(),
    {
      errorMessage: "Failed to load settings",
      onLoad: applySettings,
      // The Targets page renders an inline banner + retry for this error;
      // it must not also toast (single owner per failure).
      notifyOnError: false,
    },
  );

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

  const save = useCallback(async (targetId: string) => {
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
      const result = await settingsAPI.updateSettings(payload);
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
  }, []);

  return {
    targets,
    values,
    original,
    loading,
    saving,
    configuredById,
    testingById,
    testResultById,
    setField,
    testConnection,
    save,
    lastUpdated,
    error,
    refresh,
  };
}

export function useConfiguredTargets() {
  const [targets, setTargets] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    settingsAPI
      .getConfiguredTargets()
      .then(setTargets)
      .catch(() => setTargets([]))
      .finally(() => setLoading(false));
  }, []);

  return { targets, loading };
}
