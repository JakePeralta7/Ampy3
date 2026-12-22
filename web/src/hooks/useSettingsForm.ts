/**
 * Load/save/dirty-feedback plumbing shared by the settings screens, on
 * the shared app-settings query (see useAppSettings). The query is
 * one-shot here (no poll): values seed from each successful read, the
 * load error is the query error (clears on the next successful fetch,
 * persists during a refetch - the old reload behaved the same), and
 * save errors keep the old single-error-state semantics: cleared at
 * save start, set on failure. The success flash timer is owned and
 * cleared here, as before.
 *
 * The loaded values are also kept as a baseline so screens can expose an
 * explicit Reset/discard action and a disabled-when-clean reset button;
 * dirty comparison handles parsed numbers/booleans and arrays by value.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, fieldErrorsOf } from "../api/client";
import { QUERY_KEYS } from "../api/query-keys";
import type { AppSettings, SettingsUpdate } from "../api/settings";
import { getErrorMessage } from "../lib/utils";
import { useSettingsQuery, useUpdateSettings } from "./useAppSettings";

export type SettingsFormValue = string | number | boolean | Array<string | number>;

function cloneValue(value: SettingsFormValue): SettingsFormValue {
  return Array.isArray(value) ? [...value] : value;
}

function cloneRecord<K extends string>(
  record: Record<K, SettingsFormValue>,
): Record<K, SettingsFormValue> {
  const next = {} as Record<K, SettingsFormValue>;
  for (const key of Object.keys(record) as K[]) {
    next[key] = cloneValue(record[key]);
  }
  return next;
}

function valuesEqual(a: SettingsFormValue | undefined, b: SettingsFormValue | undefined): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, index) => Object.is(item, b[index]));
  }
  return false;
}

export interface UseSettingsFormOptions<K extends string> {
  pick: (settings: AppSettings) => Record<K, SettingsFormValue>;
  saveErrorMessage?: string;
}

export interface UseSettingsFormReturn<K extends string> {
  values: Record<K, SettingsFormValue> | null;
  settings: AppSettings | null;
  loading: boolean;
  saving: boolean;
  error: string | null;
  /** Field-keyed server validation messages from the last failed save. */
  fieldErrors: Partial<Record<K, string>> & Record<string, string>;
  /** True when current values differ from the loaded/saved baseline. */
  isDirty: boolean;
  /** Keys whose current value differs from the loaded/saved baseline. */
  dirtyFields: K[];
  /** Keys reported by the last save response as requiring a restart. */
  restartRequired: string[];
  success: boolean;
  setField: (key: K, value: SettingsFormValue) => void;
  /** Clear one server field error (and stale banner error) when editing. */
  clearFieldError: (key: string) => void;
  /** Discard unsaved edits back to the loaded/saved baseline. */
  reset: () => void;
  save: (build: (values: Record<K, SettingsFormValue>) => SettingsUpdate) => Promise<boolean>;
  setError: (message: string | null) => void;
  setSuccess: (value: boolean) => void;
  reload: () => Promise<void>;
}

export function useSettingsForm<K extends string>({
  pick,
  saveErrorMessage = "Failed to save settings",
}: UseSettingsFormOptions<K>): UseSettingsFormReturn<K> {
  const queryClient = useQueryClient();
  const [values, setValues] = useState<Record<K, SettingsFormValue> | null>(null);
  const [baseline, setBaseline] = useState<Record<K, SettingsFormValue> | null>(null);
  const [saving, setSaving] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [loadErrorSuppressed, setLoadErrorSuppressed] = useState(false);
  const [success, setSuccess] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [restartRequired, setRestartRequired] = useState<string[]>([]);

  const successTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pickRef = useRef(pick);
  pickRef.current = pick;

  const { data, error: queryError, isLoading, refetch } = useSettingsQuery({ poll: false });
  const updateSettings = useUpdateSettings();

  useEffect(() => {
    if (!data) return;
    const next = cloneRecord(pickRef.current(data));
    setValues(next);
    setBaseline(cloneRecord(next));
    setLoadErrorSuppressed(false);
  }, [data]);

  useEffect(() => {
    return () => {
      if (successTimer.current) clearTimeout(successTimer.current);
    };
  }, []);

  const reload = useCallback(async () => {
    await refetch();
  }, [refetch]);

  const flashSuccess = useCallback(() => {
    setSuccess(true);
    if (successTimer.current) clearTimeout(successTimer.current);
    successTimer.current = setTimeout(() => {
      setSuccess(false);
    }, 3000);
  }, []);

  const clearFieldError = useCallback((key: string) => {
    setFieldErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    // Editing after a failed save clears the stale top-level banner too;
    // any other field errors stay inline/summary until fixed or resubmitted.
    setActionError(null);
  }, []);

  const setField = useCallback(
    (key: K, value: SettingsFormValue) => {
      setValues((prev) => (prev ? { ...prev, [key]: value } : prev));
      clearFieldError(key);
    },
    [clearFieldError],
  );

  const reset = useCallback(() => {
    if (!baseline) return;
    setValues(cloneRecord(baseline));
    setFieldErrors({});
    setActionError(null);
    setSuccess(false);
  }, [baseline]);

  const dirtyFields = useMemo(() => {
    if (!values || !baseline) return [] as K[];
    return (Object.keys(values) as K[]).filter((key) => !valuesEqual(values[key], baseline[key]));
  }, [values, baseline]);

  const isDirty = dirtyFields.length > 0;

  const save = useCallback(
    async (build: (values: Record<K, SettingsFormValue>) => SettingsUpdate) => {
      if (!values) return false;
      setActionError(null);
      setFieldErrors({});
      setRestartRequired([]);
      setLoadErrorSuppressed(true);
      setSuccess(false);
      setSaving(true);
      try {
        const updated = await updateSettings.mutateAsync(build(values));
        queryClient.setQueryData(QUERY_KEYS.settings, updated);
        const next = cloneRecord(pickRef.current(updated));
        setValues(next);
        setBaseline(cloneRecord(next));
        setRestartRequired(Array.isArray(updated.restart_required) ? updated.restart_required : []);
        flashSuccess();
        return true;
      } catch (err) {
        if (err instanceof ApiError) {
          setFieldErrors(fieldErrorsOf(err));
        }
        setActionError(getErrorMessage(err, saveErrorMessage));
        return false;
      } finally {
        setSaving(false);
        // The mutation variables can carry a typed settings secret; drop the
        // settled mutation state so the plaintext is not retained in the
        // TanStack mutation cache (mcp-gateway EAB-125 L4 lesson).
        updateSettings.reset();
      }
    },
    [flashSuccess, queryClient, saveErrorMessage, updateSettings, values],
  );

  const setError = useCallback((message: string | null) => {
    if (message === null) {
      setActionError(null);
      setFieldErrors({});
      setLoadErrorSuppressed(true);
    } else {
      setActionError(message);
    }
  }, []);

  const loadError = queryError ? getErrorMessage(queryError) : null;

  return {
    values,
    settings: data ?? null,
    loading: isLoading,
    saving,
    error: actionError ?? (loadErrorSuppressed ? null : loadError),
    fieldErrors: fieldErrors as Partial<Record<K, string>> & Record<string, string>,
    isDirty,
    dirtyFields,
    restartRequired,
    success,
    setField,
    clearFieldError,
    reset,
    save,
    setError,
    setSuccess,
    reload,
  };
}
