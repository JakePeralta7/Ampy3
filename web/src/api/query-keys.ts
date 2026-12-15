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
  exploreProviders: ["explore", "providers"] as const,
  exploreHome: (provider: string) => ["explore", "home", provider] as const,
  exploreCharts: (provider: string) => ["explore", "charts", provider] as const,
  exploreMoods: (provider: string) => ["explore", "moods", provider] as const,
  exploreMoodPlaylists: (provider: string, moodId: string) =>
    ["explore", "mood-playlists", provider, moodId] as const,
  exploreSearch: (provider: string, query: string) =>
    ["explore", "search", provider, query] as const,
} as const;
