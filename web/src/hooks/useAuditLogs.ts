import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import { type AuditLogEntry, auditLogsAPI } from "../api/audit";
import { QUERY_KEYS } from "../api/query-keys";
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

/**
 * Audit log list on the shared settings query pattern: one query keyed by
 * limit, refreshed on the 30s poll cadence (byte-identical to the old
 * setInterval). No mutations: audit entries are written server-side by
 * other features and arrive via the poll. The load error clears on the
 * next successful fetch and persists during a refetch, exactly as the
 * old fetchLogs behaved (it cleared error only on success).
 */
export function useAuditLogs(limit = 100): UseAuditLogsReturn {
  const { data, error, isLoading, dataUpdatedAt, refetch } = useQuery({
    queryKey: QUERY_KEYS.auditLogs(limit),
    queryFn: ({ signal }) => auditLogsAPI.list({ limit }, signal),
    refetchInterval: POLLING_CONFIG.DEFAULT_INTERVAL,
  });

  const refresh = useCallback(async () => {
    await refetch();
  }, [refetch]);

  return {
    logs: data?.logs ?? [],
    loading: isLoading,
    total: data?.total ?? 0,
    error: error ? getErrorMessage(error, "Failed to load audit log") : null,
    refresh,
    lastUpdated: dataUpdatedAt ? new Date(dataUpdatedAt) : null,
  };
}
