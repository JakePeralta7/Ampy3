/**
 * Load/save/dirty-feedback plumbing shared by the settings screens, on
 * the shared app-settings query (see useAppSettings). The query is
 * one-shot here (no poll): values seed from each successful read, the
 * load error is the query error (clears on the next successful fetch,
 * persists during a refetch - the old reload behaved the same), and
 * save errors keep the old single-error-state semantics: cleared at
 * save start, set on failure. The success flash timer is owned and
 * cleared here, as before.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";
import { QUERY_KEYS } from "../api/query-keys";
import type { AppSettings, SettingsUpdate } from "../api/settings";
import { getErrorMessage } from "../lib/utils";
import { useSettingsQuery, useUpdateSettings } from "./useAppSettings";

export type SettingsFormValue = string | number | boolean;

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
  /** Keys reported by the last save response as requiring a restart. */
  restartRequired: string[];
  success: boolean;
  setField: (key: K, value: SettingsFormValue) => void;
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
    setValues(pickRef.current(data));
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

  const setField = useCallback((key: K, value: SettingsFormValue) => {
    setValues((prev) => (prev ? { ...prev, [key]: value } : prev));
    setFieldErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }, []);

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
        setValues(pickRef.current(updated));
        setRestartRequired(Array.isArray(updated.restart_required) ? updated.restart_required : []);
        flashSuccess();
        return true;
      } catch (err) {
        if (err instanceof ApiError) {
          setFieldErrors(err.fieldErrors);
        }
        setActionError(getErrorMessage(err, saveErrorMessage));
        return false;
      } finally {
        setSaving(false);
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
    restartRequired,
    success,
    setField,
    save,
    setError,
    setSuccess,
    reload,
  };
}
