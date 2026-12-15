import { QueryClient } from "@tanstack/react-query";

import { shouldRetryQuery } from "./client";

/**
 * App-wide TanStack Query defaults + migration conventions. The scheduled
 * syncs feature is the pilot (hook in ../hooks/useScheduledSyncs.ts);
 * remaining features migrate following the checklist below.
 *
 * Defaults harmonized from Gateway (web/src/api/query-client.ts), Dispatch
 * (web/src/api/hooks.ts createQueryClient), and Plogger's landed pilot
 * (web/src/api/query-client.ts), each value sourced from the union:
 * - staleTime 30_000 (Dispatch/Plogger): remounts within 30s reuse the
 *   cache; mutations always invalidate, so own writes never go stale.
 * - refetchOnWindowFocus false (Gateway/Plogger): refresh arrives via
 *   mutation invalidation, explicit retry, or polling - not window focus.
 * - retry: shouldRetryQuery (all templates): 4xx ApiErrors never retry,
 *   transient failures retry at most twice. Mutations never retry (all).
 * - gcTime: TanStack default (5 min). No template sets a global gcTime
 *   (Dispatch overrides it only for its CSRF priming query), so none here.
 *
 * Conventions for migrated features:
 * 1. Keys live only in ./query-keys.ts (QUERY_KEYS), hierarchical
 *    (['scheduled-syncs'], a future detail would be
 *    ['scheduled-syncs', id]); invalidating a prefix key refreshes the
 *    whole resource.
 * 2. Ampy3 data hooks live in ../hooks/ (the pilot rewrites
 *    useScheduledSyncs there, preserving its page-facing interface)
 *    rather than Plogger's api/hooks.ts module - Ampy3's api/ modules are
 *    wire-only per-domain clients, so the hook seam stays with the hooks.
 *    Query fns thread TanStack's AbortSignal into the api client (the
 *    client already combines FetchOptions.signal with its timeout;
 *    domain methods accept an optional trailing signal where pilot reads
 *    need it). Mutation onSuccess invalidates exactly the keys the
 *    mutation makes stale. Mutations do not supply a signal (TanStack
 *    mutations have none by default, as in both templates).
 * 3. No optimistic updates unless the feature already had them. The pilot
 *    had none - its post-success local patches (await, then patch local
 *    state) are replaced by invalidation, so no new optimism is added.
 * 4. Errors surface through getErrorMessage (../lib/utils) exactly as the
 *    hand-rolled hooks mapped them, keeping the existing copy; a query
 *    error clears on the next successful fetch (TanStack resets it), the
 *    parity equivalent of the old load() clearing its error state.
 *    Mutations keep Ampy3's existing contract: they throw and the calling
 *    page owns the single toast/form error (the load `error` state stays
 *    reserved for load failures).
 * 5. No devtools: neither Gateway, Dispatch, nor Plogger ships
 *    @tanstack/react-query-devtools, so Ampy3 does not either.
 * 6. Polling (Ampy3 has no WebSockets; realtime refresh is HTTP polling):
 *    a migrated query preserves its cadence via refetchInterval
 *    (POLLING_CONFIG values), including dynamic windows such as the
 *    syncs fast poll after "sync now". Do not add component-level
 *    setInterval polling for a resource a query already owns.
 *
 * Migration checklist for the remaining features (see inventory):
 * - AuditLog: audit-logs query keyed by limit, refetchInterval at the
 *   shared 30s cadence; no mutations.
 * - Settings group: one shared settings query (the key every settings
 *   screen reads) + updateSettings mutation invalidating it. Each
 *   consumer keeps its local form/dirty state on top (useSettingsForm,
 *   useSources, useTargets dirty guards; useNetworkSettings one-shot).
 *   The settingsAPI cached probes (getCachedSettings /
 *   getCachedSetupStatus, snapshot + suppressUnauthorized semantics)
 *   migrate last and only with those semantics preserved - they are
 *   pre-auth guards, not plain queries.
 * - MatchRules list + RuleProgram editor: match-rules query with
 *   refetchInterval 30s (editor keeps its dirty-canvas guard on top of
 *   the query data); create/clone/update/delete/reorder mutations
 *   invalidate the list key; the post-success overrides go away.
 * - PlaylistDetails tracks + match: tracks query per sync id;
 *   matchTrack stays a bounded task poll (500ms/120s deadline) driven
 *   from a mutation - it is a job, not cached state, like Plogger's
 *   wsTicket. Keep the per-track supersede/abort machinery.
 * - SyncHistory: history + pipeline queries with the adaptive cadence
 *   (2s active / 10s idle via refetchInterval function); diff stays a
 *   per-selection query; load-older paging stays append logic on top.
 *   The chunked window refetch needs care - see useSyncHistory.
 * - Explore: providers/home/charts/moods queries keyed by provider;
 *   search/mood selections become query keys; the 60s idle poll becomes
 *   refetchInterval. Generation counters go away (key changes supersede).
 * - Auth/CheckSetup/UnifiedSetup: /auth/me and setup-status probes only
 *   with suppressUnauthorized + snapshot semantics intact; setup
 *   completion invalidates the settings + setup-status keys together.
 * - useVersion: a version query or stays a silent one-shot (sidebar
 *   renders nothing on failure today).
 * - TestPanel / rule test / unmatched picker: one-shot actions, not
 *   cached state - stay as-is unless a query shapes naturally.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        retry: shouldRetryQuery,
      },
      mutations: {
        retry: false,
      },
    },
  });
}
