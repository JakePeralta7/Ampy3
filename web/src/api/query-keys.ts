/**
 * Single owner for TanStack Query cache keys (the Gateway/Plogger
 * query-keys.ts pattern): domain hooks own fetching and invalidation, but
 * every literal key is declared here so a resource has one invalidation
 * target. Keys are hierarchical - invalidating ['scheduled-syncs'] also
 * refreshes a future ['scheduled-syncs', id] detail query.
 *
 * All Wave 4 features are migrated; new reads declare their key here
 * first (see the coverage notes in ./query-client.ts). Probe keys
 * (authMe, setupStatus, settingsProbe) deliberately sit outside the
 * ['settings'] prefix - see hooks/useSetupProbes.ts.
 */
export const QUERY_KEYS = {
  scheduledSyncs: ["scheduled-syncs"] as const,
  settings: ["settings"] as const,
  targets: ["targets"] as const,
  sources: ["sources"] as const,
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
  syncHistory: (syncId: number, windowSize: number) =>
    ["sync-history", syncId, "window", windowSize] as const,
  syncHistoryPipeline: (syncId: number) => ["sync-history", syncId, "pipeline"] as const,
  syncHistoryRunPipeline: (syncId: number, runId: number) =>
    ["sync-history", syncId, "pipeline", "run", runId] as const,
  syncHistoryDiff: (syncId: number, fromRunId: number, toRunId: number) =>
    ["sync-history", syncId, "diff", fromRunId, toRunId] as const,
  syncTracks: (syncId: number) => ["sync-tracks", syncId] as const,
  syncOpenUrl: (syncId: number, targetId: string) => ["sync-open-url", syncId, targetId] as const,
  authMe: ["auth", "me"] as const,
  oidcConfig: ["auth", "oidc", "config"] as const,
  setupStatus: ["setup-status"] as const,
  settingsProbe: ["settings-probe"] as const,
  integrations: ["integrations"] as const,
  apiTokens: ["api-tokens"] as const,
  trustedCas: ["trusted-cas"] as const,
  trustedCaDetail: (id: number) => ["trusted-cas", id] as const,
  integrationConnections: (integrationId: string) =>
    ["integrations", integrationId, "connections"] as const,
  integrationTasks: (integrationId: string, targetId: string, state?: string | null) =>
    ["integrations", integrationId, "connections", targetId, "tasks", state ?? "all"] as const,
  integrationPreview: (integrationId: string, targetId: string) =>
    ["integrations", integrationId, "connections", targetId, "preview"] as const,
} as const;
