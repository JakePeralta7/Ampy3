/**
 * Single owner for TanStack Query cache keys (the Gateway/Plogger
 * query-keys.ts pattern): domain hooks own fetching and invalidation, but
 * every literal key is declared here so a resource has one invalidation
 * target. Keys are hierarchical - invalidating ['scheduled-syncs'] also
 * refreshes a future ['scheduled-syncs', id] detail query.
 *
 * Only keys for migrated features are declared; remaining features add
 * theirs here as they migrate (see the checklist in ./query-client.ts).
 */
export const QUERY_KEYS = {
  scheduledSyncs: ["scheduled-syncs"] as const,
  settings: ["settings"] as const,
  targets: ["targets"] as const,
  configuredTargets: ["targets", "configured"] as const,
  auditLogs: (limit: number) => ["audit-logs", limit] as const,
  matchRules: ["match-rules"] as const,
  matchRule: (id: number) => ["match-rules", id] as const,
  systemVersion: ["system-version"] as const,
} as const;
