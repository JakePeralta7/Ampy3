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
  /**
   * Toast load failures (once per outage). Defaults to true; consumers that
   * surface `error` inline as a banner pass false so the failure has exactly
   * one owner instead of a toast *and* a banner.
   */
  notifyOnError?: boolean;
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
    notifyOnError = true,
  }: UsePolledResourceOptions<T>,
): UsePolledResourceReturn<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const mountedRef = useRef(true);
  const failingRef = useRef(false);
  const inFlightRef = useRef<Promise<T | null> | null>(null);
  const loadRef = useRef(load);
  const onLoadRef = useRef(onLoad);
  loadRef.current = load;
  onLoadRef.current = onLoad;

  const refresh = useCallback(async (): Promise<T | null> => {
    if (!mountedRef.current) return null;
    // In-flight dedup: a poll tick landing while a manual refresh (or the
    // previous tick) is still running joins that request instead of
    // issuing a second concurrent load.
    if (inFlightRef.current) return inFlightRef.current;
    const run = (async (): Promise<T | null> => {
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
          if (notifyOnError) toast.error(message);
        }
        return null;
      }
    })();
    inFlightRef.current = run;
    try {
      return await run;
    } finally {
      if (inFlightRef.current === run) inFlightRef.current = null;
    }
  }, [errorMessage, notifyOnError]);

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
