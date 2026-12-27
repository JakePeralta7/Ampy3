/**
 * Shared draft/baseline and save plumbing for the polled settings screens
 * (Sources and Targets) on the shared app-settings query (see useAppSettings).
 *
 * The query polls on the shared 30s cadence with a dirty guard: each poll
 * snapshot advances the baseline, and only replaces the editable draft when
 * the screen's `isDirty` predicate says there are no unsaved edits. Load
 * failures surface via the returned error (the page inline banner owns them,
 * no toast), clearing on the next successful poll or manual refresh. Saves go
 * through the shared update mutation; callers build the diff payload and
 * patch the draft from the saved response, while this hook owns the saving
 * flag, success/error toast mapping and settled-mutation cleanup.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import type { AppSettings, SettingsUpdate } from "../api/settings";
import { getErrorMessage } from "../lib/utils";
import { useSettingsQuery, useUpdateSettings } from "./useAppSettings";

export type SettingsDraftValues = Record<string, string>;

export interface PolledSettingsDraftOptions<M> {
  /** Metadata that shapes the draft (for Targets, the target definitions). */
  metadata?: M;
  /** Builds the baseline snapshot from a settings response and metadata. */
  snapshot: (settings: AppSettings, metadata: M | undefined) => SettingsDraftValues;
  /** True when the draft has unsaved edits that a poll must preserve. */
  isDirty: (
    current: SettingsDraftValues,
    previous: SettingsDraftValues,
    metadata: M | undefined,
  ) => boolean;
  /** Derives extra per-screen state (authSet, configuredById) from a snapshot. */
  onApplied?: (settings: AppSettings, metadata: M | undefined) => void;
  /** Page inline-banner fallback for a failed settings read. */
  loadErrorMessage: string;
}

export interface PolledSettingsDraft<M> {
  values: SettingsDraftValues;
  original: SettingsDraftValues;
  loading: boolean;
  error: string | null;
  lastUpdated: Date | null;
  refresh: () => Promise<unknown>;
  metadata: M | undefined;
  setFieldValue: (key: string, value: string) => void;
  /** Drop the whole draft back to the current baseline. */
  resetDraft: () => void;
  /** Drop only the given fields back to the current baseline. */
  resetFields: (keys: readonly string[]) => void;
  /** Replace both draft and baseline (after a save result). */
  applyDraft: (values: SettingsDraftValues, original: SettingsDraftValues) => void;
  getValues: () => SettingsDraftValues;
  getOriginal: () => SettingsDraftValues;
}

export function usePolledSettingsDraft<M>(
  options: PolledSettingsDraftOptions<M>,
): PolledSettingsDraft<M> {
  const { metadata, loadErrorMessage } = options;
  const [values, setValues] = useState<SettingsDraftValues>({});
  const [original, setOriginal] = useState<SettingsDraftValues>({});

  const valuesRef = useRef(values);
  const originalRef = useRef(original);
  const lastSettingsRef = useRef<AppSettings | null>(null);
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const metadataRef = useRef<M | undefined>(metadata);
  metadataRef.current = metadata;

  const applySettings = useCallback((data: AppSettings) => {
    lastSettingsRef.current = data;
    const { snapshot, isDirty, onApplied } = optionsRef.current;
    const currentMetadata = metadataRef.current;
    const flat = snapshot(data, currentMetadata);
    const current = valuesRef.current;
    const previous = originalRef.current;
    const dirty = isDirty(current, previous, currentMetadata);
    setOriginal(flat);
    originalRef.current = flat;
    if (!dirty) {
      setValues(flat);
      valuesRef.current = flat;
    }
    onApplied?.(data, currentMetadata);
  }, []);

  const {
    data,
    error: queryError,
    isLoading,
    dataUpdatedAt,
    refetch,
  } = useSettingsQuery({ poll: true });

  // Re-apply the last settings snapshot when metadata arrives or changes so
  // the form populates whichever read (settings or metadata) lands second.
  useEffect(() => {
    if (metadata !== undefined && lastSettingsRef.current) {
      applySettings(lastSettingsRef.current);
    }
  }, [metadata, applySettings]);

  useEffect(() => {
    if (data) applySettings(data);
  }, [data, applySettings]);

  const refresh = useCallback(async (): Promise<unknown> => {
    return refetch();
  }, [refetch]);

  const setFieldValue = useCallback((key: string, value: string) => {
    setValues((prev) => {
      const next = { ...prev, [key]: value };
      valuesRef.current = next;
      return next;
    });
  }, []);

  const resetDraft = useCallback(() => {
    const previous = originalRef.current;
    valuesRef.current = previous;
    setValues(previous);
  }, []);

  const resetFields = useCallback((keys: readonly string[]) => {
    const previous = originalRef.current;
    setValues((prev) => {
      const next = { ...prev };
      for (const key of keys) {
        next[key] = previous[key] ?? "";
      }
      valuesRef.current = next;
      return next;
    });
  }, []);

  const applyDraft = useCallback(
    (nextValues: SettingsDraftValues, nextOriginal: SettingsDraftValues) => {
      valuesRef.current = nextValues;
      originalRef.current = nextOriginal;
      setValues(nextValues);
      setOriginal(nextOriginal);
    },
    [],
  );

  const getValues = useCallback(() => valuesRef.current, []);
  const getOriginal = useCallback(() => originalRef.current, []);

  return {
    values,
    original,
    loading: isLoading,
    error: queryError ? getErrorMessage(queryError, loadErrorMessage) : null,
    lastUpdated: dataUpdatedAt ? new Date(dataUpdatedAt) : null,
    refresh,
    metadata,
    setFieldValue,
    resetDraft,
    resetFields,
    applyDraft,
    getValues,
    getOriginal,
  };
}

export interface SettingsSaveMessages {
  successMessage: string;
  errorMessage: string;
}

export interface UseSettingsSaveReturn {
  saving: boolean;
  persist: (
    payload: SettingsUpdate,
    messages: SettingsSaveMessages,
    onSaved?: (saved: AppSettings) => void,
  ) => Promise<boolean>;
}

export function useSettingsSave(): UseSettingsSaveReturn {
  const updateSettings = useUpdateSettings();
  const [saving, setSaving] = useState(false);

  const persist = useCallback(
    async (
      payload: SettingsUpdate,
      { successMessage, errorMessage }: SettingsSaveMessages,
      onSaved?: (saved: AppSettings) => void,
    ): Promise<boolean> => {
      setSaving(true);
      try {
        const saved = await updateSettings.mutateAsync(payload);
        onSaved?.(saved);
        toast.success(successMessage);
        return true;
      } catch (err) {
        toast.error(getErrorMessage(err, errorMessage));
        return false;
      } finally {
        setSaving(false);
        // The mutation variables can carry a typed settings secret; drop the
        // settled mutation state so the plaintext is not retained in the
        // TanStack mutation cache (mcp-gateway EAB-125 L4 lesson).
        updateSettings.reset();
      }
    },
    [updateSettings],
  );

  return { saving, persist };
}
