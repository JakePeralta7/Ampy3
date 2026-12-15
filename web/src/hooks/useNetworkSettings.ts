/**
 * Network settings on the shared app-settings query (see useAppSettings),
 * one-shot (no poll), as before. The old hook had no error state: a load
 * failure toasted once. That toast-once-per-outage behaviour is kept via
 * an effect keyed on the query error (suppressed while already failing,
 * reset by the next success). Saves go through the shared update
 * mutation; the post-success local patch and toast copy are unchanged.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { getErrorMessage } from "../lib/utils";
import { useSettingsQuery, useUpdateSettings } from "./useAppSettings";

export type UseNetworkSettingsReturn = {
  values: {
    behind_proxy: boolean;
    trusted_proxies: string[];
  };
  original: {
    behind_proxy: boolean;
    trusted_proxies: string[];
  };
  loading: boolean;
  saving: boolean;
  hasChanges: boolean;
  setField: {
    (key: "behind_proxy", val: boolean): void;
    (key: "trusted_proxies", val: string[]): void;
  };
  save: () => Promise<void>;
  lastUpdated: Date | null;
};

interface NetworkValues {
  behind_proxy: boolean;
  trusted_proxies: string[];
}

function pickNetwork(data: { behind_proxy?: boolean; trusted_proxies?: string[] }): NetworkValues {
  return {
    behind_proxy: data.behind_proxy ?? false,
    trusted_proxies: data.trusted_proxies ?? [],
  };
}

export function useNetworkSettings(): UseNetworkSettingsReturn {
  const [values, setValues] = useState<NetworkValues>({
    behind_proxy: false,
    trusted_proxies: [],
  });
  const [original, setOriginal] = useState<NetworkValues>({
    behind_proxy: false,
    trusted_proxies: [],
  });
  const [saving, setSaving] = useState(false);
  const failingRef = useRef(false);

  const { data, error, isLoading, dataUpdatedAt } = useSettingsQuery({ poll: false });
  const updateSettings = useUpdateSettings();

  useEffect(() => {
    if (!data) return;
    const picked = pickNetwork(data);
    setValues(picked);
    setOriginal(picked);
    failingRef.current = false;
  }, [data]);

  useEffect(() => {
    if (!error || failingRef.current) return;
    failingRef.current = true;
    toast.error(`Failed to load network settings: ${getErrorMessage(error)}`);
  }, [error]);

  const setField = useCallback(
    (key: "behind_proxy" | "trusted_proxies", val: boolean | string[]) => {
      setValues((prev) => ({ ...prev, [key]: val }));
    },
    [],
  );

  const save = useCallback(async () => {
    setSaving(true);
    try {
      const settings = await updateSettings.mutateAsync({
        behind_proxy: values.behind_proxy,
        trusted_proxies: values.trusted_proxies,
      });
      const picked = pickNetwork(settings);
      setOriginal(picked);
      setValues(picked);
      toast.success("Network settings saved. Restart required for changes to take effect.");
    } catch (error) {
      toast.error(`Failed to save network settings: ${getErrorMessage(error)}`);
    } finally {
      setSaving(false);
    }
  }, [values, updateSettings]);

  const hasChanges =
    values.behind_proxy !== original.behind_proxy ||
    JSON.stringify(values.trusted_proxies) !== JSON.stringify(original.trusted_proxies);

  return {
    values,
    original,
    loading: isLoading,
    saving,
    hasChanges,
    setField,
    save,
    lastUpdated: dataUpdatedAt ? new Date(dataUpdatedAt) : null,
  };
}
