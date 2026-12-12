import { useCallback, useEffect, useRef, useState } from "react";
import { type AuditLogEntry, auditLogsAPI } from "../api/audit";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

export interface UseAuditLogsReturn {
  logs: AuditLogEntry[];
  loading: boolean;
  total: number;
  error: string | null;
  refresh: () => Promise<void>;
  lastUpdated: Date | null;
}

export function useAuditLogs(limit = 100): UseAuditLogsReturn {
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const isMountedRef = useRef(true);
  const inFlightRef = useRef<Promise<void> | null>(null);

  const fetchLogs = useCallback(async () => {
    // In-flight dedup, matching usePolledResource: a poll tick that lands
    // while a manual refresh is running joins it instead of re-requesting.
    if (inFlightRef.current) return inFlightRef.current;
    if (!isMountedRef.current) return;
    const run = (async () => {
      try {
        const resp = await auditLogsAPI.list({ limit });
        if (isMountedRef.current) {
          setLogs(resp.logs);
          setTotal(resp.total);
          setError(null);
          setLastUpdated(new Date());
        }
      } catch (err) {
        // Surfaced inline by the page (banner + retry), not swallowed into
        // an ambiguous empty table.
        if (isMountedRef.current) {
          setError(getErrorMessage(err, "Failed to load audit log"));
        }
      } finally {
        inFlightRef.current = null;
        if (isMountedRef.current) {
          setLoading(false);
        }
      }
    })();
    inFlightRef.current = run;
    return run;
  }, [limit]);

  useEffect(() => {
    isMountedRef.current = true;

    // Initial fetch
    fetchLogs();

    // Set up polling
    pollIntervalRef.current = setInterval(() => {
      fetchLogs();
    }, POLLING_CONFIG.DEFAULT_INTERVAL);

    return () => {
      isMountedRef.current = false;
      if (pollIntervalRef.current) {
        clearInterval(pollIntervalRef.current);
      }
    };
  }, [fetchLogs]);

  return { logs, loading, total, error, refresh: fetchLogs, lastUpdated };
}
