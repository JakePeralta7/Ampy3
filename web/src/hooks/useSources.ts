import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { settingsAPI } from "../api/settings";
import { SOURCE_YOUTUBE_MUSIC } from "../lib/constants";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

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
  testAuth: () => Promise<void>;
  save: () => Promise<void>;
  lastUpdated: Date | null;
}

export function useSources(): UseSourcesReturn {
  const [values, setValues] = useState<Record<string, string>>({});
  const [original, setOriginal] = useState<Record<string, string>>({});
  const [authSet, setAuthSet] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<"pass" | "fail" | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const isMountedRef = useRef(true);
  const valuesRef = useRef(values);
  const originalRef = useRef(original);

  const fetchSettings = useCallback(async () => {
    if (!isMountedRef.current) return;
    try {
      const data = await settingsAPI.getSettings();
      if (!isMountedRef.current) return;
      const flat: Record<string, string> = {
        ytmusic_auth: "",
        yt_dlp_timeout: String(data.yt_dlp_timeout),
      };
      const current = valuesRef.current;
      const previous = originalRef.current;
      setOriginal(flat);
      originalRef.current = flat;
      setAuthSet(data.ytmusic_auth_set);
      setLastUpdated(new Date());
      if (
        !current.ytmusic_auth &&
        (current.yt_dlp_timeout ?? "") === (previous.yt_dlp_timeout ?? "")
      ) {
        setValues(flat);
        valuesRef.current = flat;
      }
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to load source settings"));
    } finally {
      if (isMountedRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    void fetchSettings();

    const timer = setInterval(() => {
      void fetchSettings();
    }, POLLING_CONFIG.DEFAULT_INTERVAL);

    return () => {
      isMountedRef.current = false;
      clearInterval(timer);
    };
  }, [fetchSettings]);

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
      const result = await settingsAPI.updateSettings(payload);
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
      setLastUpdated(new Date());
      toast.success("YouTube Music settings saved");
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to save source settings"));
    } finally {
      setSaving(false);
    }
  }, []);

  return {
    values,
    original,
    authSet,
    loading,
    saving,
    testing,
    testResult,
    hasChanges,
    setField,
    testAuth,
    save,
    lastUpdated,
  };
}
