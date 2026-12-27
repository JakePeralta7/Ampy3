/**
 * Sources settings on the shared app-settings query (see useAppSettings) via
 * the shared polled draft primitives. The 30s poll and the dirty guard are
 * preserved: a poll result only replaces the form when the user has no
 * unsaved edits (no auth text typed and the timeout unchanged since the last
 * applied snapshot). Load failures surface via the returned error (the page
 * inline banner owns them - no toast), clearing on the next successful poll
 * or manual refresh. Saves go through the shared update mutation; the
 * post-success local patch from the result is kept, so the form timing is
 * unchanged. testAuth stays a direct one-shot action.
 */

import { useCallback, useState } from "react";
import { type SettingsUpdate, settingsAPI } from "../api/settings";
import { SOURCE_YOUTUBE_MUSIC } from "../lib/constants";
import { usePolledSettingsDraft, useSettingsSave } from "./usePolledSettingsDraft";
import { useSettingsTestActions } from "./useSettingsTestActions";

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

const SOURCE_TEST_ID = SOURCE_YOUTUBE_MUSIC;

export function useSources(): UseSourcesReturn {
  const [authSet, setAuthSet] = useState(false);

  const {
    values,
    original,
    loading,
    error,
    lastUpdated,
    refresh,
    setFieldValue,
    resetDraft,
    applyDraft,
    getValues,
    getOriginal,
  } = usePolledSettingsDraft<undefined>({
    snapshot: (data) => ({
      ytmusic_auth: "",
      yt_dlp_timeout: String(data.yt_dlp_timeout),
    }),
    isDirty: (current, previous) =>
      Boolean(current.ytmusic_auth) ||
      (current.yt_dlp_timeout ?? "") !== (previous.yt_dlp_timeout ?? ""),
    onApplied: (data) => setAuthSet(data.ytmusic_auth_set),
    loadErrorMessage: "Failed to load source settings",
  });

  const { testingById, testResultById, runTest, clearTestResult } = useSettingsTestActions({
    run: () => settingsAPI.testSource(SOURCE_YOUTUBE_MUSIC, getValues().ytmusic_auth ?? ""),
  });
  const { saving, persist } = useSettingsSave();

  const hasChanges =
    (values.yt_dlp_timeout ?? "") !== (original.yt_dlp_timeout ?? "") ||
    Boolean(values.ytmusic_auth?.trim());

  const setField = useCallback(
    (key: string, val: string) => {
      setFieldValue(key, val);
      if (key === "ytmusic_auth") clearTestResult(SOURCE_TEST_ID);
    },
    [clearTestResult, setFieldValue],
  );

  const discard = useCallback(() => {
    resetDraft();
    clearTestResult(SOURCE_TEST_ID);
  }, [clearTestResult, resetDraft]);

  const testAuth = useCallback(async () => {
    await runTest(SOURCE_TEST_ID);
  }, [runTest]);

  const save = useCallback(async () => {
    const current = getValues();
    const previous = getOriginal();
    const payload: SettingsUpdate = {};
    if ((current.ytmusic_auth ?? "").trim()) payload.ytmusic_auth = current.ytmusic_auth;
    if ((current.yt_dlp_timeout ?? "") !== (previous.yt_dlp_timeout ?? "")) {
      payload.yt_dlp_timeout = Number(current.yt_dlp_timeout);
    }
    await persist(
      payload,
      {
        successMessage: "YouTube Music settings saved",
        errorMessage: "Failed to save source settings",
      },
      (result) => {
        const flat: Record<string, string> = {
          ytmusic_auth: "",
          yt_dlp_timeout: String(result.yt_dlp_timeout),
        };
        applyDraft(flat, flat);
        setAuthSet(result.ytmusic_auth_set);
        clearTestResult(SOURCE_TEST_ID);
      },
    );
  }, [applyDraft, clearTestResult, getOriginal, getValues, persist]);

  return {
    values,
    original,
    authSet,
    loading,
    saving,
    testing: Boolean(testingById[SOURCE_TEST_ID]),
    testResult: testResultById[SOURCE_TEST_ID] ?? null,
    hasChanges,
    setField,
    discard,
    testAuth,
    save,
    lastUpdated,
    error,
    refresh,
  };
}
