import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { type PlexResource, settingsAPI } from "../api/settings";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

export interface UseTargetsReturn {
  values: Record<string, string>;
  original: Record<string, string>;
  loading: boolean;
  saving: boolean;
  plexConfigured: boolean;
  jellyfinConfigured: boolean;
  plexTesting: boolean;
  plexTestResult: "pass" | "fail" | null;
  jellyfinTesting: boolean;
  jellyfinTestResult: "pass" | "fail" | null;
  setField: (key: string, val: string) => void;
  testConnection: (targetId: string) => Promise<void>;
  save: (targetId: string) => Promise<void>;
  lastUpdated: Date | null;
}

export function useTargets(): UseTargetsReturn {
  const [values, setValues] = useState<Record<string, string>>({});
  const [original, setOriginal] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [plexConfigured, setPlexConfigured] = useState(false);
  const [jellyfinConfigured, setJellyfinConfigured] = useState(false);
  const [plexTesting, setPlexTesting] = useState(false);
  const [plexTestResult, setPlexTestResult] = useState<"pass" | "fail" | null>(null);
  const [jellyfinTesting, setJellyfinTesting] = useState(false);
  const [jellyfinTestResult, setJellyfinTestResult] = useState<"pass" | "fail" | null>(null);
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
        plex_host: data.plex_host,
        plex_token: "",
        jellyfin_server_url: data.jellyfin_server_url,
        jellyfin_api_key: "",
        jellyfin_user_id: data.jellyfin_user_id,
      };
      // Only replace the form when it has no unsaved edits.
      const current = valuesRef.current;
      const previous = originalRef.current;
      setOriginal(flat);
      originalRef.current = flat;
      setPlexConfigured(data.plex_token_set);
      setJellyfinConfigured(data.jellyfin_api_key_set);
      setLastUpdated(new Date());

      if (
        !current.plex_token &&
        !current.jellyfin_api_key &&
        current.plex_host === previous.plex_host &&
        current.jellyfin_server_url === previous.jellyfin_server_url &&
        current.jellyfin_user_id === previous.jellyfin_user_id
      ) {
        setValues(flat);
        valuesRef.current = flat;
      }
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to load settings"));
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

  const setField = useCallback((key: string, val: string) => {
    setValues((prev) => {
      const next = { ...prev, [key]: val };
      valuesRef.current = next;
      return next;
    });
    if (key.startsWith("plex_")) setPlexTestResult(null);
    if (key.startsWith("jellyfin_")) setJellyfinTestResult(null);
  }, []);

  const testConnection = useCallback(async (targetId: string) => {
    const setTesting = targetId === "Plex" ? setPlexTesting : setJellyfinTesting;
    const setResult = targetId === "Plex" ? setPlexTestResult : setJellyfinTestResult;
    setTesting(true);
    setResult(null);
    try {
      const config: Record<string, string> = {};
      const current = valuesRef.current;
      if (targetId === "Plex") {
        config.plex_host = current.plex_host ?? "";
        config.plex_token = current.plex_token ?? "";
      } else {
        config.jellyfin_server_url = current.jellyfin_server_url ?? "";
        config.jellyfin_api_key = current.jellyfin_api_key ?? "";
        config.jellyfin_user_id = current.jellyfin_user_id ?? "";
      }
      const result = await settingsAPI.testTarget(targetId, config);
      setResult(result.ok ? "pass" : "fail");
      if (!result.ok) toast.error(result.error ?? "Connection failed");
    } catch (err) {
      setResult("fail");
      toast.error(getErrorMessage(err, "Test failed"));
    } finally {
      setTesting(false);
    }
  }, []);

  const save = useCallback(async (targetId: string) => {
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {};
      const current = valuesRef.current;
      const originalValues = originalRef.current;
      if (targetId === "Plex") {
        if (current.plex_host !== originalValues.plex_host) payload.plex_host = current.plex_host;
        if (current.plex_token) payload.plex_token = current.plex_token;
      } else {
        if (current.jellyfin_server_url !== originalValues.jellyfin_server_url) {
          payload.jellyfin_server_url = current.jellyfin_server_url;
        }
        if (current.jellyfin_api_key) payload.jellyfin_api_key = current.jellyfin_api_key;
        if (current.jellyfin_user_id !== originalValues.jellyfin_user_id) {
          payload.jellyfin_user_id = current.jellyfin_user_id;
        }
      }
      const result = await settingsAPI.updateSettings(payload);
      setValues((prev) => {
        const next = { ...prev };
        if (targetId === "Plex") {
          next.plex_host = result.plex_host;
          next.plex_token = "";
          setPlexConfigured(result.plex_token_set);
        } else {
          next.jellyfin_server_url = result.jellyfin_server_url;
          next.jellyfin_api_key = "";
          next.jellyfin_user_id = result.jellyfin_user_id;
          setJellyfinConfigured(result.jellyfin_api_key_set);
        }
        valuesRef.current = next;
        return next;
      });
      setOriginal((prev) => {
        const next = { ...prev };
        if (targetId === "Plex") {
          next.plex_host = result.plex_host;
          next.plex_token = "";
        } else {
          next.jellyfin_server_url = result.jellyfin_server_url;
          next.jellyfin_api_key = "";
          next.jellyfin_user_id = result.jellyfin_user_id;
        }
        originalRef.current = next;
        return next;
      });
      if (targetId === "Plex") setPlexTestResult(null);
      else setJellyfinTestResult(null);
      setLastUpdated(new Date());
      toast.success(`${targetId} settings saved`);
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to save settings"));
    } finally {
      setSaving(false);
    }
  }, []);

  return {
    values,
    original,
    loading,
    saving,
    plexConfigured,
    jellyfinConfigured,
    plexTesting,
    plexTestResult,
    jellyfinTesting,
    jellyfinTestResult,
    setField,
    testConnection,
    save,
    lastUpdated,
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

export function usePlexSetup() {
  const [resources, setResources] = useState<PlexResource[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const isMountedRef = useRef(true);

  const fetchResources = useCallback(async () => {
    if (!isMountedRef.current) return;
    try {
      const [targets, data] = await Promise.all([
        settingsAPI.getConfiguredTargets(),
        settingsAPI.getPlexResources(),
      ]);
      if (!isMountedRef.current) return;
      if (targets.includes("Plex")) {
        setConfigured(true);
        return;
      }
      setConfigured(false);
      setResources(data.servers);
      if (data.servers.length === 0) setError("No Plex Media Servers found on your account.");
      else setError(null);
      setLastUpdated(new Date());
    } catch (err) {
      if (!isMountedRef.current) return;
      setError(getErrorMessage(err, "Failed to discover Plex servers"));
    } finally {
      if (isMountedRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;

    fetchResources();

    // Set up polling
    pollIntervalRef.current = setInterval(() => {
      fetchResources();
    }, POLLING_CONFIG.DEFAULT_INTERVAL);

    return () => {
      isMountedRef.current = false;
      if (pollIntervalRef.current) {
        clearInterval(pollIntervalRef.current);
      }
    };
  }, [fetchResources]);

  const setupPlex = useCallback(async (serverUrl: string, token: string) => {
    await settingsAPI.setupPlexTarget(serverUrl, token);
    toast.success("Plex server configured");
  }, []);

  return { resources, loading, error, configured, setupPlex, lastUpdated };
}
