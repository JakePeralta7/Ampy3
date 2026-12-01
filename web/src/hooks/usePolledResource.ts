import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

export interface UsePolledResourceOptions<T> {
  /** Toast text used when the loader throws. */
  errorMessage: string;
  /** Poll interval; defaults to the shared 30s cadence. */
  intervalMs?: number;
  /** Skip polling entirely (e.g. a modal is closed). */
  enabled?: boolean;
  /** Apply a successful load (form state, derived flags, ...). */
  onLoad?: (data: T) => void;
}

export interface UsePolledResourceReturn<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  lastUpdated: Date | null;
  refresh: () => Promise<T | null>;
}

/**
 * Poll an async resource on a fixed cadence.
 *
 * Failures are reported once per outage instead of once per tick: polling every
 * 30 seconds used to toast the same connectivity error forever. The next
 * success resets the suppression so a *new* outage is reported again.
 */
export function usePolledResource<T>(
  load: () => Promise<T>,
  {
    errorMessage,
    intervalMs = POLLING_CONFIG.DEFAULT_INTERVAL,
    enabled = true,
    onLoad,
  }: UsePolledResourceOptions<T>,
): UsePolledResourceReturn<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const mountedRef = useRef(true);
  const failingRef = useRef(false);
  const loadRef = useRef(load);
  const onLoadRef = useRef(onLoad);
  loadRef.current = load;
  onLoadRef.current = onLoad;

  const refresh = useCallback(async () => {
    if (!mountedRef.current) return null;
    try {
      const next = await loadRef.current();
      if (!mountedRef.current) return null;
      onLoadRef.current?.(next);
      setData(next);
      setError(null);
      setLastUpdated(new Date());
      failingRef.current = false;
      return next;
    } catch (err) {
      if (!mountedRef.current) return null;
      const message = getErrorMessage(err, errorMessage);
      setError(message);
      if (!failingRef.current) {
        failingRef.current = true;
        toast.error(message);
      }
      return null;
    }
  }, [errorMessage]);

  useEffect(() => {
    if (!enabled) return;
    mountedRef.current = true;
    void refresh();
    const timer = setInterval(() => {
      void refresh();
    }, intervalMs);

    return () => {
      mountedRef.current = false;
      clearInterval(timer);
    };
  }, [enabled, intervalMs, refresh]);

  return {
    data,
    error,
    loading: data === null && error === null,
    lastUpdated,
    refresh,
  };
}
