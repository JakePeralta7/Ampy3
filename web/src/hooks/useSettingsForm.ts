import { useCallback, useEffect, useRef, useState } from "react";
import { type AppSettings, type SettingsUpdate, settingsAPI } from "../api/settings";
import { getErrorMessage } from "../lib/utils";

export type SettingsFormValue = string | number | boolean;

export interface UseSettingsFormOptions<K extends string> {
  /** Pick the editable fields out of the settings payload. */
  pick: (settings: AppSettings) => Record<K, SettingsFormValue>;
  /** Error text used when saving fails and the API gave no detail. */
  saveErrorMessage?: string;
}

export interface UseSettingsFormReturn<K extends string> {
  values: Record<K, SettingsFormValue> | null;
  settings: AppSettings | null;
  loading: boolean;
  saving: boolean;
  error: string | null;
  success: boolean;
  setField: (key: K, value: SettingsFormValue) => void;
  save: (build: (values: Record<K, SettingsFormValue>) => SettingsUpdate) => Promise<boolean>;
  setError: (message: string | null) => void;
  setSuccess: (value: boolean) => void;
  reload: () => Promise<void>;
}

/**
 * Load/save/dirty-feedback plumbing shared by the settings screens.
 *
 * The screens had three near-identical copies of this state machine, each with
 * its own `setTimeout(() => setSuccess(false), 3000)` that could fire after the
 * component unmounted. The timer is owned and cleared here.
 */
export function useSettingsForm<K extends string>({
  pick,
  saveErrorMessage = "Failed to save settings",
}: UseSettingsFormOptions<K>): UseSettingsFormReturn<K> {
  const [values, setValues] = useState<Record<K, SettingsFormValue> | null>(null);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const successTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  const pickRef = useRef(pick);
  pickRef.current = pick;

  const apply = useCallback((data: AppSettings) => {
    setSettings(data);
    setValues(pickRef.current(data));
  }, []);

  const reload = useCallback(async () => {
    try {
      const data = await settingsAPI.getSettings();
      if (!mountedRef.current) return;
      apply(data);
      setError(null);
    } catch (err) {
      if (!mountedRef.current) return;
      setError(getErrorMessage(err));
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, [apply]);

  useEffect(() => {
    mountedRef.current = true;
    void reload();
    return () => {
      mountedRef.current = false;
      if (successTimer.current) clearTimeout(successTimer.current);
    };
  }, [reload]);

  const flashSuccess = useCallback(() => {
    setSuccess(true);
    if (successTimer.current) clearTimeout(successTimer.current);
    successTimer.current = setTimeout(() => {
      if (mountedRef.current) setSuccess(false);
    }, 3000);
  }, []);

  const setField = useCallback((key: K, value: SettingsFormValue) => {
    setValues((prev) => (prev ? { ...prev, [key]: value } : prev));
  }, []);

  const save = useCallback(
    async (build: (values: Record<K, SettingsFormValue>) => SettingsUpdate) => {
      if (!values) return false;
      setError(null);
      setSuccess(false);
      setSaving(true);
      try {
        const updated = await settingsAPI.updateSettings(build(values));
        if (mountedRef.current) {
          apply(updated);
          flashSuccess();
        }
        return true;
      } catch (err) {
        if (mountedRef.current) setError(getErrorMessage(err, saveErrorMessage));
        return false;
      } finally {
        if (mountedRef.current) setSaving(false);
      }
    },
    [apply, flashSuccess, saveErrorMessage, values],
  );

  return {
    values,
    settings,
    loading,
    saving,
    error,
    success,
    setField,
    save,
    setError,
    setSuccess,
    reload,
  };
}
