import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { settingsAPI } from "../api/settings";
import { TARGET_JELLYFIN, TARGET_PLEX } from "../lib/constants";
import { getErrorMessage } from "../lib/utils";
import { usePolledResource } from "./usePolledResource";

export interface UseTargetsReturn {
  values: Record<string, string>;
  original: Record<string, string>;
  loading: boolean;
  saving: boolean;
  plexConfigured: boolean;
  jellyfinConfigured: boolean;
  ytmusicConfigured: boolean;
  plexTesting: boolean;
  plexTestResult: "pass" | "fail" | null;
  jellyfinTesting: boolean;
  jellyfinTestResult: "pass" | "fail" | null;
  ytmusicTesting: boolean;
  ytmusicTestResult: "pass" | "fail" | null;
  setField: (key: string, val: string) => void;
  testConnection: (targetId: string) => Promise<void>;
  save: (targetId: string) => Promise<void>;
  lastUpdated: Date | null;
}

export function useTargets(): UseTargetsReturn {
  const [values, setValues] = useState<Record<string, string>>({});
  const [original, setOriginal] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [plexConfigured, setPlexConfigured] = useState(false);
  const [jellyfinConfigured, setJellyfinConfigured] = useState(false);
  const [ytmusicConfigured, setYtmusicConfigured] = useState(false);
  const [plexTesting, setPlexTesting] = useState(false);
  const [plexTestResult, setPlexTestResult] = useState<"pass" | "fail" | null>(null);
  const [jellyfinTesting, setJellyfinTesting] = useState(false);
  const [jellyfinTestResult, setJellyfinTestResult] = useState<"pass" | "fail" | null>(null);
  const [ytmusicTesting, setYtmusicTesting] = useState(false);
  const [ytmusicTestResult, setYtmusicTestResult] = useState<"pass" | "fail" | null>(null);

  const valuesRef = useRef(values);
  const originalRef = useRef(original);

  const applySettings = useCallback((data: Awaited<ReturnType<typeof settingsAPI.getSettings>>) => {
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
    setYtmusicConfigured(data.ytmusic_auth_set);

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
  }, []);

  const { loading, lastUpdated } = usePolledResource(() => settingsAPI.getSettings(), {
    errorMessage: "Failed to load settings",
    onLoad: applySettings,
  });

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
    const [setTesting, setResult] =
      targetId === TARGET_PLEX
        ? [setPlexTesting, setPlexTestResult]
        : targetId === TARGET_JELLYFIN
          ? [setJellyfinTesting, setJellyfinTestResult]
          : [setYtmusicTesting, setYtmusicTestResult];
    setTesting(true);
    setResult(null);
    try {
      const config: Record<string, string> = {};
      const current = valuesRef.current;
      if (targetId === TARGET_PLEX) {
        config.plex_host = current.plex_host ?? "";
        config.plex_token = current.plex_token ?? "";
      } else if (targetId === TARGET_JELLYFIN) {
        config.jellyfin_server_url = current.jellyfin_server_url ?? "";
        config.jellyfin_api_key = current.jellyfin_api_key ?? "";
        config.jellyfin_user_id = current.jellyfin_user_id ?? "";
      }
      // YouTube Music has no fields here: the backend falls back to the
      // ytmusic_auth payload configured under Sources.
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
    ytmusicConfigured,
    plexTesting,
    plexTestResult,
    jellyfinTesting,
    jellyfinTestResult,
    ytmusicTesting,
    ytmusicTestResult,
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
