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
 * Migration coverage (completed Wave 4; every T38 inventory row landed):
 * - ScheduledSyncs (pilot, T38): list query + 8 mutations; 30s poll and
 *   the 3s/60s fast-poll window via refetchInterval/state.
 * - Settings group: ONE shared settings query (QUERY_KEYS.settings)
 *   read by Sources/Targets (30s poll, dirty guards kept in the hooks),
 *   the useSettingsForm screens and Network (one-shot), and ExploreView's
 *   auth gate; targets list + configured-targets are their own keys
 *   under the targets prefix. updateSettings invalidates settings +
 *   targets (configured list included). Form/dirty state stays local in
 *   each hook on top of the query, reseeded on data changes only behind
 *   the old dirty guards. usePolledResource is DELETED (retired with its
 *   last consumers: settings pollers + match-rules list).
 * - AuditLog: audit-logs query keyed by limit, 30s refetchInterval; no
 *   mutations (entries arrive via the poll, as before).
 * - MatchRules list + RuleProgram editor: match-rules list query (30s)
 *   and match-rule detail queries under the same prefix; mutations
 *   invalidate the prefix and the old post-success overrides are gone.
 *   The editor keeps its dirty-canvas merge and save-generation guard
 *   as local state over the detail query (30s poll owned by the query).
 * - PlaylistDetails: sync-tracks query per sync id (imperative
 *   fetchPlaylistTracks drives fetchQuery so awaited callers still
 *   settle after landing - see convention 7); the manual-match bounded
 *   task poll (500ms / 120s deadline / 5 transient errors, per-track
 *   supersede + abort records) stays BESPOKE imperative code in the
 *   hook - it is a job with concurrent per-track attempts, not cached
 *   state, so it is deliberately not a useMutation. The per-target
 *   open-URL read is a small keyed query in the component.
 * - SyncHistory: live-pipeline, history-window and selected-run pipeline
 *   queries share the adaptive cadence (2s active / 10s idle, read from
 *   cache pipelines); diff is a per-selection query. The loaded window
 *   is part of the key and fetches chunked at the backend cap (see the
 *   hook); loadOlderRuns grows the window via fetchQuery (convention 7)
 *   with last-good fallback on failure.
 * - Explore: providers/home/charts/moods queries keyed by provider
 *   (keepPreviousData on provider switch), mood-playlists and search
 *   queries keyed by the provider captured at select/submit; the 60s
 *   idle poll is refetchInterval gated off during search/mood modes.
 *   Manual refresh re-reads the bundle with refresh=1 via fetchQuery.
 * - Auth/CheckSetup/UnifiedSetup (migrated LAST): /auth/me, settings
 *   probe and setup-status are suppressUnauthorized probes with
 *   staleTime Infinity + retry false (single attempt, success cached as
 *   the synchronous snapshot, failures never data). Probe keys live
 *   OUTSIDE the ['settings'] prefix so routine settings saves never
 *   disturb pre-auth verdicts; setup completion primes/invalidates
 *   both probe keys together (useSetupProbes) plus the settings key.
 *   The hand-rolled probe promise caches in api/settings are deleted.
 *   A failed /auth/me re-probe never nullifies an authenticated cache
 *   (user derives from cached data); the 401 handler clears the cache
 *   entry without refetching (no loop).
 * - useVersion: silent version query (failure renders nothing, as before).
 * - BESPOKE one-shot actions (not cached state, unchanged direct calls):
 *   TestPanel rule test + unmatched-tracks picker (refetch-on-open by
 *   design), useNodeTypes (curated fallback until the registry loads),
 *   settings testSource/testTarget, secret-key rotation (its reload now
 *   refetches the settings query), UnifiedSetup setup/setupPlexTarget
 *   and Plex server discovery, logout POST (redirect action).
 *
 * Rules earned during the migration:
 * 7. Imperative fetches that callers await (tracks load after a match,
 *    load-older window growth, Explore refresh=1 reads) drive
 *    fetchQuery with staleTime 0 for that call while the mounted
 *    observer renders the cache; do NOT await a state-driven fetch from
 *    inside an async handler (render-commit ordering). Re-submitting an
 *    unchanged key (same search/mood) must refetch explicitly.
 * 8. Error-clearing parity is per path, audited: query load errors
 *    persist during a refetch and clear on success (the old pollers
 *    behaved the same; the scheduled-syncs pilot's clear-at-start is
 *    the documented exception - T38). Hook-local save/action errors
 *    clear at operation start and on success, matching the old loaders.
 *    Every migrated path with an error state has a recovery test.
 * 9. Polling intervals are byte-identical values from POLLING_CONFIG:
 *    30s shared (settings polls, rules list/editor, audit), 60s Explore
 *    idle, 2s/10s SyncHistory active/idle, 3s/60s scheduled fast poll.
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
