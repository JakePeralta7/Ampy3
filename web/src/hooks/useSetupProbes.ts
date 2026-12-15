/**
 * Pre-auth setup probes on TanStack Query (see ../api/query-client
 * conventions) - migrated LAST, after every authenticated feature.
 *
 * Two suppressed probes drive the setup guards:
 * - settingsProbe: GET /v1/settings/ with suppressUnauthorized, used by
 *   the setup wizard to detect an already-configured install.
 * - setupStatus: the public GET /v1/settings/setup-status, the only
 *   setup verdict CheckSetup may act on.
 *
 * The hand-rolled predecessors cached successes forever (with a
 * synchronous snapshot), deduped concurrent calls, never cached
 * failures, and offered prime/invalidate for setup completion. The
 * query equivalents preserve each property:
 * - staleTime Infinity: a success is served from cache across mounts
 *   (the synchronous snapshot) until explicitly invalidated/primed.
 * - retry false: failures surface promptly (single attempt, as before)
 *   and never become data, so a retry re-requests.
 * - suppressUnauthorized stays in the api methods, so a session-less
 *   401 is a plain query error the guards branch on - never a bounce
 *   to /login, never a page error.
 * - prime is setQueryData on both probe keys; invalidation RESETS both
 *   probe queries (cached verdicts cleared synchronously, mounted
 *   observers refetch) so no guard can act on a stale answer mid-refetch.
 *   Probe keys deliberately live
 *   OUTSIDE the ['settings'] prefix so a routine settings save does not
 *   disturb the pre-auth verdicts.
 */

import { type QueryClient, useQuery } from "@tanstack/react-query";
import { QUERY_KEYS } from "../api/query-keys";
import { type AppSettings, type SetupStatus, settingsAPI } from "../api/settings";

export function useSetupStatusProbe() {
  return useQuery({
    queryKey: QUERY_KEYS.setupStatus,
    queryFn: ({ signal }) => settingsAPI.getSetupStatus(signal),
    staleTime: Infinity,
    retry: false,
  });
}

export function useSettingsProbe() {
  return useQuery({
    queryKey: QUERY_KEYS.settingsProbe,
    queryFn: ({ signal }) => settingsAPI.getSettingsProbe(signal),
    staleTime: Infinity,
    retry: false,
  });
}

/**
 * Setup completion priming: a post-setup settings response answers both
 * probes (status derived from its secret_key_set), exactly as the old
 * primeCachedSettings did.
 */
export function primeSetupProbes(queryClient: QueryClient, settings: AppSettings): void {
  queryClient.setQueryData<AppSettings>(QUERY_KEYS.settingsProbe, settings);
  queryClient.setQueryData<SetupStatus>(QUERY_KEYS.setupStatus, {
    secret_key_set: settings.secret_key_set,
  });
}

/**
 * Setup completion invalidation: RESET both probe queries. Resetting
 * clears the cached verdicts synchronously (data -> undefined, so guards
 * render loading) and refetches mounted observers. Clearing first is
 * load-bearing: invalidateQueries alone retains the cached answer during
 * the refetch, and a remounted CheckSetup would act on the stale
 * pre-setup verdict (e.g. bounce to /setup) while the fresh probe is
 * still in flight — the old code cleared its snapshot synchronously the
 * same way. (setQueryData undefined is a no-op in v5.108 and
 * removeQueries orphans mounted observers; resetQueries is the seam
 * that both clears data and refetches active queries.)
 */
export function invalidateSetupProbes(queryClient: QueryClient): void {
  void queryClient.resetQueries({ queryKey: QUERY_KEYS.settingsProbe });
  void queryClient.resetQueries({ queryKey: QUERY_KEYS.setupStatus });
}
