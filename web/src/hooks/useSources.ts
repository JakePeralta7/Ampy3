/**
 * Sources settings on the shared app-settings query (see useAppSettings).
 *
 * The 30s poll and the dirty guard are preserved: a poll result only
 * replaces the form when the user has no unsaved edits (no auth text
 * typed and the timeout unchanged since the last applied snapshot).
 * Load failures surface via the returned error (the page inline banner
 * owns them - no toast), clearing on the next successful poll or manual
 * refresh, as the old usePolledResource loader behaved. Saves go through
 * the shared update mutation (which invalidates the settings key); the
 * post-success local patch from the result is kept, so the form timing
 * is unchanged. testAuth stays a direct one-shot action.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { type AppSettings, settingsAPI } from "../api/settings";
import { SOURCE_YOUTUBE_MUSIC } from "../lib/constants";
import { getErrorMessage } from "../lib/utils";
import { useSettingsQuery, useUpdateSettings } from "./useAppSettings";

export interface UseSourcesReturn {
  values: Record<string, string>;
  original: Record<string, string>;
  authSet: boolean;
  loading: boolean;
  saving: boolean;
  testing: boolean;
  testResult: "pass" | "fail" | null;
  hasChanges: boolean;
  setField: (key: string, val: string) => void;
  /** Drop the whole draft (typed auth headers and timeout edits) back to the baseline. */
  discard: () => void;
  testAuth: () => Promise<void>;
  save: () => Promise<void>;
  lastUpdated: Date | null;
  error: string | null;
  refresh: () => Promise<unknown>;
}

export function useSources(): UseSourcesReturn {
  const [values, setValues] = useState<Record<string, string>>({});
  const [original, setOriginal] = useState<Record<string, string>>({});
  const [authSet, setAuthSet] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<"pass" | "fail" | null>(null);

  const valuesRef = useRef(values);
  const originalRef = useRef(original);

  const applySettings = useCallback((data: AppSettings) => {
    const flat: Record<string, string> = {
      ytmusic_auth: "",
      yt_dlp_timeout: String(data.yt_dlp_timeout),
    };
    const current = valuesRef.current;
    const previous = originalRef.current;
    setOriginal(flat);
    originalRef.current = flat;
    setAuthSet(data.ytmusic_auth_set);
    if (
      !current.ytmusic_auth &&
      (current.yt_dlp_timeout ?? "") === (previous.yt_dlp_timeout ?? "")
    ) {
      setValues(flat);
      valuesRef.current = flat;
    }
  }, []);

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

  const hasChanges =
    (values.yt_dlp_timeout ?? "") !== (original.yt_dlp_timeout ?? "") ||
    Boolean(values.ytmusic_auth?.trim());

  const setField = useCallback((key: string, val: string) => {
    setValues((prev) => {
      const next = { ...prev, [key]: val };
      valuesRef.current = next;
      return next;
    });
    if (key === "ytmusic_auth") setTestResult(null);
  }, []);

  const discard = useCallback(() => {
    const previous = originalRef.current;
    valuesRef.current = previous;
    setValues(previous);
    setTestResult(null);
  }, []);

  const testAuth = useCallback(async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const result = await settingsAPI.testSource(
        SOURCE_YOUTUBE_MUSIC,
        valuesRef.current.ytmusic_auth ?? "",
      );
      setTestResult(result.ok ? "pass" : "fail");
      if (!result.ok) toast.error(result.error ?? "Connection failed");
    } catch (err) {
      setTestResult("fail");
      toast.error(getErrorMessage(err, "Test failed"));
    } finally {
      setTesting(false);
    }
  }, []);

  const save = useCallback(async () => {
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {};
      const current = valuesRef.current;
      const previous = originalRef.current;
      if ((current.ytmusic_auth ?? "").trim()) payload.ytmusic_auth = current.ytmusic_auth;
      if ((current.yt_dlp_timeout ?? "") !== (previous.yt_dlp_timeout ?? "")) {
        payload.yt_dlp_timeout = Number(current.yt_dlp_timeout);
      }
      const result = await updateSettings.mutateAsync(payload);
      const flat: Record<string, string> = {
        ytmusic_auth: "",
        yt_dlp_timeout: String(result.yt_dlp_timeout),
      };
      setValues(flat);
      valuesRef.current = flat;
      setOriginal(flat);
      originalRef.current = flat;
      setAuthSet(result.ytmusic_auth_set);
      setTestResult(null);
      toast.success("YouTube Music settings saved");
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to save source settings"));
    } finally {
      setSaving(false);
    }
  }, [updateSettings]);

  return {
    values,
    original,
    authSet,
    loading: isLoading,
    saving,
    testing,
    testResult,
    hasChanges,
    setField,
    discard,
    testAuth,
    save,
    lastUpdated: dataUpdatedAt ? new Date(dataUpdatedAt) : null,
    error: queryError ? getErrorMessage(queryError, "Failed to load source settings") : null,
    refresh,
  };
}
